"""``tuvl deploy``: send this project to a tuvl cloud (cloud.tuvl.io), with a client token.

Without ``--prod``, ``--bundle`` or ``--archive`` it sends the working folder, as it is, to the project's development sandbox on a platform that
offers them (TUVL-FR-0001); see :mod:`tuvl_insight.cli.commands.deploy_pack` for what goes up. With ``--prod`` it packages the project (or takes a
file you made), uploads it, follows the cloud's upload, build and deploy, and prints the address. A cloud whose ``GET /me`` lists ``bundle`` in
``accepts`` gets what ``tuvl ship --format bundle`` makes, signed with your key and encrypted to the key the cloud publishes; any other cloud gets
``tuvl ship --format archive``. The token comes from ``TUVL_CLIENT_TOKEN``, standard input or a saved login, never from an argument. See
:mod:`tuvl_insight.cli.cloud`.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from tuvl.bundle import BundleError
from tuvl.contract import presence
from tuvl_insight import approvals, audit
from tuvl_insight.cli import cloud, webui
from tuvl_insight.cli.commands import deploy_pack
from tuvl_insight.coding_agents import delegated_by

console = Console()
err = Console(stderr=True)


def _fail(message: str, code: int = 1) -> typer.Exit:
    err.print(f"[red]{escape(message)}[/red]")
    return typer.Exit(code)


#: exit status while a deploy waits for a person's approval
WAITING = 3
KEEP_DIR = ".tuvl/deploy"
#: the approval actions: a person's approval of one never counts for the other
ACTION_PRODUCTION = "deploy"
ACTION_DEVELOPMENT = "deploy-development"
NO_DEVELOPMENT = (
    "This platform has no development sandboxes. Nothing was deployed. "
    "To deploy the signed bundle as before, run: tuvl deploy --prod"
)


def _attributed(project: Path, acting: str) -> str:
    from tuvl_insight.cli.commands.spec import _identity

    who = _identity(project)
    return f"{who} (by {acting})" if who else acting


def _approve_line(code: str, project: Path) -> str:
    return shlex.join(["tuvl", "approve", "deploy", code, "-d", str(project)])


def _gate(
    project_dir: Path,
    *,
    action: str,
    digest: str,
    target: str,
    what: str,
    keep: bytes | None = None,
    kind: str = "archive",
    ui_dir: Path | None = None,
    options: tuple[str, ...] = (),
) -> None:
    """A person at a terminal deploys directly. An agent or a script needs a person's approval of this exact digest."""
    agent = presence.agent_marker()
    if not agent and (presence.interactive() or presence.in_ci()):
        return
    project = project_dir.resolve()
    delegation = delegated_by(project, "deploy")
    if delegation:
        acting = presence.acting_agent() or "an agent"
        approved = approvals.record(
            project,
            action,
            digest,
            target,
            by=_attributed(project, acting),
            extra={"agent": acting, "delegated_by": delegation},
        )
        approvals.consume(project, approved)
        console.print(
            f"{escape(delegation)} lets {escape(acting)} deploy; deploying {escape(what)}."
        )
        return
    found = approvals.find(project, action, digest, target)
    if found:
        approvals.consume(project, found)
        console.print(f"Approved by {escape(found.get('detail', ''))}; deploying {escape(what)}.")
        return
    checked = audit.verify(project)
    if not checked.ok:
        err.print(
            f"[yellow]The audit ledger does not verify ({escape(checked.problem)}): no approval in it "
            "counts until that is resolved (`tuvl audit verify`).[/yellow]"
        )
    code = approvals.short(digest)
    waiting = project / KEEP_DIR / f"{code}.json"
    waiting.parent.mkdir(parents=True, exist_ok=True)
    waiting.write_text(
        json.dumps({"digest": digest, "target": target, "what": what, "action": action})
    )
    lines = [
        f"[yellow bold]Waiting for a person's approval.[/yellow bold] {escape(what)} goes to {escape(target)}.",
        f"Digest {code}. A person runs, in their own terminal:",
        f"  [bold]{escape(_approve_line(code, project))}[/bold]",
    ]
    if keep is not None:
        kept = project / KEEP_DIR / f"{code}{'.tuvlpkg' if kind == 'bundle' else '.tar.gz'}"
        kept.write_bytes(keep)
        again = shlex.join(
            ["tuvl", "deploy", "-d", str(project), f"--{kind}", str(kept), "--url", target]
            + (["--ui", str(ui_dir.resolve())] if ui_dir else [])
            + list(options)
        )
        lines.append(f"Then deploy exactly this {kind}: [bold]{escape(again)}[/bold]")
    else:
        lines.append("Then run the same command again.")
    console.print(Panel("\n".join(lines), title="tuvl deploy", border_style="yellow"))
    raise typer.Exit(WAITING)


def _ship(
    project_dir: Path, out: Path, *, allow_dirty: bool, allow_incomplete: bool, strict: bool
) -> Path:
    """Package the project as an archive with `tuvl ship`, the same command you would run yourself."""
    cmd = [
        sys.executable,
        "-c",
        "from tuvl.cli.main import main; main()",
        "ship",
        "--format",
        "archive",
        "--archive-format",
        "tar.gz",
        "--out",
        str(out),
        "-d",
        str(project_dir),
    ]
    cmd += [
        flag
        for flag, on in (
            ("--allow-dirty", allow_dirty),
            ("--allow-incomplete", allow_incomplete),
            ("--strict", strict),
        )
        if on
    ]
    console.print("[bold]Packaging[/bold] the project with `tuvl ship --format archive`...")
    done = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603 - our own interpreter and arguments
    if done.returncode != 0:
        err.print((done.stdout + done.stderr)[-2000:])
        raise _fail(
            "`tuvl ship` did not succeed, so nothing was uploaded. Fix what it reports and run `tuvl deploy --prod` again."
        )
    found = sorted(out.glob("*.tar.gz"))
    if not found:
        raise _fail("`tuvl ship` made no archive, so nothing was uploaded.")
    return found[-1]


