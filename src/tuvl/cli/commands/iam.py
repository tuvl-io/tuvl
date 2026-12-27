"""``tuvl iam`` — manage users, roles and scopes from inside the deployment.

Production serves no IAM administration over HTTP (the ``iam`` API group is not mounted), and it has
no Insight. An administrator runs this command where the database is reachable, for example::

    kubectl exec -it deploy/<app> -- tuvl iam roles list

It talks to the primary datasource directly and asks for an administrator's email and password first
(prompted, ``--password-stdin``, or ``TUVL_IAM_EMAIL`` / ``TUVL_IAM_PASSWORD``). The credentials say
who made a change; they are not a network boundary, because whoever can run the command already holds the
database credentials. ``reset-admin`` is the break-glass exception and asks for no login.

Roles come from the project's ``RoleSeed`` on a fresh database and are managed here afterwards.
"""

from __future__ import annotations

import asyncio
import datetime
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from tuvl.bundle import BundleError, tasks
from tuvl.extras import toolchain_installed

if TYPE_CHECKING:
    from tuvl.core.auth.models import IAMRole, IAMUser

console = Console()
err = Console(stderr=True)

iam_app = typer.Typer(
    name="iam",
    help="Manage users, roles and scopes where the database is reachable (kubectl exec).",
    no_args_is_help=True,
)
roles_app = typer.Typer(name="roles", help="Roles and who holds them.", no_args_is_help=True)
users_app = typer.Typer(name="users", help="Users.", no_args_is_help=True)
scopes_app = typer.Typer(name="scopes", help="Scopes the project enforces.", no_args_is_help=True)
iam_app.add_typer(roles_app, name="roles")
iam_app.add_typer(users_app, name="users")
iam_app.add_typer(scopes_app, name="scopes")
clients_app = typer.Typer(
    name="clients",
    help="Applications that sign in through this OpenID provider.",
    no_args_is_help=True,
)
app_roles_app = typer.Typer(
    name="app-roles",
    help="Roles client applications published here, and who holds them (OpenID provider).",
    no_args_is_help=True,
)
directories_app = typer.Typer(
    name="directories",
    help="Directories of people (OpenID provider): every user is in exactly one.",
    no_args_is_help=True,
)
iam_app.add_typer(clients_app, name="clients")
iam_app.add_typer(directories_app, name="directories")
iam_app.add_typer(app_roles_app, name="app-roles")


@dataclass
class _Opts:
    project_dir: Path
    email: str | None
    password_stdin: bool
    bundle: Path | None = None
    verify_key: str | None = None
    decrypt_key: str | None = None
    env_file: Path | None = None


@iam_app.callback()
def _common(
    ctx: typer.Context,
    project_dir: Annotated[
        Path | None, typer.Option("--project-dir", "-d", help="tuvl project directory")
    ] = None,
    email: Annotated[
        str | None,
        typer.Option(
            "--email", "-u", envvar="TUVL_IAM_EMAIL", help="Administrator email to sign in as."
        ),
    ] = None,
    password_stdin: Annotated[
        bool,
        typer.Option(
            "--password-stdin",
            help="Read the administrator password from stdin (else TUVL_IAM_PASSWORD, else a prompt).",
        ),
    ] = False,
    bundle: Annotated[
        Path | None,
        typer.Option(
            "--bundle",
            exists=True,
            dir_okay=False,
            help="Work on a signed .tuvlpkg bundle instead of a project directory.",
        ),
    ] = None,
    verify_key: Annotated[
        str | None,
        typer.Option(
            "--verify-key",
            help="With --bundle: the trusted Ed25519 public key (file, base64 or env:NAME). "
            "Default: TUVL_BUNDLE_VERIFY_KEY. Required.",
        ),
    ] = None,
    decrypt_key: Annotated[
        str | None,
        typer.Option(
            "--decrypt-key",
            help="With --bundle: the X25519 private key (file, base64 or env:NAME). "
            "Default: TUVL_BUNDLE_DECRYPT_KEY.",
        ),
    ] = None,
    env_file: Annotated[
        Path | None,
        typer.Option(
            "--env-file",
            exists=True,
            dir_okay=False,
            help="With --bundle: the environment the bundle is served with, over the process's.",
        ),
    ] = None,
) -> None:
    if bundle is not None and project_dir is not None:
        raise typer.BadParameter("--bundle and --project-dir exclude each other")
    if bundle is None and any(v is not None for v in (verify_key, decrypt_key, env_file)):
        raise typer.BadParameter("--verify-key, --decrypt-key and --env-file need --bundle")
    ctx.obj = _Opts(
        project_dir or Path(), email, password_stdin, bundle, verify_key, decrypt_key, env_file
    )


