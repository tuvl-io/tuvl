"""``tuvl db`` subcommands for multi-tenant Row-Level Security maintenance.

Subcommands
-----------
* ``tuvl generate rls``  \u2014 print the idempotent RLS SQL to stdout (or a
  file via ``--out``).  Operators review and apply it through their normal
  migration tooling.
* ``tuvl verify rls``     \u2014 connect to the configured primary datasource
  and report which tenant tables are missing the
  ``tuvl_tenant_isolation`` policy.  Exits non-zero when policies are
  missing so it composes with CI / startup gates.
* ``tuvl db migrate``     \u2014 apply the project's or a bundle's pending
  ``migrations/*.sql`` to the primary datasource (``tuvl.core.migrations``).

The two RLS subcommands honour the active project's ``.tuvl/system.yaml`` locked
deployment mode \u2014 generation succeeds in any mode (useful for previewing
what would be emitted), but the bootstrap warning hint and the check
command are most meaningful under ``multi_tenant``.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from rich.console import Console
from rich.panel import Panel

from tuvl.core.config import use_project

if TYPE_CHECKING:
    from tuvl.core.migrations import Report

console = Console()

db_app = typer.Typer(
    name="db",
    help="Database maintenance subcommands (RLS policies, etc.).",
    no_args_is_help=True,
)


def _load_project_configs(project_dir: Path | None) -> None:
    """Point the process at *project_dir* and load its configuration, touching no database.

    ``tuvl.core.config.settings`` is a module-level singleton built the first
    time ``tuvl.core.config`` is imported, which happens as a side effect of
    importing ``tuvl.cli`` (every sibling command module is imported eagerly
    by ``tuvl/cli/__init__.py``) — i.e. *before* this function ever runs. So
    setting ``TUVL_PROJECT_DIR`` alone would not change ``settings.project_dir``
    for an already-constructed singleton. We update the singleton's field
    in place (the same technique the test suite already uses via
    ``monkeypatch.setattr(settings, "tuvl_project_dir", ...)``) so every
    downstream consumer of ``settings.project_dir`` / ``settings.dir_for(...)``
    sees the requested project for the remainder of this process.
    """
    if project_dir is not None:
        resolved = str(project_dir.resolve())
        use_project(resolved)

        from tuvl.core.config import settings

        settings.tuvl_project_dir = resolved

    from tuvl.core.config_loader import load_all_configs

    load_all_configs()


def _ensure_project_loaded(project_dir: Path | None) -> None:
    """Run the same load sequence the FastAPI lifespan performs (see
    ``tuvl.core.app.lifespan``) so the model/datasource registries are
    populated — and the ``tenant_id`` column injected on every model when the
    project is locked to ``multi_tenant`` — before we generate SQL or query
    policies.
    """
    _load_project_configs(project_dir)

    from tuvl.core.bootstrap import run_pre_flight

    asyncio.run(run_pre_flight())

    # ``check-rls`` queries the primary datasource for installed policies via
    # ``get_session_factory()``, which resolves against the RW/RO session
    # pools that ``init_db()`` normally builds during the app lifespan. We
    # deliberately call only the engine/session-factory step (``_build_engines``)
    # rather than the full ``init_db()`` — the latter also runs
    # ``create_all()`` across every registered model, which would make a
    # read-only SQL-preview/check command a schema-mutating one.
    from tuvl.core.datasources.postgres import _build_engines

    _build_engines()


@db_app.command("generate-rls")
def generate_rls(
    project_dir: Path = typer.Option(
        None,
        "--project-dir",
        "-d",
        exists=True,
        file_okay=False,
        help="Path to the tuvl project directory. Defaults to current directory.",
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        "-o",
        help="Write the SQL to this file instead of stdout.",
    ),
) -> None:
    """Print idempotent RLS-enable + tenant-isolation policy SQL for every
    tenant-scoped table.

    Review the output and apply it through your normal migration tool
    (Alembic, raw psql, etc.).  Re-running the generator and re-applying
    the SQL is always safe.
    """
    # Resolve against the invoker's cwd *before* the project loads (which no
    # longer chdirs, but resolving early keeps `--out` unambiguous regardless).
    if out is not None:
        out = out.resolve()
    _ensure_project_loaded(project_dir)
    from tuvl.core.datasources.rls import generate_rls_sql, tenant_table_names

    tables = tenant_table_names()
    if not tables:
        console.print(
            "[yellow]No tenant-scoped tables found. "
            "Generate-rls is only meaningful after models are loaded.[/yellow]"
        )
        raise typer.Exit(code=1)

    sql = generate_rls_sql()
    if out is not None:
        out.write_text(sql)
        console.print(f"[green]\u2713[/green] Wrote {len(tables)} table(s) of RLS SQL to {out}")
    else:
        typer.echo(sql)


@db_app.command("check-rls")
def check_rls(
    project_dir: Path = typer.Option(
        None,
        "--project-dir",
        "-d",
        exists=True,
        file_okay=False,
        help="Path to the tuvl project directory. Defaults to current directory.",
    ),
) -> None:
    """Verify every tenant-scoped table has the ``tuvl_tenant_isolation``
    RLS policy installed.

    Exits 0 when every expected policy is present, and 1 (with a list of
    missing tables) otherwise.  Designed to run in CI before promoting a
    deployment to a multi-tenant environment.
    """
    _ensure_project_loaded(project_dir)
    import tuvl.core.bootstrap as _bootstrap

    if _bootstrap.LOCKED_DEPLOYMENT_MODE != "multi_tenant":
        console.print(
            Panel.fit(
                "Deployment mode is [bold]single_tenant[/bold].\n"
                "RLS policies are not required \u2014 nothing to check.",
                title="db check-rls",
                border_style="yellow",
            )
        )
        return

    from tuvl.core.datasources import rls

    async def checks() -> tuple[list[str], str | None]:
        return await rls.find_tables_missing_rls_policy(), await rls.primary_role_bypass_reason()

    missing, bypass = asyncio.run(checks())
    if not missing and not bypass:
        console.print(
            "[green]\u2713 All tenant-scoped tables have the tuvl_tenant_isolation policy installed.[/green]"
        )
        return

    problems = []
    if missing:
        problems.append(
            "[red]Missing RLS policies on:[/red]\n  - "
            + "\n  - ".join(missing)
            + "\n\nRun [bold]tuvl generate rls[/bold] and apply the SQL."
        )
    if bypass:
        problems.append(
            f"[red]The database role ignores RLS:[/red] {bypass}, so the policies protect nothing. "
            "Connect as a role that is neither a superuser nor BYPASSRLS."
        )
    console.print(Panel.fit("\n\n".join(problems), title="db check-rls", border_style="red"))
    raise typer.Exit(1)


#: ``tuvl db``: the application's database (its RLS commands are ``generate rls`` and ``verify rls``).
db_group = typer.Typer(
    name="db",
    help="The application's database: apply the schema migrations a release brings.",
    no_args_is_help=True,
)


def _primary_connect() -> Callable[[], Awaitable[Any]]:
    """New asyncpg connections to the loaded primary datasource, at the address the engine uses."""
    import asyncpg
    from sqlalchemy.engine import make_url

    from tuvl.core.datasources.loader import DATASOURCE_REGISTRY, PRIMARY_DS
    from tuvl.core.datasources.postgres import _get_dsn, connect_arguments

    spec = DATASOURCE_REGISTRY.get(PRIMARY_DS, {}).get("spec", {}) if PRIMARY_DS else {}
    if "connection" not in spec or spec.get("type", "postgres") not in ("postgres", "postgresql"):
        console.print("[red]✗ no_datasource:[/red] the project has no primary Postgres datasource")
        raise typer.Exit(1)
    url = make_url(_get_dsn(spec["connection"], "asyncpg")).set(drivername="postgresql")
    dsn = url.render_as_string(hide_password=False)
    arguments = connect_arguments(spec)
    arguments.pop(
        "command_timeout", None
    )  # a pool's request timeout must not cut a migration short

    async def connect() -> Any:
        return await asyncpg.connect(dsn, **arguments)

    return connect


async def _migrate(
    folder: Path, listed: Sequence[Mapping[str, str]], *, dry_run: bool, through: str | None
) -> Report:
    from tuvl.core import migrations

    connect = _primary_connect()
    if through is not None:
        return await migrations.mark_applied(connect, listed, through=through, dry_run=dry_run)
    return await migrations.apply(connect, folder, listed, dry_run=dry_run)


def _migrate_project(
    project_dir: Path | None, *, env_file: Path | None, dry_run: bool, through: str | None
) -> tuple[Report | None, int]:
    from dotenv import dotenv_values

    from tuvl.core import migrations

    if env_file is not None:
        os.environ.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
    _load_project_configs(project_dir)
    from tuvl.core.config import settings

    folder = settings.project_dir / migrations.FOLDER
    listed = migrations.listing(folder)
    if not listed and through is None:
        return None, 0
    return asyncio.run(_migrate(folder, listed, dry_run=dry_run, through=through)), len(listed)


def _migrate_bundle(
    path: Path,
    *,
    verify_key: str | None,
    decrypt_key: str | None,
    env_file: Path | None,
    dry_run: bool,
    through: str | None,
) -> tuple[Report | None, int]:
    from tuvl.cli.commands.run import open_bundle
    from tuvl.core import migrations
    from tuvl.core.config_loader import load_all_configs

    prepared, running = open_bundle(
        path,
        verify_key=verify_key,
        decrypt_key=decrypt_key,
        env_file=env_file,
        preimport_agents=False,
    )
    listed = prepared.migrations

    async def main() -> Report | None:
        try:
            if not listed and through is None:
                return None
            load_all_configs()  # the bundle's, with its environment: start() installed both
            folder = prepared.extract_dir / migrations.FOLDER
            return await _migrate(folder, listed, dry_run=dry_run, through=through)
        finally:
            await running.close()

    return asyncio.run(main()), len(listed)


def _say(report: Report | None, *, listed: int) -> None:
    def names(items: tuple[str, ...]) -> str:
        return "".join(f"\n  {name}" for name in items)

    done = "[green]✓[/green] "
    if report is None:
        console.print(f"{done}No migrations/*.sql: nothing to apply.")
    elif report.applied:
        lead = "Would apply" if report.dry_run else f"{done}Applied"
        console.print(f"{lead} {len(report.applied)} migration(s):{names(report.applied)}")
    elif report.recorded:
        lead = "Would record" if report.dry_run else f"{done}Recorded"
        why = (
            " (the engine never started on this database: its first start creates the current tables)"
            if report.fresh
            else ""
        )
        console.print(
            f"{lead} {len(report.recorded)} migration(s) as applied without running them{why}:"
            f"{names(report.recorded)}"
        )
    else:
        console.print(f"{done}The database is current: all {listed} migration(s) are applied.")


@db_group.command("migrate")
def migrate_cmd(
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        "-d",
        exists=True,
        file_okay=False,
        help="The project whose migrations/ to apply. Defaults to the current directory.",
    ),
    bundle: Path | None = typer.Option(
        None,
        "--bundle",
        exists=True,
        dir_okay=False,
        help="Apply the migrations of a signed .tuvlpkg bundle instead of a project directory.",
    ),
    verify_key: str | None = typer.Option(
        None,
        "--verify-key",
        help="With --bundle: the trusted Ed25519 public key (file, base64 or env:NAME). "
        "Default: TUVL_BUNDLE_VERIFY_KEY. Required.",
    ),
    decrypt_key: str | None = typer.Option(
        None,
        "--decrypt-key",
        help="With --bundle: the X25519 private key (file, base64 or env:NAME). "
        "Default: TUVL_BUNDLE_DECRYPT_KEY.",
    ),
    env_file: Path | None = typer.Option(
        None,
        "--env-file",
        exists=True,
        dir_okay=False,
        help="Variables added to the environment the datasource is read with; with --bundle, "
        "the environment the bundle is served with.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Say what would run or be recorded; change nothing."
    ),
    mark_applied: str | None = typer.Option(
        None,
        "--mark-applied",
        metavar="NAME",
        help="Record the migrations up to and including NAME as applied without running them: "
        "once, for a database whose files were applied by other means.",
    ),
) -> None:
    """Apply the pending migrations/*.sql to the primary database, in order and once each.

    Run it before a new release starts. On a database the engine never started nothing runs: every
    file is recorded as applied, since the first start creates the current tables.
    """
    import asyncpg
    from rich.markup import escape

    from tuvl.core.migrations import MigrationError

    if bundle is not None and project_dir is not None:
        raise typer.BadParameter("--bundle and --project-dir exclude each other")
    if bundle is None and (verify_key is not None or decrypt_key is not None):
        raise typer.BadParameter("--verify-key and --decrypt-key need --bundle")
    try:
        if bundle is not None:
            report, listed = _migrate_bundle(
                bundle,
                verify_key=verify_key,
                decrypt_key=decrypt_key,
                env_file=env_file,
                dry_run=dry_run,
                through=mark_applied,
            )
        else:
            report, listed = _migrate_project(
                project_dir, env_file=env_file, dry_run=dry_run, through=mark_applied
            )
    except MigrationError as exc:
        console.print(f"[red]✗ {exc.code}:[/red] {escape(exc.message)}")
        if exc.applied:
            console.print(f"Applied before it stopped, and kept: {', '.join(exc.applied)}")
        raise typer.Exit(1) from None
    except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
        message = getattr(exc, "message", None) or str(exc)
        console.print(f"[red]✗ {type(exc).__name__}:[/red] {escape(message)}")
        raise typer.Exit(1) from None
    _say(report, listed=listed)