def _ship_bundle(
    api: cloud.Cloud,
    project_dir: Path,
    out: Path,
    *,
    sign_key: str | None,
    ui: Path | None,
    no_ui: bool,
    allow_dirty: bool,
    allow_incomplete: bool,
    strict: bool,
) -> Path:
    """Package the project as `tuvl ship --format bundle` does, signed with your key and encrypted to the cloud's."""
    from tuvl.bundle import crypto
    from tuvl_insight.cli.commands import ship_bundle
    from tuvl_insight.cli.commands.ship import _bundle_steps, _project_meta

    published = api.bundle_key()
    key_id = published.get("key_id")
    try:
        public = crypto.b64d(
            str(published.get("public_key") or ""), size=crypto.KEY_BYTES, what="its public key"
        )
        if not isinstance(key_id, str) or not key_id.strip():
            raise BundleError("bad_recipient_key_id", "it has no key id")
    except BundleError as exc:
        raise _fail(
            f"The cloud's bundle key cannot be used ({exc.message}), so nothing was uploaded."
        ) from None
    # a file, so the cloud's value is only ever read as a key (a key option also takes env:NAME or a path)
    recipient = out / "cloud-bundle-key.pub"
    recipient.write_text(crypto.b64e(public))
    try:
        keys = ship_bundle.resolve_keys(
            sign_key=sign_key,
            encrypt_to=str(recipient),
            recipient_key_id=key_id,
            no_encrypt=False,
        )
    except BundleError as exc:
        if exc.code == "sign_key_missing":
            raise _no_signing_key(api.url) from None
        raise _fail(f"The bundle cannot be signed: {exc.message}") from None
    project = project_dir.resolve()
    slug, version = _project_meta(project)
    target = out / f"{slug}-{version}.tuvlpkg"
    console.print("[bold]Packaging[/bold] the project with `tuvl ship --format bundle`...")
    try:
        _bundle_steps(
            project,
            strict=strict,
            extra=(),
            allow_incomplete=allow_incomplete,
            allow_dirty=allow_dirty,
            output=target,
            keys=keys,
            allow_unlocked_deps=False,
            ui_dir=ship_bundle.resolve_ui(ui.absolute() if ui else None, no_ui),
        )
    except BundleError as exc:
        raise _fail(
            f"`tuvl ship --format bundle` stopped ({exc.code}: {exc.message}), so nothing was uploaded."
        ) from None
    except typer.Exit as exc:
        if exc.exit_code:
            raise _fail(
                "`tuvl ship --format bundle` did not succeed, so nothing was uploaded. Fix what it reports and run `tuvl deploy --prod` again."
            ) from None
        raise
    return target


def _no_signing_key(base: str) -> typer.Exit:
    err.print(
        "[red]A bundle is signed with your own key, and none was given (--sign-key or TUVL_BUNDLE_SIGN_KEY); "
        "nothing was uploaded.[/red] Make one once:\n"
        "  tuvl generate key --type bundle-sign --write\n"
        '  export TUVL_BUNDLE_SIGN_KEY="$(cat ~/.tuvl/keys/bundle-sign.key)"\n'
        f"and register its public half, ~/.tuvl/keys/bundle-sign.pub, in the console of {escape(base)} "
        "(Settings, Bundle signing keys). Then run `tuvl deploy --prod` again."
    )
    return typer.Exit(1)


def _envelope(blob: bytes) -> dict[str, Any]:
    """A bundle's envelope, read without checking the signature (the cloud checks it): which project and engine it is for."""
    from tuvl.bundle import ENVELOPE_NAME, FORMAT, verifier

    entries = verifier.read_ustar(blob, max_entries=3)
    if not entries or entries[0][0] != ENVELOPE_NAME:
        raise BundleError("bad_layout", f"it does not start with {ENVELOPE_NAME}")
    try:
        meta = json.loads(entries[0][1])
    except ValueError:
        meta = None
    if not isinstance(meta, dict) or meta.get("format") != FORMAT:
        raise BundleError("bad_envelope", f"its envelope is not {FORMAT}")
    return meta


def _kind(offered: set[str], *, archive: Path | None, bundle: Path | None) -> str:
    """What this deploy sends: the file given, else a bundle when the cloud takes one, else an archive."""
    kind = "archive" if archive else "bundle" if bundle or "bundle" in offered else "archive"
    if kind in offered:
        return kind
    if archive:
        raise _fail(
            "This cloud takes bundles, not archives: run `tuvl deploy --prod` without --archive (it builds a bundle for this cloud), "
            "or pass --bundle FILE.",
            2,
        )
    if bundle:
        raise _fail(
            "This cloud does not take bundles: run `tuvl deploy --prod` without --bundle (it packages an archive), or pass --archive FILE.",
            2,
        )
    raise _fail(
        f"This cloud takes {', '.join(sorted(offered)) or 'nothing'}; this tuvl sends an archive or a bundle."
    )


def _ui_left_out(project_dir: Path, folder: Path) -> None:
    """A ui/ folder went with an archive by convention; a bundle carries only the UI config.yaml (or --ui) names."""
    from tuvl.bundle import ui as bundle_ui

    try:
        if bundle_ui.configured(project_dir) is not None:
            return
    except BundleError:
        return  # the build reports a broken setting
    console.print(
        f"[yellow]{escape(folder.name)}/ holds a web UI, but config.yaml names none (spec.ui.dir), so the bundle carries "
        "no web UI. Set spec.ui.dir in config.yaml or pass --ui to deploy it.[/yellow]"
    )


def _public_key_file(sign_key: str | None, public: str) -> Path | None:
    """The .pub file that holds *public*: beside the --sign-key file (as `tuvl generate key --write` names them), or the default one."""
    places = [Path.home() / ".tuvl" / "keys" / "bundle-sign.pub"]
    if sign_key and Path(sign_key).expanduser().is_file():
        places.insert(0, Path(sign_key).expanduser().with_suffix(".pub"))
    for path in places:
        try:
            if public and path.is_file() and path.read_text().strip() == public:
                return path
        except (OSError, UnicodeDecodeError):
            continue
    return None


