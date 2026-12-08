"""``tuvl upgrade project`` — bring a project to a newer tuvl (``--to``), or create its project.yaml."""

from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape

from tuvl_insight.upgrade import Item, Project, parse_version, run_checks
from tuvl_insight.upgrade.apply import Applied, Applier, Checked, agent_prompt, git_state

#: --check: nothing a person has to do; a file edit or a person's step remains; the command failed.
EXIT_OK, EXIT_MANUAL, EXIT_ERROR = 0, 1, 2
_GROUPS = (
    ("auto", "Automatic (this command applies them)"),
    ("edit", "File edits (you, or your coding agent with --agent)"),
    ("person", "For a person (printed, never done)"),
)
_MARK = {
    "applies": "[yellow]•[/yellow]",
    "unknown": "[cyan]?[/cyan]",
    "not_applies": "[green]✓[/green]",
}
_TOLD = {"applies": "applies", "unknown": "cannot tell", "not_applies": "does not apply"}


def upgrade_project_cmd(
    project_dir: Annotated[
        Path, typer.Option("--project-dir", "-d", help="Project directory.", file_okay=False)
    ] = Path("."),
    to: Annotated[
        str | None,
        typer.Option(
            "--to", help="Upgrade the project to this tuvl version (for example 2.2.0b1)."
        ),
    ] = None,
    check: Annotated[
        bool,
        typer.Option(
            "--check", help="Report only; change nothing. Exit 1 when manual steps remain."
        ),
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="One JSON document on stdout (messages go to stderr).")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Apply without asking.")] = False,
    agent: Annotated[
        bool,
        typer.Option(
            "--agent", help="Hand the remaining file edits to your coding agent (`tuvl use agent`)."
        ),
    ] = False,
    consent: Annotated[
        bool,
        typer.Option("--consent", help="Agree that project files are sent to your coding agent."),
    ] = False,
    allow_dirty: Annotated[
        bool, typer.Option("--allow-dirty", help="Apply although the git working tree has changes.")
    ] = False,
    no_verify: Annotated[
        bool, typer.Option("--no-verify", help="Skip lint, lock and test runs after applying.")
    ] = False,
    name: Annotated[
        str | None,
        typer.Option("--name", help="Without --to: the project name (defaults to the directory)."),
    ] = None,
    new_id: Annotated[
        bool,
        typer.Option(
            "--new-id",
            help="Without --to: replace the id (copied project) and clear its registration.",
        ),
    ] = False,
) -> None:
    """Bring an older project up to date.

    Without --to: create .tuvl/project.yaml for a project that predates it.

    With --to VERSION: read the engine the project pins (uv.lock, .venv, pyproject.toml), check every
    upgrade item between it and VERSION, and, unless --check, apply the safe file changes (the pin,
    uv.lock, project.yaml, the skills, tuvl.lock) and verify them with the project's own tuvl. Database
    changes, deploys and approvals are printed for a person, never done.
    Exit codes: 0 nothing left, 1 manual steps remain (or a check failed), 2 error or refusal.
    """
    if to is None:
        from tuvl_insight.cli.commands.project import init_cmd

        init_cmd(project_dir=project_dir, name=name, new_id=new_id)
        return
    out = Console(stderr=True) if as_json else Console()
    doc: dict[str, Any] = {"project": str(project_dir.resolve()), "target": to}

    def fail(message: str) -> None:
        doc.update(error=message, exit_code=EXIT_ERROR)
        if as_json:
            typer.echo(json.dumps(doc, indent=2))
        out.print(f"[red]{escape(message)}[/red]")
        raise typer.Exit(EXIT_ERROR)

    try:
        target = parse_version(to)
    except ValueError as exc:
        fail(str(exc))
        return
    root = project_dir.resolve()
    if not root.is_dir() or not any(
        (root / p).exists() for p in ("pyproject.toml", ".tuvl", "workflows", "tuvl.lock")
    ):
        fail(f"{root} does not look like a tuvl project (no pyproject.toml, .tuvl/ or workflows/)")
    project = Project(root, target)
    current, source = project.current
    doc.update(
        target=str(target), current={"version": str(current) if current else None, "source": source}
    )
    if current is not None and current > target:
        fail(f"the project is on tuvl {current} ({source}); this command does not downgrade")
    warnings = _warnings(target)
    items = run_checks(project, current=current)
    doc["warnings"] = warnings
    doc["findings"] = [_item_dict(i) for i in items]
    doc["plan"] = [i.step.id for i in items if i.open and i.step.kind == "auto"]
    doc["manual"] = [i.step.id for i in items if i.open and i.step.kind != "auto"]

    if not as_json:
        _print_report(out, project, current, source, items, warnings)
    if check:
        code = EXIT_MANUAL if doc["manual"] else EXIT_OK
        _finish(doc, as_json, code, out)

    applier = Applier(project)
    applied: list[Applied] = []
    verification: list[Checked] = []
    if doc["plan"]:
        clean, why = git_state(root)
        if not clean and not allow_dirty:
            fail(
                f"Refusing to apply: {why}. Commit or stash first so the upgrade is one reviewable diff "
                f"(suggested: git switch -c upgrade/tuvl-{target}), or pass --allow-dirty."
            )
        if not yes:
            if not sys.stdin.isatty():
                fail("Pass --yes to apply without a terminal (or --check to report only).")
            if not typer.confirm(f"Apply the {len(doc['plan'])} automatic step(s)?", default=False):
                _finish(doc, as_json, EXIT_MANUAL, out)
        for item in items:
            if item.open and item.step.kind == "auto":
                if item.step.id == "uv-lock" and any(
                    a.step == "engine-pin" and not a.ok for a in applied
                ):
                    applied.append(Applied("uv-lock", False, "skipped: the pin was not rewritten"))
                    continue
                with _status(out, as_json, f"{item.step.title}…"):
                    result = applier.fix(item)
                applied.append(result)
                if not as_json:
                    _print_applied(out, result)
        if not no_verify:
            with _status(out, as_json, "verifying with the project's tuvl…"):
                verification = applier.verify()
            if not as_json:
                _print_verification(out, verification)
    doc["applied"] = [a.as_dict() for a in applied]
    doc["verification"] = [v.as_dict() for v in verification]

    if agent:
        doc["agent"] = _hand_to_agent(
            project, str(current or "unknown"), items, consent, as_json, out
        )
    failed = any(not a.ok for a in applied) or any(v.ok is False for v in verification)
    agent_failed = bool(doc.get("agent")) and not doc["agent"].get("ok")
    code = EXIT_MANUAL if doc["manual"] or failed or agent_failed else EXIT_OK
    if not as_json:
        _print_next(out, applier, items, target, verification)
    _finish(doc, as_json, code, out)