# ── plumbing ──────────────────────────────────────────────────────────────────


def _svc() -> Any:
    """The IAM service, imported when a command runs: loading the CLI must not load the auth runtime."""
    from tuvl.core.auth import iam_service

    return iam_service


def _fail(message: str, code: int = 1) -> typer.Exit:
    err.print(f"[red]{message}[/red]")
    return typer.Exit(code)


def _admin_credentials(opts: _Opts) -> tuple[str, str]:
    import os

    email = opts.email or typer.prompt("Administrator email")
    if opts.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = os.environ.get("TUVL_IAM_PASSWORD") or typer.prompt("Password", hide_input=True)
    if not password:
        raise _fail("A password is required.")
    return email, password


def _new_password(what: str) -> str:
    import os

    password = os.environ.get("TUVL_IAM_NEW_PASSWORD") or typer.prompt(
        f"New password for {what}", hide_input=True, confirmation_prompt=True
    )
    try:
        _svc().validate_password(password)
    except _svc().ValidationError as exc:
        raise _fail(str(exc)) from None
    return password


def _load_project(project_dir: Path) -> None:
    """Load the project and open the datasource pools (no schema is created or changed)."""
    from tuvl.cli.commands.db import _ensure_project_loaded

    _ensure_project_loaded(project_dir.resolve())


def _load_config(opts: _Opts) -> None:
    """Load the project's documents only: no database is contacted."""
    if opts.bundle is not None:
        raise _fail("This command reads the project folder: it does not take --bundle.")
    project_dir = opts.project_dir
    from tuvl.core.config import settings, use_project
    from tuvl.core.config_loader import load_all_configs

    resolved = str(project_dir.resolve())
    use_project(resolved)
    settings.tuvl_project_dir = resolved
    load_all_configs()


def _execute[T](
    ctx: typer.Context,
    op: Callable[[Any, str | None], Awaitable[T]],
    *,
    auth: bool = True,
) -> T:
    """Load the project, sign the administrator in (unless *auth* is off) and run *op*."""
    opts: _Opts = ctx.find_object(_Opts)  # type: ignore[assignment]
    credentials = _admin_credentials(opts) if auth else None

    async def task(session: Any) -> T:
        actor: str | None = None
        if credentials:
            admin = await _svc().authenticate_admin(
                session, login_str=credentials[0], password=credentials[1]
            )
            actor = admin.email
        return await op(session, actor)

    async def in_project() -> T:
        # revocations and session ends go where the server reads them: Redis when the project has one
        async with tasks.primary_session() as session:
            return await task(session)

    try:
        if opts.bundle is not None:
            from tuvl.cli.commands.run import open_bundle

            _prepared, running = open_bundle(
                opts.bundle,
                verify_key=opts.verify_key,
                decrypt_key=opts.decrypt_key,
                env_file=opts.env_file,
                preimport_agents=False,
            )
            return asyncio.run(tasks.run_started(running, task))
        _load_project(opts.project_dir)
        return asyncio.run(in_project())
    except typer.Exit:
        raise
    except BundleError as exc:
        raise _fail(f"{exc.code}: {escape(exc.message)}") from None
    except _svc().IamError as exc:
        raise _fail(str(exc) or exc.__class__.__name__) from None