def _refused(
    exc: cloud.CloudError, meta: dict[str, Any], *, sign_key: str | None, base: str, given: bool
) -> typer.Exit | None:
    """What a coded refusal of a bundle means and what to do, or ``None`` for one without a known code. The cloud names a
    missing secret, never sends its value, and none is printed here."""
    body, made_for = exc.body, escape(str(meta.get("tuvl_version") or "an unknown version"))
    signer = meta.get("signer")
    signer = signer if isinstance(signer, dict) else {}
    encryption = meta.get("encryption")
    encryption = encryption if isinstance(encryption, dict) else {}
    if exc.code == "signer-unknown":
        public = str(signer.get("public_key") or "")
        found = _public_key_file(sign_key, public)
        lines = [
            "It does not know the key that signed the bundle, key id "
            f"[bold]{escape(str(body.get('key_id') or signer.get('key_id') or ''))}[/bold].",
            f"Register its public half in the console of {escape(base)} (Settings, Bundle signing keys): "
            + (f"the file [bold]{escape(str(found))}[/bold]" if found else escape(public))
            + ". Then run `tuvl deploy --prod` again.",
        ]
    elif exc.code == "missing-secrets":
        names = body.get("names")
        listed = [n for n in names if isinstance(n, str)] if isinstance(names, list) else []
        lines = [
            f"Not set: [bold]{escape(', '.join(listed) or 'see above')}[/bold].",
            f"Enter them on the app's page in the console of {escape(base)}, then run `tuvl deploy --prod` again.",
        ]
    elif exc.code == "engine-too-old":
        lines = [
            f"The bundle was made for tuvl [bold]{made_for}[/bold], newer than the cloud's engine (named above). "
            "Deploy when the cloud offers it, or ask the cloud's operator."
        ]
    elif exc.code == "bundle-too-old":
        lines = [
            f"The bundle was made for tuvl [bold]{made_for}[/bold], older than the engines the cloud runs (named above). "
            "Upgrade the project (`tuvl upgrade project --to VERSION`) and deploy again."
        ]
    elif exc.code == "cannot-decrypt":
        lines = [
            "It cannot open the bundle, which is encrypted to key "
            f"{escape(str(encryption.get('recipient_key_id') or 'none'))}. "
            + (
                "Run `tuvl deploy --prod` without --bundle: it encrypts to the key the cloud publishes."
                if given
                else "The cloud's key may have changed while this ran: run `tuvl deploy --prod` again."
            )
        ]
    elif exc.code == "bad-bundle":
        lines = [
            "It cannot read the bundle."
            + (" Run `tuvl deploy --prod` without --bundle to build it again." if given else "")
        ]
    else:
        return None
    err.print(f"[red]The cloud refused the bundle: {escape(str(exc))}[/red]\n" + "\n".join(lines))
    return typer.Exit(1)