def _warnings(target: Any) -> list[str]:
    from tuvl_insight.upgrade.steps import _toolchain_version

    mine = _toolchain_version()
    if mine is not None and target > mine:
        return [
            f"This tuvl is {mine} and knows the upgrade items up to it. Run the command with the target: "
            f'uvx --from "tuvl[standard]=={target}" tuvl upgrade project --to {target}'
        ]
    return []


def _finish(doc: dict[str, Any], as_json: bool, code: int, out: Console) -> None:
    doc["exit_code"] = code
    if as_json:
        typer.echo(json.dumps(doc, indent=2))
    raise typer.Exit(code)


@contextlib.contextmanager
def _status(out: Console, as_json: bool, text: str) -> Iterator[None]:
    if as_json or not out.is_terminal:
        yield
        return
    with out.status(escape(text)):
        yield


def _item_dict(item: Item) -> dict[str, Any]:
    s, f = item.step, item.finding
    return {
        "id": s.id,
        "since": s.since or None,
        "title": s.title,
        "kind": s.kind,
        "status": f.status,
        "detail": f.detail,
        "evidence": [e.as_dict() for e in f.evidence],
        "action": s.action,
        "commands": f.commands,
    }


def _print_report(
    out: Console,
    project: Project,
    current: Any,
    source: str,
    items: list[Item],
    warnings: list[str],
) -> None:
    were = (
        f"tuvl {current} [dim]({source})[/dim]"
        if current
        else "[yellow]an unknown tuvl version[/yellow]"
    )
    out.print(
        f"[bold]{escape(project.root.name)}[/bold]: {were} → tuvl [bold]{project.target}[/bold]"
    )
    if current is None:
        out.print(
            "  [yellow]No uv.lock, .venv or tuvl requirement says which engine it runs: every item is checked.[/yellow]"
        )
    for w in warnings:
        out.print(f"[yellow]{escape(w)}[/yellow]")
    for kind, heading in _GROUPS:
        group = [i for i in items if i.step.kind == kind and i.open]
        if not group:
            continue
        out.print(f"\n[bold]{heading}[/bold]")
        for item in group:
            f = item.finding
            since = f" [dim](since {item.step.since})[/dim]" if item.step.since else ""
            out.print(
                f"  {_MARK[f.status]} [bold]{item.step.id}[/bold] {escape(item.step.title)}{since}"
            )
            if f.status == "unknown":
                out.print(
                    f"      [cyan]{_TOLD[f.status]}[/cyan]{': ' + escape(f.detail) if f.detail else ''}"
                )
            elif f.detail:
                out.print(f"      [dim]{escape(f.detail)}[/dim]")
            for e in f.evidence[:6]:
                out.print(f"      {escape(e.render())}")
            if len(f.evidence) > 6:
                out.print(f"      [dim]… {len(f.evidence) - 6} more[/dim]")
            if kind != "auto":
                out.print(f"      → {escape(item.step.action)}")
            for c in f.commands:
                out.print(f"        [bold]{escape(c)}[/bold]")
    clear = [i.step.id for i in items if not i.open]
    if clear:
        out.print(
            f"\n[green]✓[/green] [dim]{len(clear)} item(s) do not apply: {', '.join(clear)}[/dim]"
        )