def _audit(actor: str | None, action: str, target: str) -> None:
    from tuvl.core.logger import logger

    logger.info("auth.iam.cli", actor=actor or "(break-glass)", action=action, target=target)


async def _role(session: Any, name: str) -> IAMRole:
    role: IAMRole | None = await _svc().get_role_by_name(session, name)
    if role is None:
        raise _svc().NotFoundError(f"No role named '{name}'.")
    return role


async def _user(session: Any, email: str) -> IAMUser:
    user: IAMUser | None = await _svc().get_user_by_login(session, email)
    if user is None:
        raise _svc().NotFoundError(f"No user '{email}'.")
    return user


def _done(message: str) -> None:
    console.print(f"[green]✓[/green] {message}")


# ── roles ─────────────────────────────────────────────────────────────────────


@roles_app.command("list")
def roles_list(ctx: typer.Context) -> None:
    """List roles with their scopes and member counts."""

    async def op(session: Any, _actor: str | None) -> list[tuple[IAMRole, list[str], int]]:
        rows = []
        for role, scopes in await _svc().list_roles(session):
            members = await _svc()._role_members(session, role.id)
            rows.append((role, scopes, len(members)))
        return rows

    rows = _execute(ctx, op)
    table = Table("Role", "Active", "Members", "Scopes")
    for role, scopes, members in sorted(rows, key=lambda r: r[0].name):
        table.add_row(
            role.name,
            "yes" if role.is_active else "[yellow]disabled[/yellow]",
            str(members),
            ", ".join(sorted(scopes)) or "[dim]none[/dim]",
        )
    console.print(table)


@roles_app.command("create")
def roles_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Role name, e.g. recruiter.")],
    description: Annotated[
        str | None, typer.Option("--description", help="What the role is for.")
    ] = None,
    scope: Annotated[
        list[str] | None, typer.Option("--scope", "-s", help="A scope to grant (repeatable).")
    ] = None,
) -> None:
    """Create a role."""

    async def op(session: Any, actor: str | None) -> None:
        await _svc().create_role(
            session, name=name, description=description, scopes=list(dict.fromkeys(scope or []))
        )
        _audit(actor, "roles create", name)

    _execute(ctx, op)
    _done(f"Created role '{name}'.")


@roles_app.command("delete")
def roles_delete(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    force: Annotated[
        bool, typer.Option("--force", help="Delete even when users still hold the role.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask to confirm.")] = False,
) -> None:
    """Delete a role (refused while it has members unless --force)."""
    if not yes and not typer.confirm(f"Delete role '{name}'?"):
        raise typer.Exit(1)

    async def op(session: Any, actor: str | None) -> None:
        role = await _role(session, name)
        await _svc().delete_role(session, role.id, require_empty=not force)
        _audit(actor, "roles delete", name)

    _execute(ctx, op)
    _done(f"Deleted role '{name}'.")


def _set_active(ctx: typer.Context, name: str, active: bool) -> None:
    async def op(session: Any, actor: str | None) -> None:
        role = await _role(session, name)
        await _svc().set_role_active(session, role.id, active)
        _audit(actor, "roles enable" if active else "roles disable", name)

    _execute(ctx, op)
    _done(f"Role '{name}' is {'enabled' if active else 'disabled'}.")


@roles_app.command("enable")
def roles_enable(ctx: typer.Context, name: Annotated[str, typer.Argument()]) -> None:
    """Enable a role again."""
    _set_active(ctx, name, True)


@roles_app.command("disable")
def roles_disable(ctx: typer.Context, name: Annotated[str, typer.Argument()]) -> None:
    """Disable a role: it keeps its members and scopes but grants nothing until enabled."""
    _set_active(ctx, name, False)