def deploy_cmd(
    ctx: typer.Context,
    project_dir: Path = typer.Option(
        Path("."),
        "--project-dir",
        "-d",
        help="Path to the tuvl project.",
        exists=True,
        file_okay=False,
    ),
    prod: bool = typer.Option(
        False,
        "--prod",
        help="Deploy the project to production: the signed bundle (or archive) the platform takes, as `tuvl deploy` did before development sandboxes. Without it, the working folder goes to the project's development sandbox. --archive and --bundle imply it.",
    ),
    region: str | None = typer.Option(
        None,
        "--region",
        help="The region to deploy to, for a platform with several (lower case letters, digits and hyphens, starting with a letter, at most 40 characters). Default: spec.deploy.region in config.yaml, then the platform's own default; nothing is sent when neither names one.",
    ),
    archive: Path | None = typer.Option(
        None,
        "--archive",
        help="Deploy this archive (made by `tuvl ship --format archive`) to production instead of packaging the project.",
        exists=True,
        dir_okay=False,
    ),
    bundle: Path | None = typer.Option(
        None,
        "--bundle",
        help="Deploy this bundle (a .tuvlpkg encrypted to this cloud's key, such as the one a waiting deploy kept) instead of packaging the project.",
        exists=True,
        dir_okay=False,
    ),
    sign_key: str | None = typer.Option(
        None,
        "--sign-key",
        help="For a cloud that takes bundles: sign the bundle with this Ed25519 private key (a file holding base64, or env:NAME). Default: TUVL_BUNDLE_SIGN_KEY.",
    ),
    url: str | None = typer.Option(
        None,
        "--url",
        help=f"The cloud to deploy to (default: ${cloud.URL_ENV}, then {cloud.CLOUD_DEFAULT}).",
    ),
    plan: str = typer.Option(
        "hobby",
        "--plan",
        help="The hosting plan for a new project (hobby or standard); its price is taken from your wallet.",
    ),
    hostname: str | None = typer.Option(
        None,
        "--hostname",
        help="The name to serve a new deployment on (default: <project>.<the cloud's base domain>).",
    ),
    set_hostname: str | None = typer.Option(
        None,
        "--set-hostname",
        help="Change the name the deployed app is served on, and nothing else: nothing is packaged or uploaded. The app restarts behind the new name; the old name stops working.",
    ),
    check_dns: bool = typer.Option(
        False,
        "--check-dns",
        help="Check that a name is available and points at the cloud (the name of --hostname or --set-hostname, else the project's default name). Nothing is deployed.",
    ),
    project: str | None = typer.Option(
        None,
        "--project",
        help="The project to check or rename (default: the name in pyproject.toml).",
    ),
    ui: Path | None = typer.Option(
        None,
        "--ui",
        help="The folder holding the project's web UI (static files, index.html at its top). Default: ui/ in the project when it has an index.html.",
    ),
    no_ui: bool = typer.Option(
        False, "--no-ui", help="Deploy the backend only, even if the project has a ui/ folder."
    ),
    ui_only: bool = typer.Option(
        False,
        "--ui-only",
        help="Deploy only the web UI of a project that is already running; the backend is not packaged or uploaded.",
    ),
    admin_email: str | None = typer.Option(
        None,
        "--admin-email",
        envvar="TUVL_ADMIN_EMAIL",
        help="Create an administrator with this email in the new app; its password is made here, shown once, and kept nowhere.",
    ),
    no_admin: bool = typer.Option(
        False, "--no-admin", help="Do not create an administrator in the app."
    ),
    login: bool = typer.Option(
        False,
        "--login",
        help="Save a client token for this cloud (asked for with a hidden prompt) and exit.",
    ),
    logout: bool = typer.Option(
        False, "--logout", help="Forget the saved token for this cloud and exit."
    ),
    token_stdin: bool = typer.Option(
        False,
        "--token-stdin",
        help="Read the client token from standard input (for CI). It is never taken from an argument.",
    ),
    no_follow: bool = typer.Option(
        False, "--no-follow", help="Start the deployment and return; it continues on the cloud."
    ),
    allow_dirty: bool = typer.Option(
        False,
        "--allow-dirty",
        help="Pass to `tuvl ship`: package although the working tree has uncommitted changes.",
    ),
    allow_incomplete: bool = typer.Option(
        False,
        "--allow-incomplete",
        help="Pass to `tuvl ship`: package although some spec tasks are not done.",
    ),
    strict: bool = typer.Option(
        False, "--strict", help="Pass to `tuvl ship`: treat validation warnings as errors."
    ),
) -> None:
    """Send this project to a tuvl cloud with a client token (cloud.tuvl.io by default): the working folder to a development sandbox, or with --prod the signed bundle to production."""
    for noisy in ("httpx", "httpcore"):  # one line per request would bury the steps this prints
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        base = cloud.cloud_url(url)
    except cloud.CloudError as exc:
        raise _fail(str(exc), 2) from None
    if login or logout:
        raise _login_or_logout(base, login=login, token_stdin=token_stdin)
    piped = sys.stdin.read().strip() if token_stdin else None
    try:
        found = cloud.resolve_token(base, stdin_token=piped)
    except cloud.CloudError as exc:
        raise _fail(str(exc), 2) from None
    if found is None:
        raise _fail(
            f"No client token for {base}. Make one in the cloud's console (Customers, Deploy tokens), then either `export {cloud.TOKEN_ENV}=...` or run `tuvl deploy --login`."
        )
    token, source = found
    if admin_email and no_admin:
        raise _fail("--admin-email and --no-admin cannot be used together.", 2)
    production = prod or archive is not None or bundle is not None
    if region is not None and (check_dns or set_hostname or ui_only):
        raise _fail(
            "--region names where a deploy goes; it cannot be combined with --check-dns, --set-hostname or --ui-only.",
            2,
        )
    chosen = ""
    if not (check_dns or set_hostname or ui_only):
        chosen = _chosen_region(region, project_dir)
    if not production:
        source_of = ctx.get_parameter_source("admin_email")
        from_env = getattr(source_of, "name", "") != "COMMANDLINE"
        _refuse_production_options(
            {
                "--sign-key": sign_key,
                "--hostname": hostname,
                "--set-hostname": set_hostname,
                "--check-dns": check_dns,
                "--project": project,
                "--ui": ui,
                "--no-ui": no_ui,
                "--ui-only": ui_only,
                "--admin-email": None if from_env else admin_email,
                "--no-admin": no_admin,
                "--allow-dirty": allow_dirty,
                "--allow-incomplete": allow_incomplete,
                "--strict": strict,
            }
        )
        _deploy_development(
            project_dir,
            base=base,
            token=token,
            source=source,
            plan=plan,
            region=chosen,
            no_follow=no_follow,
        )
        return
    if archive and bundle:
        raise _fail("--archive and --bundle exclude each other: deploy one file.", 2)
    if sign_key and (archive or bundle):
        raise _fail(
            "--sign-key signs the bundle `tuvl deploy --prod` builds; it cannot be combined with --archive or --bundle.",
            2,
        )
    if bundle and (ui or no_ui):
        raise _fail(
            "--bundle deploys that file as it is, with the web UI inside it; it cannot be combined with --ui or --no-ui.",
            2,
        )
    if set_hostname and (archive or bundle or hostname or admin_email):
        raise _fail(
            "--set-hostname only renames the deployed app; it cannot be combined with --archive, --bundle, --hostname or --admin-email.",
            2,
        )
    if check_dns and (archive or bundle or admin_email):
        raise _fail(
            "--check-dns only checks a name; it cannot be combined with --archive, --bundle or --admin-email.",
            2,
        )
    if no_ui and (ui or ui_only):
        raise _fail("--no-ui cannot be combined with --ui or --ui-only.", 2)
    if ui_only and (archive or bundle or hostname or admin_email or set_hostname or check_dns):
        raise _fail(
            "--ui-only deploys just the web UI; it cannot be combined with --archive, --bundle, --hostname, --admin-email, --set-hostname or --check-dns.",
            2,
        )
    given: bytes | None = None
    if bundle:
        given = bundle.read_bytes()
        try:
            _envelope(given)
        except BundleError as exc:
            raise _fail(f"{bundle} is not a tuvl bundle: {exc.message}", 2) from None
    ui_pack = None
    if not no_ui and not (check_dns or set_hostname):
        try:
            ui_dir = (
                ui
                if (ui or ui_only)
                else (None if (archive or bundle) else webui.find_ui_dir(project_dir, None))
            )
            if ui_dir is None and ui_only:
                ui_dir = webui.find_ui_dir(project_dir, None)
            if ui_only and ui_dir is None:
                raise webui.UiError(
                    "there is no web UI to deploy: pass --ui FOLDER, or add ui/index.html to the project"
                )
            if ui_dir is not None:
                blob, count, skipped = webui.package(ui_dir)
                ui_pack = (blob, count, skipped, ui_dir)
        except webui.UiError as exc:
            raise _fail(f"The web UI cannot be deployed: {exc}", 2) from None
    try:
        api = cloud.Cloud(base, token)
        me = api.me()
        console.print(
            f"Deploying to [bold]{escape(base)}[/bold] as [bold]{escape(me.get('label', ''))}[/bold] for {escape(me.get('customer', ''))} (token from {source})."
        )
        wallet = me.get("wallet")
        if wallet is not None:
            console.print(f"Wallet: {wallet:,.0f} credits.")
        accepts = me.get("accepts")
        # a cloud from before bundles does not say what it accepts: it takes archives and a UI on its own
        offered = (
            {str(a) for a in accepts} if isinstance(accepts, list) else {"archive", "ui-upload"}
        )
        if check_dns or set_hostname:
            slug = project or _project_slug(project_dir)
            if check_dns:
                ok = _print_check(api.check_hostname(set_hostname or hostname or "", slug))
                raise typer.Exit(0 if ok else 1)
            new_name = (set_hostname or "").strip().lower()
            _gate(
                project_dir,
                action="deploy",
                digest=approvals.digest_bytes(f"rename:{slug}:{new_name}".encode()),
                target=base,
                what=f"renaming {slug} to {new_name}",
            )
            console.print(
                f"Changing the name of [bold]{escape(slug)}[/bold] to [bold]{escape(new_name)}[/bold]..."
            )
            job = _follow(api, api.set_hostname(slug, new_name))
            _finish(job, what="rename")
            return
        if ui_only:
            if "ui-upload" not in offered:
                raise _fail(
                    "This cloud takes the web UI inside the bundle, not on its own: name the folder in config.yaml "
                    "(spec.ui.dir) or pass --ui FOLDER, and run `tuvl deploy --prod` without --ui-only to deploy the app with its UI."
                    if "bundle" in offered
                    else "This cloud does not take a web UI on its own.",
                    2,
                )
            slug = project or _project_slug(project_dir)
            _gate(
                project_dir,
                action="deploy",
                digest=approvals.digest_bytes(b"ui:" + slug.encode() + b":" + ui_pack[0])
                if ui_pack
                else "",
                target=base,
                what=f"the web UI of {slug}",
            )
            result = _deploy_ui(api, slug, ui_pack, no_follow=no_follow)
            if result is None:
                return
            console.print(
                Panel(
                    "\n".join(_ui_lines(result)),
                    title="[green]tuvl deploy[/green]",
                    border_style="green",
                )
            )
            return
        email = "" if no_admin else (admin_email or "").strip()
        kind = _kind(offered, archive=archive, bundle=bundle)
        if kind == "archive" and ui_pack and "ui-upload" not in offered:
            raise _fail(
                "This cloud takes the web UI only inside a bundle: run `tuvl deploy --prod` without --archive, "
                "or add --no-ui to deploy the backend alone."
                if "bundle" in offered
                else "This cloud does not take a web UI: add --no-ui to deploy the backend alone.",
                2,
            )
        if kind == "bundle":
            if ui_pack and ui is None:
                _ui_left_out(project_dir, ui_pack[3])
            ui_pack = None  # the web UI travels inside the bundle
        meta: dict[str, Any] = {}
        with tempfile.TemporaryDirectory(prefix="tuvl-deploy-") as scratch:
            if kind == "bundle":
                # encryption takes a fresh key each time: build once, and approve and upload exactly these bytes
                built = bundle or _ship_bundle(
                    api,
                    project_dir,
                    Path(scratch),
                    sign_key=sign_key,
                    ui=ui,
                    no_ui=no_ui,
                    allow_dirty=allow_dirty,
                    allow_incomplete=allow_incomplete,
                    strict=strict,
                )
                blob = given if given is not None else built.read_bytes()
                meta = _envelope(blob)
                slug = str(meta.get("project_name") or "")
            else:
                built = (
                    archive
                    if archive
                    else _ship(
                        project_dir,
                        Path(scratch),
                        allow_dirty=allow_dirty,
                        allow_incomplete=allow_incomplete,
                        strict=strict,
                    )
                )
                blob = built.read_bytes()  # the bytes approved are the bytes uploaded
                slug = _slug_of(blob)
            if (
                not email
                and not no_admin
                and slug
                and slug not in {p["project"] for p in me.get("projects", [])}
                and sys.stdin.isatty()
                and sys.stdout.isatty()
            ):
                email = typer.prompt(
                    f"Administrator email for the new app {slug} (leave empty to skip)",
                    default="",
                    show_default=False,
                ).strip()
            name = (hostname or "").strip()
            digest = deploy_digest(
                blob,
                ui_pack[0] if ui_pack else None,
                plan=plan,
                hostname=name,
                admin_email=email,
                kind=kind,
                region=chosen,
            )
            _gate(
                project_dir,
                action="deploy",
                digest=digest,
                target=base,
                what=(
                    f"{slug or built.name}"
                    + (" as a signed bundle" if kind == "bundle" else "")
                    + (" with its web UI" if ui_pack else "")
                    + f"\nplan {plan}, host name {name or 'the default'}, "
                    + f"administrator {email or 'none'}"
                    + (f", region {chosen}" if chosen else "")
                ),
                keep=blob,
                kind=kind,
                ui_dir=ui_pack[3] if ui_pack else None,
                options=(
                    *("--plan", plan),
                    *(("--region", chosen) if chosen else ()),
                    *(("--hostname", name) if name else ()),
                    *(("--admin-email", email) if email else ("--no-admin",)),
                ),
            )
            password = envelope = ""
            if email:
                key = api.seal_key()
                password = cloud.generate_password()
                envelope = cloud.seal(key["public_key"], key["key_id"], password, slug=slug or "")
            console.print(f"Uploading [bold]{built.name}[/bold] ({len(blob) / 1024:,.0f} KB)...")
            if kind == "bundle":
                try:
                    started = api.start_bundle(
                        blob,
                        filename=built.name,
                        plan=plan,
                        hostname=name,
                        admin_email=email,
                        admin_envelope=envelope,
                        region=chosen,
                    )
                except cloud.CloudError as exc:
                    stop = _refused(
                        exc, meta, sign_key=sign_key, base=base, given=given is not None
                    )
                    if stop is None:
                        raise
                    raise stop from None
            else:
                started = api.start(
                    blob,
                    filename=built.name,
                    plan=plan,
                    hostname=name,
                    admin_email=email,
                    admin_envelope=envelope,
                    region=chosen,
                )
        if email:  # before anything that can end this command early: nobody else has the password
            _print_password(email, password)
        console.print(
            f"Deployment [bold]{started['id'][:8]}[/bold] for project [bold]{escape(started.get('project', ''))}[/bold] started."
        )
        if no_follow:
            console.print(
                "Follow it with the cloud's console, or run `tuvl deploy --prod` again; it keeps going on the cloud."
            )
            if ui_pack:
                console.print(
                    "[yellow]The web UI was not deployed: when the backend is up, run `tuvl deploy --prod --ui-only`.[/yellow]"
                )
            return
        job = _follow(api, started)
        result = _finish(job, what="deployment")
        ui_result = _deploy_ui(api, result.get("project", ""), ui_pack) if ui_pack else None
    except cloud.CloudError as exc:
        raise _fail(_refusal_text(exc, str(exc))) from None
    except subprocess.SubprocessError as exc:
        raise _fail(f"could not run `tuvl ship`: {exc}") from None
    app_url = (ui_result or {}).get("url") or result.get("url") or result.get("hostname", "")
    lines = [
        f"[green bold]Deployed.[/green bold]  [bold]{escape(app_url)}[/bold]",
        f"Project {escape(result.get('project', ''))} on the {escape(result.get('plan', ''))} plan",
    ]
    lines += (
        [
            f"Web UI: [bold]{escape(app_url)}[/bold]   Backend (API): [bold]{escape((ui_result or result).get('api_url', ''))}[/bold]"
        ]
        if ui_result
        else [f"Backend (API): [bold]{escape(result.get('api_url', ''))}[/bold]"]
        if result.get("api_url")
        else []
    )
    if result.get("release"):
        lines.append(f"Release {escape(str(result['release']))}")
    unset = result.get("unset")
    if isinstance(unset, list) and unset:
        lines.append(
            f"[yellow]Not set yet: {escape(', '.join(str(n) for n in unset))}. Enter them on the app's page in the console.[/yellow]"
        )
    admin_state = result.get("admin", "")
    if email and admin_state == "set":
        lines += [
            "",
            f"Administrator created: [bold]{escape(email)}[/bold]",
            "[dim]Its password is the one shown above, when the deployment started.[/dim]",
        ]
    elif email:
        lines += [
            "",
            f"[yellow]The app is running but its administrator could not be created ({escape(admin_state or 'no answer')}), so the password shown above does not work. Ask the cloud's operator to reset it.[/yellow]",
        ]
    lines += ["", "[dim]Check the name any time: tuvl deploy --prod --check-dns[/dim]"]
    console.print(Panel("\n".join(lines), title="[green]tuvl deploy[/green]", border_style="green"))


