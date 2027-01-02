"""``tuvl upgrade self``: move this machine's tuvl to another version from PyPI, with a person's confirmation."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape

from tuvl.contract import presence
from tuvl.core import env as runtime_env

console = Console()
PYPI = "https://pypi.org/pypi/tuvl/json"
DEFAULT_INDEX = "https://pypi.org/simple"
_INDEX_VARS = {
    "uv": ("UV_DEFAULT_INDEX", "UV_INDEX_URL", "UV_INDEX", "UV_EXTRA_INDEX_URL", "UV_FIND_LINKS"),
    "pip": ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_FIND_LINKS"),
}


@dataclass
class Plan:
    current: str
    target: str
    method: str
    command: list[str]
    undo: list[str]
    up_to_date: bool


def install_method(prefix: str = sys.prefix, base: str = sys.base_prefix) -> str:
    """How this tuvl was installed: uv-tool, pipx, venv or system."""
    path = Path(prefix).as_posix()
    if "/uv/tools/" in path or "/uv-tools/" in path:
        return "uv-tool"
    if "/pipx/venvs/" in path:
        return "pipx"
    return "venv" if prefix != base else "system"


_STAGES = {"a": 0, "b": 1, "rc": 2}


def version_key(version: str) -> tuple[tuple[int, ...], int, int] | None:
    """Sort key for plain PEP 440 releases (``2.1.0``, ``2.1.0b6``, ``2.1.0rc1``); None for anything else."""
    m = re.fullmatch(r"(\d+(?:\.\d+)*)(?:(a|b|rc)(\d+))?", version)
    if not m:
        return None
    nums = tuple(int(n) for n in m.group(1).split("."))
    nums += (0,) * (4 - len(nums))
    return nums, _STAGES.get(m.group(2) or "", 3), int(m.group(3) or 0)


def _versions(pre: bool) -> list[str]:
    with urllib.request.urlopen(PYPI, timeout=20) as resp:  # noqa: S310 - fixed https URL
        data = json.load(resp)
    found = [
        v
        for v, files in data.get("releases", {}).items()
        if files and not all(f.get("yanked") for f in files)
    ]
    keyed = [(k, v) for v in found if (k := version_key(v)) is not None]
    return [v for k, v in sorted(keyed) if pre or k[1] == 3]


def latest(pre: bool = False) -> str:
    versions = _versions(pre)
    if not versions:
        raise RuntimeError("PyPI lists no matching tuvl release")
    return versions[-1]


def plan(target: str | None, *, pre: bool = False) -> Plan:
    current = importlib.metadata.version("tuvl")
    method = install_method()
    if target is None:
        target = latest(pre)
        installed, newest = version_key(current), version_key(target)
        if installed and newest and newest < installed:
            target = current  # going back takes --to
    spec = "tuvl[standard]" if importlib.util.find_spec("tuvl_insight") else "tuvl"

    def install(version: str) -> list[str]:
        if method == "uv-tool":
            return ["uv", "tool", "install", "--force", f"{spec}=={version}"]
        if method == "pipx":
            return ["pipx", "install", "--force", f"{spec}=={version}"]
        if shutil.which("uv"):  # uv-made venvs usually have no pip
            return ["uv", "pip", "install", "--python", sys.executable, f"{spec}=={version}"]
        return [sys.executable, "-m", "pip", "install", f"{spec}=={version}"]

    return Plan(current, target, method, install(target), install(current), current == target)


def other_indexes(command: list[str]) -> list[tuple[str, str]]:
    """``(variable, address)`` for each package source the environment gives the installer besides PyPI,
    without the login an address may hold."""
    names = _INDEX_VARS["uv" if command[0] == "uv" else "pip"]
    return [
        (name, re.sub(r"//[^/@\s]*@", "//", value))
        for name in names
        if (value := os.environ.get(name, "").strip()) and value.rstrip("/") != DEFAULT_INDEX
    ]


def upgrade_self_cmd(
    to: str | None = typer.Option(
        None, "--to", help="The version to install (default: the latest stable)."
    ),
    pre: bool = typer.Option(False, "--pre", help="Consider pre-releases for the latest version."),
    check: bool = typer.Option(False, "--check", help="Show the plan and change nothing."),
    as_json: bool = typer.Option(False, "--json", help="Print the plan as JSON (with --check)."),
) -> None:
    """Install another tuvl version from PyPI on this machine. A person confirms in their terminal."""
    # the package index and the installer's other settings are this machine's, not a project's
    runtime_env.drop_env_file_values()
    try:
        p = plan(to, pre=pre)
    except Exception as exc:  # noqa: BLE001 - network and metadata errors are reported the same way
        console.print(f"[red]Could not work out the plan: {escape(str(exc))}[/red]")
        raise typer.Exit(1) from None
    if check and as_json:
        typer.echo(json.dumps(asdict(p)))
        raise typer.Exit(0)
    console.print(f"tuvl {p.current} → [bold]{p.target}[/bold]  (installed with {p.method})")
    if p.up_to_date:
        console.print("[green]Nothing to change.[/green]")
        raise typer.Exit(0)
    console.print(f"Will run: [bold]{escape(' '.join(p.command))}[/bold]")
    console.print(f"Undo:     {escape(' '.join(p.undo))}")
    for name, address in other_indexes(p.command):
        console.print(f"[yellow]Packages from:[/yellow] {escape(address)} ({name})", soft_wrap=True)
    if p.method == "system":
        console.print(
            "[red]This tuvl lives in the system Python.[/red] Install it with uv instead: "
            '[bold]uv tool install "tuvl[standard]"[/bold]'
        )
        raise typer.Exit(1)
    if check:
        raise typer.Exit(0)
    if not shutil.which(p.command[0]) and p.command[0] != sys.executable:
        console.print(f"[red]{p.command[0]} is not on PATH.[/red]")
        raise typer.Exit(1)
    try:
        presence.confirm(
            f"installing tuvl {p.target}",
            p.target,
            f"tuvl upgrade self --to {p.target}",
        )
    except presence.PersonRequiredError as exc:
        console.print(f"[yellow]{escape(str(exc))}[/yellow]")
        raise typer.Exit(3) from None
    done = subprocess.run(p.command, check=False)  # noqa: S603 - fixed installer argv
    if done.returncode != 0:
        console.print(
            f"[red]The install failed (exit {done.returncode}); tuvl {p.current} is unchanged.[/red]"
        )
        raise typer.Exit(done.returncode)
    after = subprocess.run(["tuvl", "--version"], capture_output=True, text=True, check=False)  # noqa: S607
    console.print(f"[green]Installed.[/green] {escape(after.stdout.strip())}")
    console.print(
        "Next: run [bold]tuvl check system[/bold], and [bold]tuvl update skills[/bold] in each project."
    )