@roles_app.command("grant")
def roles_grant(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    scope: Annotated[str, typer.Argument(help="e.g. candidate:read")],
) -> None:
    """Grant a scope to a role."""

    async def op(session: Any, actor: str | None) -> None:
        role = await _role(session, name)
        await _svc().grant_scope(session, role.id, scope)
        _audit(actor, "roles grant", f"{name} {scope}")

    _execute(ctx, op)
    _done(f"Role '{name}' grants '{scope}'.")


@roles_app.command("revoke")
def roles_revoke(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    scope: Annotated[str, typer.Argument()],
) -> None:
    """Take a scope away from a role (its holders are signed out)."""

    async def op(session: Any, actor: str | None) -> None:
        role = await _role(session, name)
        await _svc().revoke_scope(session, role.id, scope)
        _audit(actor, "roles revoke", f"{name} {scope}")

    _execute(ctx, op)
    _done(f"Role '{name}' no longer grants '{scope}'.")


@roles_app.command("add-user")
def roles_add_user(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Role name.")],
    email: Annotated[str, typer.Argument(help="User email.")],
) -> None:
    """Give a user a role."""

    async def op(session: Any, actor: str | None) -> None:
        role = await _role(session, name)
        user = await _user(session, email)
        await _svc().assign_role(session, user.id, role.id)
        _audit(actor, "roles add-user", f"{name} {email}")

    _execute(ctx, op)
    _done(f"{email} holds '{name}'.")


@roles_app.command("remove-user")
def roles_remove_user(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Role name.")],
    email: Annotated[str, typer.Argument(help="User email.")],
) -> None:
    """Take a role away from a user (they are signed out)."""

    async def op(session: Any, actor: str | None) -> None:
        role = await _role(session, name)
        user = await _user(session, email)
        await _svc().revoke_role(session, user.id, role.id)
        _audit(actor, "roles remove-user", f"{name} {email}")

    _execute(ctx, op)
    _done(f"{email} no longer holds '{name}'.")


# ── users ─────────────────────────────────────────────────────────────────────


@users_app.command("list")
def users_list(ctx: typer.Context) -> None:
    """List users with their directory and roles."""

    async def op(session: Any, _actor: str | None) -> list[tuple[IAMUser, list[str]]]:
        users: list[tuple[IAMUser, list[str]]] = await _svc().list_users(session)
        return users

    table = Table("Email", "Name", "Directory", "Active", "Roles")
    for user, roles in sorted(_execute(ctx, op), key=lambda p: p[0].email):
        name = " ".join(p for p in (user.first_name, user.last_name) if p)
        table.add_row(
            user.email,
            name,
            user.directory,
            "yes" if user.is_active else "[yellow]disabled[/yellow]",
            ", ".join(sorted(roles)) or "[dim]none[/dim]",
        )
    console.print(table)


@users_app.command("create")
def users_create(
    ctx: typer.Context,
    email: Annotated[str, typer.Argument()],
    first_name: Annotated[str | None, typer.Option("--first-name")] = None,
    last_name: Annotated[str | None, typer.Option("--last-name")] = None,
    phone: Annotated[str | None, typer.Option("--phone")] = None,
    role: Annotated[
        list[str] | None, typer.Option("--role", "-r", help="A role to give (repeatable).")
    ] = None,
    no_password: Annotated[
        bool,
        typer.Option(
            "--no-password", help="Create the user with no password; give them `users invite`."
        ),
    ] = False,
    directory: Annotated[
        str, typer.Option("--directory", help="The directory of people to put the user in.")
    ] = "default",
) -> None:
    """Create a user. The password is prompted (or TUVL_IAM_NEW_PASSWORD) unless --no-password."""
    password = None if no_password else _new_password(email)

    async def op(session: Any, actor: str | None) -> None:
        roles = [await _role(session, name) for name in dict.fromkeys(role or [])]
        user, _ = await _svc().create_user(
            session,
            email=email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            phone_number=phone,
            directory=directory,
        )
        for held in roles:
            await _svc().assign_role(session, user.id, held.id)
        _audit(actor, "users create", email)

    _execute(ctx, op)
    _done(f"Created {email}.")