def _print_applied(out: Console, result: Applied) -> None:
    mark = "[green]✓[/green]" if result.ok else "[red]✗[/red]"
    out.print(f"{mark} {result.step}: {escape(result.message)}")
    if not result.ok:
        for c in result.commands:
            out.print(f"    [bold]{escape(c)}[/bold]")
        if result.output:
            out.print(f"[dim]{escape(result.output)}[/dim]")


def _print_verification(out: Console, checks: list[Checked]) -> None:
    out.print("\n[bold]Verification[/bold] [dim](the project's own tuvl, offline)[/dim]")
    shown: set[str] = set()
    for c in checks:
        mark = {True: "[green]✓[/green]", False: "[red]✗[/red]", None: "[yellow]–[/yellow]"}[c.ok]
        out.print(f"  {mark} {escape(c.command)}")
        if c.ok is not True and c.output and c.output not in shown:
            shown.add(c.output)
            out.print(f"[dim]{escape(c.output)}[/dim]")


def _print_next(
    out: Console, applier: Applier, items: list[Item], target: Any, checks: list[Checked]
) -> None:
    out.print("\n[bold]Next[/bold]")
    if any(i.open and i.step.kind == "edit" for i in items):
        out.print("  • Make the file edits above, or run again with --agent.")
    if any(i.open and i.step.kind == "person" for i in items):
        out.print("  • The steps for a person are yours: tuvl does not do them.")
    if not checks:
        cmds = ", ".join(f"`{applier.shown(*a)}`" for a in (("lint", "project"), ("run", "tests")))
        out.print(f"  • Verify: {cmds}.")
    out.print(
        f"  • Review the diff (git diff), commit it, and before a release run `tuvl ship` with tuvl {target}."
    )


def _hand_to_agent(
    project: Project, current: str, items: list[Item], consent: bool, as_json: bool, out: Console
) -> dict[str, Any]:
    from tuvl_insight.cli import agent_run
    from tuvl_insight.coding_agents import read_settings, runner

    edits = [i for i in items if i.open and i.step.kind == "edit"]
    if not edits:
        return {"ok": True, "message": "no file edits to hand over"}
    settings = read_settings(project.root)
    if settings is None or settings.agent in ("", "none"):
        message = (
            "No coding agent is configured: choose one with `tuvl use agent <agent>` "
            "(`tuvl list agents` shows the ones installed), then run again with --agent."
        )
        out.print(f"[yellow]{escape(message)}[/yellow]")
        return {"ok": False, "message": message}
    saved = agent_run.console
    agent_run.console = out  # their messages follow --json onto stderr
    try:
        chosen = agent_run.choose_agent(project.root, None)
        agent_run.ensure_consent(
            project.root,
            chosen,
            flag=consent,
            what="the project's files",
            command="upgrade project",
        )
    except typer.Exit:
        return {"ok": False, "message": "the coding agent could not be started (see above)"}
    finally:
        agent_run.console = saved
    prompt = agent_prompt(project, current, items)
    adapter = runner.adapter_for(chosen.id, chosen.command, write=True)
    binary = runner.binary_for(chosen.id, chosen.command)
    with _status(out, as_json, f"{chosen.label} is making the file edits…"):
        result = runner.run_agent(
            adapter, binary, prompt, workdir=project.root, limits=runner.Limits(timeout=1800)
        )
    message = result.text.strip()[-2000:] if result.ok else result.error
    if not as_json:
        mark = "[green]✓[/green]" if result.ok else "[red]✗[/red]"
        out.print(f"\n{mark} {escape(chosen.label)}: {escape(message or 'done')}")
        out.print("  Review its changes with git diff; nothing is committed.")
    return {
        "ok": result.ok,
        "agent": chosen.id,
        "items": [i.step.id for i in edits],
        "message": message,
    }