def _print_password(email: str, password: str) -> None:
    console.print(
        Panel(
            f"Administrator for the new app: [bold]{escape(email)}[/bold]\n"
            f"Password: [bold]{password}[/bold]\n"
            "[yellow]Save the password now. It is shown only here, once; the cloud keeps no copy.[/yellow]\n"
            "It works once the deployment has finished and made the administrator.",
            border_style="yellow",
        )
    )


def _chosen_region(flag: str | None, project_dir: Path) -> str:
    """The region to ask for: ``--region``, else ``spec.deploy.region`` of ``config.yaml``, else ``""`` (send none)."""
    try:
        return cloud.check_region(flag) if flag is not None else cloud.project_region(project_dir)
    except cloud.CloudError as exc:
        raise _fail(str(exc), 2) from None


def _refusal_text(exc: cloud.CloudError, text: str) -> str:
    """The platform's reason, and the regions it offers when its answer lists them (printed escaped)."""
    offered = exc.body.get("regions")
    names = (
        [deploy_pack.show(r, 40) for r in offered if isinstance(r, str)]
        if isinstance(offered, list)
        else []
    )
    return text + (f" Regions on offer: {', '.join(names[:50])}." if names else "")


def _refuse_production_options(given: dict[str, Any]) -> None:
    """A development deploy has no use for what only a production deploy reads: say so instead of ignoring it."""
    named = [flag for flag, value in given.items() if value not in (None, False, "")]
    if named:
        raise _fail(
            f"{', '.join(named)} belong{'s' if len(named) == 1 else ''} to a production deploy and would do nothing "
            "in a development deploy. Add --prod to deploy to production, or leave "
            f"{'it' if len(named) == 1 else 'them'} out.",
            2,
        )