@directories_app.command("list")
def directories_list(ctx: typer.Context) -> None:
    """List the directories of people and how many people each holds."""
    from tuvl.core.auth import directories

    async def op(session: Any, _actor: str | None) -> list[Any]:
        return await directories.list_all(session)

    table = Table("Id", "Name", "People", "Description")
    for row, people in _execute(ctx, op):
        table.add_row(row.id, row.name, str(people), row.description or "")
    console.print(table)


@directories_app.command("create")
def directories_create(
    ctx: typer.Context,
    directory_id: Annotated[
        str, typer.Argument(metavar="ID", help="Lowercase letters, digits, - and _.")
    ],
    name: Annotated[str, typer.Option("--name", help="The name people see.")],
    description: Annotated[str | None, typer.Option("--description")] = None,
) -> None:
    """Add a directory of people."""
    from tuvl.core.auth import directories

    problems = [
        directories.id_problem(directory_id),
        *directories.problems(name=name, description=description),
    ]
    if any(problems):
        raise _fail("; ".join(p for p in problems if p))

    async def op(session: Any, actor: str | None) -> None:
        try:
            await directories.create(session, directory_id, name, description, actor or "cli")
        except directories.DirectoryExistsError:
            raise _fail(f"A directory '{directory_id}' exists.") from None
        _audit(actor, "directories create", directory_id)

    _execute(ctx, op)
    _done(f"Created directory {directory_id}.")


@users_app.command("invite")
def users_invite(
    ctx: typer.Context,
    email: Annotated[str, typer.Argument()],
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="Your app's set-password address with {token} where the token goes, "
            "for example 'https://app.example.com/#/set-password?token={token}'. Without it only the token is printed.",
        ),
    ] = None,
    hours: Annotated[int, typer.Option("--hours", help="How long the link works (1 to 720).")] = 72,
) -> None:
    """Make a one-time link for a user to set their own password, and print it.

    The link or token is the only thing written to stdout, so it can be captured; send it to the user
    yourself. It works once, and a newer one replaces an older unused one.
    """
    if url is not None and "{token}" not in url:
        raise _fail("--url must contain {token}, where the token goes.", 2)

    async def op(session: Any, actor: str | None) -> tuple[str, datetime.datetime]:
        user = await _user(session, email)
        token, expires = await _svc().issue_password_token(session, user.id, ttl_hours=hours)
        _audit(actor, "users invite", email)
        return str(token), expires

    token, expires = _execute(ctx, op)
    err.print(
        f"[green]✓[/green] Link for {email}, one use, valid until {expires:%Y-%m-%d %H:%M} UTC:"
    )
    typer.echo(url.replace("{token}", token) if url else token)


def _set_user_active(ctx: typer.Context, email: str, active: bool) -> None:
    async def op(session: Any, actor: str | None) -> None:
        user = await _user(session, email)
        await _svc().update_user(session, user.id, is_active=active)
        _audit(actor, "users enable" if active else "users disable", email)

    _execute(ctx, op)
    _done(f"{email} is {'enabled' if active else 'disabled'}.")


@users_app.command("enable")
def users_enable(ctx: typer.Context, email: Annotated[str, typer.Argument()]) -> None:
    """Let a disabled user sign in again."""
    _set_user_active(ctx, email, True)


@users_app.command("unlock")
def users_unlock(ctx: typer.Context, email: Annotated[str, typer.Argument()]) -> None:
    """Let a user who is made to wait after failed sign-ins try again now."""

    async def op(session: Any, actor: str | None) -> bool:
        was_waiting = await _svc().unlock_login(session, email)
        _audit(actor, "users unlock", email)
        return bool(was_waiting)

    _done(f"{email} can sign in again." if _execute(ctx, op) else f"{email} was not waiting.")


@users_app.command("disable")
def users_disable(ctx: typer.Context, email: Annotated[str, typer.Argument()]) -> None:
    """Stop a user signing in (their sessions end)."""
    _set_user_active(ctx, email, False)