def _no_development() -> typer.Exit:
    err.print(f"[red]{escape(NO_DEVELOPMENT)}[/red]", soft_wrap=True)
    return typer.Exit(2)


def _engine_of(project_dir: Path) -> str:
    """The tuvl version the folder's project is locked to, else the version of this tool."""
    from importlib.metadata import version

    import yaml

    from tuvl_insight import lock

    try:
        pinned = (lock.read(project_dir.resolve()) or {}).get("tuvl")
    except (OSError, ValueError, yaml.YAMLError):
        pinned = None
    found = str(pinned).strip() if isinstance(pinned, str | int | float) else ""
    return found if found and len(found) <= 64 and found.isprintable() else version("tuvl")


def _development_digest(
    packed: deploy_pack.Packed, *, slug: str, engine: str, plan: str, region: str
) -> str:
    """What a person approves for a development deploy. The ``kind`` keeps it apart from every production digest."""
    return approvals.digest_bytes(
        json.dumps(
            {
                "kind": "development",
                "archive": packed.sha256,
                "project": slug,
                "engine": engine,
                "plan": plan,
                "region": region,
            },
            sort_keys=True,
        ).encode()
    )


def _deploy_development(
    project_dir: Path,
    *,
    base: str,
    token: str,
    source: str,
    plan: str,
    region: str,
    no_follow: bool,
) -> None:
    """Send the working folder to the project's development sandbox. The platform is asked what it accepts first; a
    platform without development sandboxes ends this before anything is packed or sent."""
    try:
        api = cloud.Cloud(base, token)
        me = api.me()
        console.print(
            f"Deploying to [bold]{escape(base)}[/bold] as [bold]{escape(deploy_pack.show(me.get('label', '')))}[/bold] for {escape(deploy_pack.show(me.get('customer', '')))} (token from {source})."
        )
        accepts = me.get("accepts")
        if not isinstance(accepts, list) or "development" not in accepts:
            raise _no_development()
        offered = me.get("development")
        limits = deploy_pack.Limits.from_platform(offered)
        if limits is None:
            raise _fail(
                "The platform did not state the size limits of a development sandbox, so nothing was packed or sent. "
                "Nothing was deployed.",
                2,
            )
        regions = offered.get("regions") if isinstance(offered, dict) else None
        if region and isinstance(regions, list) and region not in regions:
            listed = ", ".join(deploy_pack.show(r) for r in regions if isinstance(r, str))
            raise _fail(
                f"This platform has no development sandboxes in region {deploy_pack.show(region)} (it has: {listed or 'none'}). "
                "Nothing was deployed.",
                2,
            )
        slug = _project_slug(project_dir)
        engine = _engine_of(project_dir)
        console.print(
            f"[bold]Packing[/bold] the working folder {escape(str(project_dir.resolve()))}..."
        )
        try:
            packed = deploy_pack.pack(project_dir, limits)
        except deploy_pack.PackError as exc:
            raise _fail(str(exc), 2) from None
        except OSError as exc:
            raise _fail(
                f"The folder could not be read ({exc.strerror or 'an error'}). Nothing was deployed."
            ) from None
        console.print(
            f"{packed.files:,} files, {packed.unpacked_bytes / 1024:,.0f} KB unpacked, {len(packed.data) / 1024:,.0f} KB packed; "
            "files that git ignores, caches, environment files and key files are left out."
        )
        if packed.links:
            shown = ", ".join(deploy_pack.show(n) for n in packed.links[: deploy_pack.LIST_LIMIT])
            more = len(packed.links) - deploy_pack.LIST_LIMIT
            console.print(
                f"[yellow]Symbolic links are never sent; skipped: {escape(shown)}"
                + (f" and {more} more" if more > 0 else "")
                + "[/yellow]"
            )
        _gate(
            project_dir,
            action=ACTION_DEVELOPMENT,
            digest=_development_digest(packed, slug=slug, engine=engine, plan=plan, region=region),
            target=base,
            what=(
                f"the working folder of {slug} as a development sandbox\n"
                f"{packed.files} files, plan {plan}, engine {engine}, region {region or 'the default'}"
            ),
            kind="development",
        )
        console.print(
            f"Uploading [bold]{len(packed.data) / 1024:,.0f} KB[/bold] to the development sandbox of {escape(slug)}..."
        )
        started = api.start_development(
            slug,
            packed.data,
            engine=engine,
            files=packed.files,
            unpacked_bytes=packed.unpacked_bytes,
            sha256=packed.sha256,
            plan=plan,
            region=region,
        )
        job_id = started.get("id")
        if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
            raise _fail("The platform's answer was not what a deployment returns.")
        console.print(f"Deployment [bold]{escape(job_id[:8])}[/bold] started.")
        if no_follow:
            console.print("Follow it with the platform's tools; it keeps going there.")
            return
        job = api.follow(
            job_id,
            lambda name, detail: console.print(
                f"  [cyan]{escape(deploy_pack.show(name))}[/cyan]"
                + (f"  {escape(deploy_pack.show(detail))}" if detail else "")
            ),
        )
    except cloud.CloudError as exc:
        raise _fail(_refusal_text(exc, deploy_pack.show(str(exc), 600))) from None
    if job.get("state") != "succeeded":
        raise _fail(
            f"The development deploy failed: {deploy_pack.show(job.get('message') or 'no reason was given', 600)}"
        )
    _print_development(job.get("result"), packed)