# ── scopes and project checks ─────────────────────────────────────────────────


def _project_scopes() -> dict[str, list[str]]:
    """Scope → what it guards, from the loaded project."""
    from tuvl.core.auth.scopes import scope_catalogue

    catalogue = scope_catalogue()
    guards: dict[str, list[str]] = {}
    for model, scopes in catalogue["crud"].items():
        for scope in scopes:
            guards.setdefault(scope, []).append(f"model {model}")
    for workflow, scopes in catalogue["workflows"].items():
        for scope in scopes:
            guards.setdefault(scope, []).append(f"workflow {workflow}")
    for scope in catalogue["system"]:
        guards.setdefault(scope, []).append("IAM administration")
    return guards


@scopes_app.command("list")
def scopes_list(ctx: typer.Context) -> None:
    """List the scopes this project enforces and what each guards."""
    opts: _Opts = ctx.find_object(_Opts)  # type: ignore[assignment]
    _load_config(opts)
    table = Table("Scope", "Guards")
    for scope, guards in sorted(_project_scopes().items()):
        table.add_row(scope, ", ".join(sorted(guards)))
    console.print(table)


@iam_app.command("check")
def check_cmd(ctx: typer.Context) -> None:
    """Is every scope this project enforces granted by an active role? Exits 1 if not.

    Run it after a release that adds a scope: new routes answer 403 until a role grants it.
    """

    async def op(session: Any, _actor: str | None) -> tuple[dict[str, list[str]], set[str]]:
        granted: set[str] = set()
        for role, scopes in await _svc().list_roles(session):
            if role.is_active:
                granted.update(scopes)
        return _project_scopes(), granted  # the project is loaded by now

    guards, granted = _execute(ctx, op)
    missing = {s: g for s, g in guards.items() if s not in granted}
    if not missing:
        _done(f"All {len(guards)} scopes the project enforces are granted by an active role.")
        return
    table = Table("Scope with no active role", "Guards")
    for scope, where in sorted(missing.items()):
        table.add_row(scope, ", ".join(sorted(where)))
    err.print(table)
    err.print("Grant them with: tuvl iam roles grant <role> <scope>")
    raise typer.Exit(1)


@iam_app.command("reset-admin")
def reset_admin_cmd(
    ctx: typer.Context,
    email: Annotated[str, typer.Argument(help="Administrator to create or recover.")],
) -> None:
    """Break-glass: make EMAIL an active administrator with a new password. Asks for no login.

    Creates the user if missing, re-enables the account, and restores the superadmin role with
    iam:admin. Use it only when no administrator can sign in.
    """
    password = _new_password(email)

    async def op(session: Any, actor: str | None) -> None:
        await _svc().reset_admin(session, email=email, password=password)
        _audit(actor, "reset-admin", email)

    _execute(ctx, op, auth=False)
    _done(f"{email} is an active administrator.")


# ── export (developer toolchain) ──────────────────────────────────────────────


def export_cmd(
    ctx: typer.Context,
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Write to this file instead of stdout.")
    ] = None,
) -> None:
    """Write the live roles as a RoleSeed document for the next fresh database.

    Roles and scopes only: never users or passwords. Disabled roles are left out.
    """
    import yaml

    async def op(session: Any, _actor: str | None) -> list[dict[str, Any]]:
        roles = []
        for role, scopes in await _svc().list_roles(session):
            if not role.is_active:
                continue
            entry: dict[str, Any] = {"name": role.name}
            if role.description:
                entry["description"] = role.description
            if scopes:
                entry["scopes"] = sorted(scopes)
            roles.append(entry)
        return sorted(roles, key=lambda r: r["name"])

    from tuvl.core.config import settings

    # a developer's own database has no administrator to sign in as; production always asks
    roles = _execute(ctx, op, auth=settings.is_production)
    if not roles:
        raise _fail("There are no active roles to export.")
    text = yaml.safe_dump(
        {"kind": "RoleSeed", "spec": {"roles": roles}}, sort_keys=False, allow_unicode=True
    )
    if out is None:
        console.print(text, end="", markup=False, highlight=False)
    else:
        out.write_text(text)
        _done(f"Wrote {len(roles)} role(s) to {out}.")


if toolchain_installed():
    iam_app.command("export")(export_cmd)
else:
    from tuvl.cli.verbs import _hint

    iam_app.command(
        "export",
        hidden=True,
        context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    )(_hint("iam export"))


# ── Central IAM: OpenID clients and their roles ───────────────────────────────


def _oidc() -> Any:
    from tuvl.core.oidc import service

    return service


@clients_app.command("list")
def clients_list(ctx: typer.Context) -> None:
    """List the OIDCClient applications (files, and the ones an administrator registered) and how many
    roles each published."""

    async def op(session: Any, _actor: str | None) -> tuple[list[Any], list[Any]]:
        from tuvl.core.oidc import stored_clients

        return list(await _oidc().catalogue(session)), await stored_clients.list_rows(session)

    published, rows = _execute(ctx, op)
    from tuvl.core.oidc.clients import CLIENT_REGISTRY

    table = Table("Client", "Source", "Redirect URIs", "ID token", "Roles")

    def add(client_id: str, source: str, uris: Any, alg: str) -> None:
        roles = sum(1 for r in published if r.client_id == client_id and not r.retired)
        table.add_row(client_id, source, "\n".join(uris), alg, str(roles))

    for client in sorted(CLIENT_REGISTRY.values(), key=lambda c: c.client_id):
        add(client.client_id, "file", client.redirect_uris, client.id_token_alg)
    for row in rows:
        if row.client_id in CLIENT_REGISTRY:
            source = "stored, shadowed by a file"
        else:
            source = "stored" if row.enabled else "stored, off"
        add(row.client_id, source, row.redirect_uris, row.id_token_alg)
    console.print(table)


@app_roles_app.command("list")
def app_roles_list(
    ctx: typer.Context,
    client: Annotated[
        str | None, typer.Option("--client", help="Only this client's roles.")
    ] = None,
) -> None:
    """List the roles client applications published."""

    async def op(session: Any, _actor: str | None) -> list[Any]:
        return list(await _oidc().catalogue(session, client))

    table = Table("Client", "Role", "Description", "Scopes")
    for row in _execute(ctx, op):
        table.add_row(
            row.client_id,
            row.name + (" [yellow](retired)[/yellow]" if row.retired else ""),
            row.description or "",
            ", ".join(row.scopes) or "[dim]none[/dim]",
        )
    console.print(table)


@app_roles_app.command("show")
def app_roles_show(
    ctx: typer.Context, email: Annotated[str, typer.Argument(help="User email.")]
) -> None:
    """The client roles a user holds, directly or through their roles."""

    async def op(session: Any, _actor: str | None) -> dict[str, list[str]]:
        user = await _user(session, email)
        return dict(await _oidc().user_app_roles(session, user.id))

    held = _execute(ctx, op)
    if not held:
        console.print(f"{email} holds no client roles.")
    for client_id, roles in held.items():
        console.print(f"{client_id}: {', '.join(roles)}")


def _lookup(exc: LookupError) -> typer.Exit:
    return _fail(str(exc))


@app_roles_app.command("assign")
def app_roles_assign(
    ctx: typer.Context,
    email: Annotated[str, typer.Argument(help="User email.")],
    client: Annotated[str, typer.Argument(help="Client id, e.g. hr.")],
    role: Annotated[str, typer.Argument(help="A role the client published.")],
) -> None:
    """Give a user a client application's role."""

    async def op(session: Any, actor: str | None) -> None:
        user = await _user(session, email)
        try:
            await _oidc().assign_app_role(
                session,
                user.id,
                client,
                role,
                given_by=_oidc().giver("command_line", actor) if actor else None,
            )
        except LookupError as exc:
            raise _lookup(exc) from None
        _audit(actor, "app-roles assign", f"{email} {client}:{role}")

    _execute(ctx, op)
    _done(f"{email} holds {client}:{role} (from their next sign-in or refresh there).")