def _print_development(result: Any, packed: deploy_pack.Packed) -> None:
    """The end of a development deploy. Every value in *result* comes from the platform and is printed escaped."""
    sandbox = result.get("development") if isinstance(result, dict) else None
    sandbox = sandbox if isinstance(sandbox, dict) else {}

    def text(key: str) -> str:
        value = sandbox.get(key)
        return escape(deploy_pack.show(value)) if isinstance(value, str) else ""

    kept = sandbox.get("kept")
    names = [k for k in kept if isinstance(k, str)] if isinstance(kept, list) else []
    lines = [
        "[green bold]Sent to the development sandbox.[/green bold]  "
        + f"[bold]{text('url')}[/bold]",
        f"State: {text('state') or 'unknown'}",
    ]
    if names:
        lines.append(
            f"[yellow]{len(names)} file{'s' if len(names) != 1 else ''} changed in the sandbox since the last upload "
            "and were kept aside (in kept/) before the new files replaced them:[/yellow]"
        )
        lines += [f"  {escape(deploy_pack.show(n))}" for n in names[:200]]
        if len(names) > 200:
            lines.append(f"  and {len(names) - 200} more")
    lines += [
        "",
        "The address opens only through a link from the platform's administrator or the team's tool.",
        "Only the packages that the engine image has are available in the sandbox.",
    ]
    console.print(Panel("\n".join(lines), title="[green]tuvl deploy[/green]", border_style="green"))


def _deploy_ui(
    api: cloud.Cloud,
    slug: str,
    pack: tuple[bytes, int, list[str], Path] | None,
    *,
    no_follow: bool = False,
) -> dict | None:
    """Upload the packaged web UI of a running project and follow it. ``None`` when only started (--no-follow)."""
    if not pack:
        raise _fail("there is no web UI to deploy.", 2)
    blob, count, skipped, folder = pack
    left = f"; left out: {', '.join(skipped)}" if skipped else ""
    console.print(
        f"Uploading the web UI from [bold]{escape(str(folder))}[/bold] ({count} files, {len(blob) / 1024:,.0f} KB{escape(left)})..."
    )
    started = api.start_ui(slug, blob)
    console.print(
        f"Web UI deployment [bold]{started['id'][:8]}[/bold] for project [bold]{escape(started.get('project', ''))}[/bold] started."
    )
    if no_follow:
        console.print("Follow it with the cloud's console; it keeps going on the cloud.")
        return None
    return _finish(_follow(api, started), what="web UI deployment")


def _ui_lines(result: dict) -> list[str]:
    return [
        f"[green bold]Web UI deployed.[/green bold]  [bold]{escape(result.get('url', ''))}[/bold]",
        f"Project {escape(result.get('project', ''))}   Backend (API): [bold]{escape(result.get('api_url', ''))}[/bold]",
        f"{result.get('files', 0)} files, release {escape(result.get('key', ''))}",
    ]


def _follow(api: cloud.Cloud, started: dict) -> dict:
    try:
        return api.follow(
            started["id"],
            lambda name, detail: console.print(
                f"  [cyan]{name}[/cyan]" + (f"  {escape(detail)}" if detail else "")
            ),
        )
    except cloud.CloudError as exc:
        raise _fail(str(exc)) from None