@app_roles_app.command("revoke")
def app_roles_revoke(
    ctx: typer.Context,
    email: Annotated[str, typer.Argument(help="User email.")],
    client: Annotated[str, typer.Argument(help="Client id.")],
    role: Annotated[str, typer.Argument(help="Client role.")],
) -> None:
    """Take a client role from a user (a role that carries it still gives it)."""

    async def op(session: Any, actor: str | None) -> bool:
        user = await _user(session, email)
        removed = bool(await _oidc().revoke_app_role(session, user.id, client, role))
        _audit(actor, "app-roles revoke", f"{email} {client}:{role}")
        return removed

    if not _execute(ctx, op):
        raise _fail(f"{email} does not hold {client}:{role} directly.")
    _done(f"{email} no longer holds {client}:{role} directly.")


@app_roles_app.command("grant")
def app_roles_grant(
    ctx: typer.Context,
    role: Annotated[str, typer.Argument(help="A role of this provider, e.g. finance-team.")],
    client: Annotated[str, typer.Argument(help="Client id.")],
    app_role: Annotated[str, typer.Argument(help="The client's role it carries.")],
) -> None:
    """Make a role here carry a client role: everyone holding it gets that role in the client."""

    async def op(session: Any, actor: str | None) -> None:
        found = await _role(session, role)
        try:
            await _oidc().grant_to_role(session, found.id, client, app_role)
        except LookupError as exc:
            raise _lookup(exc) from None
        _audit(actor, "app-roles grant", f"{role} -> {client}:{app_role}")

    _execute(ctx, op)
    _done(f"'{role}' carries {client}:{app_role}.")


@app_roles_app.command("ungrant")
def app_roles_ungrant(
    ctx: typer.Context,
    role: Annotated[str, typer.Argument(help="A role of this provider.")],
    client: Annotated[str, typer.Argument(help="Client id.")],
    app_role: Annotated[str, typer.Argument(help="The client role.")],
) -> None:
    """Stop a role here carrying a client role."""

    async def op(session: Any, actor: str | None) -> bool:
        found = await _role(session, role)
        removed = bool(await _oidc().ungrant_from_role(session, found.id, client, app_role))
        _audit(actor, "app-roles ungrant", f"{role} -> {client}:{app_role}")
        return removed

    if not _execute(ctx, op):
        raise _fail(f"'{role}' does not carry {client}:{app_role}.")
    _done(f"'{role}' no longer carries {client}:{app_role}.")


@iam_app.command("publish-roles")
def publish_roles(
    ctx: typer.Context,
    provider: Annotated[
        str | None, typer.Option("--provider", help="Only this federation provider.")
    ] = None,
) -> None:
    """Send this module's roles to its central tuvl IAM (federation files with provider: tuvl).

    Asks for no sign-in: it changes no access here, and a module signed in through a central IAM
    usually has no local password to sign in with."""
    from tuvl.core.oidc import connector

    async def op(session: Any, actor: str | None) -> list[tuple[str, Any]]:
        names = connector.tuvl_providers()
        if provider is not None:
            if provider not in names:
                raise _fail(f"'{provider}' is not a provider: tuvl federation file.")
            names = [provider]
        if not names:
            raise _fail("No federation file has provider: tuvl.")
        results = []
        for name in names:
            try:
                results.append((name, await connector.publish_roles(session, name)))
            except connector.ProviderError as exc:
                raise _fail(f"{name}: {exc}") from None
        _audit(actor, "publish-roles", ", ".join(names))
        return results

    for name, result in _execute(ctx, op, auth=False):
        _done(
            f"{name}: {result.get('roles', 0)} roles published "
            f"({result.get('added', 0)} new, {result.get('retired', 0)} retired)."
        )