def _finish(job: dict, *, what: str) -> dict:
    """The result of a job that succeeded, or exit 1 with its reason. A rename ends here with its own panel."""
    if job.get("state") != "succeeded":
        raise _fail(f"The {what} failed: {job.get('message') or 'no reason was given'}")
    result: dict[str, Any] = job.get("result", {})
    if what == "rename":
        console.print(
            Panel(
                f"[green bold]Renamed.[/green bold]  [bold]{escape(result.get('url') or result.get('hostname', ''))}[/bold]\nProject {escape(result.get('project', ''))} is now served as {escape(result.get('hostname', ''))}. "
                "The old name no longer works.\n\n[dim]Check the name: tuvl deploy --prod --check-dns[/dim]",
                title="[green]tuvl deploy[/green]",
                border_style="green",
            )
        )
        raise typer.Exit(0)
    return result


def _project_slug(project_dir: Path) -> str:
    """The project's name as `tuvl ship` would read it from pyproject.toml."""
    from tuvl_insight.cli.commands.ship import _project_meta

    return _project_meta(project_dir)[0]


def _print_check(report: dict) -> bool:
    """Say whether the name is usable and whether it points at the cloud. True when the name is available (or already this project's)."""
    avail, dns = report.get("availability", {}), report.get("dns")
    status = avail.get("status", "")
    usable = status in ("available", "yours")
    mark = "[green]✓[/green]" if usable else "[red]✗[/red]"
    console.print(
        f"{mark} [bold]{escape(report.get('hostname', ''))}[/bold]: {escape(avail.get('message', status))}"
    )
    if dns:
        tone = {"ok": "green", "missing": "yellow", "wrong": "yellow", "no-address": "yellow"}.get(
            dns.get("status", ""), "yellow"
        )
        console.print(
            f"  DNS: [{tone}]{escape(dns.get('status', ''))}[/{tone}]  {escape(dns.get('message', ''))}"
        )
    elif usable:
        console.print("  DNS: not checked")
    return usable


def deploy_digest(
    archive: bytes,
    ui: bytes | None,
    *,
    plan: str,
    hostname: str,
    admin_email: str,
    kind: str = "archive",
    region: str = "",
) -> str:
    """What a person approves: the archive or bundle (*kind*), the web UI, and the plan, host name, administrator and
    region (only when one is named, so a deploy without one keeps its digest) it goes with."""
    return approvals.digest_bytes(
        json.dumps(
            {
                kind: approvals.digest_bytes(archive),
                "ui": approvals.digest_bytes(ui) if ui is not None else "",
                "plan": plan,
                "hostname": hostname,
                "admin_email": admin_email,
                **({"region": region} if region else {}),
            },
            sort_keys=True,
        ).encode()
    )


def _slug_of(archive: Path | bytes) -> str:
    """The project name inside an archive (BUILD-INFO.json), or "" when it cannot be read; used only to decide whether to ask for an administrator."""
    import io
    import tarfile

    try:
        with (
            tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz")
            if isinstance(archive, bytes)
            else tarfile.open(archive, "r:gz")
        ) as tar:
            for member in tar.getmembers():
                if (
                    member.isfile()
                    and member.name.rsplit("/", 1)[-1] == "BUILD-INFO.json"
                    and member.name.count("/") <= 1
                ):
                    handle = tar.extractfile(member)
                    return (
                        str(json.loads(handle.read(65536)).get("project") or "") if handle else ""
                    )
    except (OSError, tarfile.TarError, ValueError):
        return ""
    return ""


def _login_or_logout(base: str, *, login: bool, token_stdin: bool) -> typer.Exit:
    if not login:
        console.print(
            f"Forgot the saved token for {escape(base)}."
            if cloud.forget_token(base)
            else f"There was no saved token for {escape(base)}."
        )
        return typer.Exit(0)
    raw = sys.stdin.read() if token_stdin else typer.prompt("Client token", hide_input=True)
    try:
        token = cloud.check_token(raw)
        me = cloud.Cloud(base, token).me()  # prove it works before saving it
        cloud.store_token(base, token, label=me.get("label", ""))
    except cloud.CloudError as exc:
        return _fail(str(exc))
    console.print(
        f"Saved. [bold]{escape(me.get('label', ''))}[/bold] for {escape(me.get('customer', ''))} on {escape(base)}."
    )
    return typer.Exit(0)


def approve_cmd(
    code: str = typer.Argument(..., help="The digest `tuvl deploy` printed while it waited."),
    project_dir: Path = typer.Option(
        Path("."), "--project-dir", "-d", help="Path to the tuvl project."
    ),
) -> None:
    """Approve one waiting deploy: exactly what it will send, to that cloud, once, within 30 minutes."""
    project = project_dir.resolve()
    retry = _approve_line(code, project)
    delegation = delegated_by(project, "deploy")
    try:
        presence.require_person("Approving a deploy", retry, delegated_by=delegation)
    except presence.PersonRequiredError as exc:
        raise _fail(str(exc)) from None
    acting = presence.acting_agent() if delegation else None
    record = project / KEEP_DIR / f"{code}.json"
    if len(code) != approvals.SHORT or not record.is_file():
        raise _fail(f"No waiting deploy with digest {code} in {project / KEEP_DIR}.")
    waiting = json.loads(record.read_text())
    if not str(waiting.get("digest", "")).startswith(code):
        raise _fail(f"The record for {code} does not match its digest; run the deploy again.")
    checked = audit.verify(project)
    if not checked.ok:
        raise _fail(
            f"The audit ledger does not verify ({checked.problem}, at {checked.where}), so no approval "
            "in it would count. Run `tuvl audit verify` and look at what changed."
        )
    console.print(
        Panel(
            f"{escape(waiting.get('what', ''))}\nto [bold]{escape(waiting.get('target', ''))}[/bold]\ndigest {code}",
            title="Deploy waiting for approval",
        )
    )
    if not acting and not typer.confirm("Approve this deploy?", default=False):
        raise _fail("Not approved.")
    from tuvl_insight.cli.commands.spec import _who

    action = waiting.get("action", ACTION_PRODUCTION)
    if action not in (ACTION_PRODUCTION, ACTION_DEVELOPMENT):
        raise _fail(
            f"The record for {code} names an action this tool does not know; run the deploy again."
        )
    approvals.record(
        project,
        action,
        waiting["digest"],
        waiting["target"],
        by=_attributed(project, acting) if acting else _who(project),
        extra={"agent": acting, "delegated_by": delegation} if acting else None,
    )
    record.unlink()
    console.print(
        f"[green]Approved.[/green] It can be deployed once, within {approvals.TTL_SECONDS // 60} minutes."
    )
