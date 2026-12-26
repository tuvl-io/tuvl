"""``tuvl publish``: send a signed bundle to a host's version store, from CI, without deploying it.

It builds the bundle as ``tuvl ship --format bundle`` does (or takes one you made), and sends it with a *publish key* of the project
(``tvp_<key id>_<secret>``), which the host's console makes. A publish key can only add versions: it cannot deploy, roll back or read
anything, so this needs no approval and runs in CI. The key comes from ``TUVL_PUBLISH_TOKEN`` or standard input, never from an argument.

A publish key cannot read the host's bundle key, so the bundle is encrypted to the key given with ``--encrypt-to`` and
``--recipient-key-id``, as the host's console shows them. On a tag build the tag must be ``v<version>``, the version of
pyproject.toml unless ``--project-version`` or ``--version-from-tag`` sets it.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx
import typer
from rich.console import Console
from rich.markup import escape

from tuvl.bundle import BundleError
from tuvl_insight.cli import cloud
from tuvl_insight.cli.commands import ship_bundle

out = Console(soft_wrap=True)
err = Console(stderr=True, soft_wrap=True)

TOKEN_ENV = "TUVL_PUBLISH_TOKEN"
TOKEN_RE = re.compile(r"^tvp_[0-9a-f]{16}_[A-Za-z0-9_-]{43}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")

_STATUS_TEXT = {
    401: "The host did not accept the publish key: it is unknown, wrong or revoked. Make a new one in the host's console.",
    403: "This publish key belongs to another project.",
    404: "The host does not know this project, or has no version store.",
    413: "The bundle is larger than the host takes.",
    429: "Too many failed attempts from this address. Wait a few minutes and try again.",
}


class PublishError(RuntimeError):
    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def check_token(token: str) -> str:
    token = (token or "").strip()
    if not TOKEN_RE.match(token):
        raise PublishError(
            "that is not a publish key: it looks like tvp_0123456789abcdef_ followed by 43 characters. "
            "Make one in the host's console, for this project.",
            code="bad-token",
        )
    return token


def host_url(explicit: str | None) -> str:
    """No default: only a host that keeps versions takes them, so the address is always said."""
    url = explicit or os.environ.get(cloud.URL_ENV)
    if not url:
        raise PublishError(
            f"Say where to send it: --url https://host or {cloud.URL_ENV}.", code="no-url"
        )
    try:
        return cloud.cloud_url(url)
    except cloud.CloudError as exc:
        raise PublishError(str(exc), code="bad-url") from None


def source_of(
    tag: str | None, commit: str | None, repository: str | None, ci_run: str | None
) -> dict[str, str]:
    """Where the version comes from, as the host shows it; on GitHub Actions read from the run when not given."""
    env = os.environ
    server, repo, run = (
        env.get("GITHUB_SERVER_URL", ""),
        env.get("GITHUB_REPOSITORY", ""),
        env.get("GITHUB_RUN_ID", ""),
    )
    return {
        "tag": ship_bundle.default_tag(tag),
        "commit": commit if commit is not None else env.get("GITHUB_SHA", ""),
        "repository": repository
        if repository is not None
        else (
            f"{server.removeprefix('https://').removeprefix('http://')}/{repo}"
            if server and repo
            else ""
        ),
        "ci_run": ci_run
        if ci_run is not None
        else (f"{server}/{repo}/actions/runs/{run}" if server and repo and run else ""),
    }


def check_tag(tag: str, version: str, *, origin: str = ship_bundle.PYPROJECT_VERSION) -> None:
    try:
        ship_bundle.check_tag(tag, version, origin=origin)
    except BundleError as exc:
        raise PublishError(exc.message, code=exc.code) from None


def resolve_version(project_version: str | None, from_tag: bool, tag: str) -> str | None:
    try:
        return ship_bundle.resolve_version(project_version, from_tag, tag)
    except BundleError as exc:
        raise PublishError(exc.message, code=exc.code) from None


def envelope(blob: bytes) -> dict[str, Any]:
    """The bundle's envelope, read without checking the signature (the host checks it)."""
    from tuvl.bundle import ENVELOPE_NAME, FORMAT, verifier

    try:
        entries = verifier.read_ustar(blob, max_entries=3)
    except BundleError as exc:
        raise PublishError(f"it is not a tuvl bundle: {exc.message}", code="bad-bundle") from None
    if not entries or entries[0][0] != ENVELOPE_NAME:
        raise PublishError(
            f"it is not a tuvl bundle: it does not start with {ENVELOPE_NAME}", code="bad-bundle"
        )
    try:
        meta = json.loads(entries[0][1])
    except ValueError:
        meta = None
    if not isinstance(meta, dict) or meta.get("format") != FORMAT:
        raise PublishError(
            f"it is not a tuvl bundle: its envelope is not {FORMAT}", code="bad-bundle"
        )
    if not (meta.get("encryption") or {}).get("recipient_key_id"):
        raise PublishError(
            "the bundle is not encrypted to a host key: build it with --encrypt-to and --recipient-key-id.",
            code="not-encrypted",
        )
    return meta


def send(
    url: str,
    token: str,
    slug: str,
    blob: bytes,
    *,
    filename: str,
    source: dict[str, str],
    http: httpx.Client | None = None,
) -> dict[str, Any]:
    """POST the bundle to ``/client/v1/projects/<slug>/versions``; the host's answer, or ``PublishError`` with its code and reason."""
    if not SLUG_RE.match(slug):
        raise PublishError(f"{slug!r} is not a project name the host takes", code="bad-project")
    client = http or httpx.Client(timeout=600.0, follow_redirects=False)
    try:
        r = client.post(
            f"{url}/client/v1/projects/{slug}/versions",
            headers={"Authorization": f"Bearer {token}"},
            data={k: v for k, v in source.items() if v},
            files={"bundle": (filename, blob, "application/octet-stream")},
        )
    except httpx.HTTPError:
        raise PublishError(
            f"could not reach {url}; check the address and your network", code="unreachable"
        ) from None
    if r.status_code in (200, 201):
        try:
            body: dict[str, Any] = r.json()
        except ValueError:
            raise PublishError(
                "the host answered with something that is not a version", code="bad-answer"
            ) from None
        body["already"] = r.status_code == 200
        return body
    try:
        refusal = r.json()
    except ValueError:
        refusal = {}
    detail = refusal.get("detail") if isinstance(refusal, dict) else None
    code = refusal.get("code") if isinstance(refusal, dict) else None
    if isinstance(detail, str) and isinstance(code, str) and code and r.status_code < 500:
        raise PublishError(detail, code=code)
    if r.status_code in _STATUS_TEXT:
        raise PublishError(_STATUS_TEXT[r.status_code], code=f"http-{r.status_code}")
    if isinstance(detail, str) and r.status_code < 500:
        raise PublishError(detail, code=f"http-{r.status_code}")
    raise PublishError(
        f"the host had a problem (HTTP {r.status_code}); try again in a moment",
        code=f"http-{r.status_code}",
    )


def _build(
    project_dir: Path,
    target: Path,
    *,
    sign_key: str | None,
    encrypt_to: str | None,
    recipient_key_id: str | None,
    ui: Path | None,
    no_ui: bool,
    allow_dirty: bool,
    allow_incomplete: bool,
    strict: bool,
    version: str | None,
    tag: str,
) -> dict[str, Any]:
    """``tuvl ship --format bundle``, with its log on stderr so stdout carries only the result; its result."""
    from tuvl_insight.cli.commands import ship, ship_bundle
    from tuvl_insight.cli.commands import validate as validate_cmd

    if not (encrypt_to or os.environ.get("TUVL_BUNDLE_ENCRYPT_TO")) or not recipient_key_id:
        raise PublishError(
            "Encrypt the bundle to the host: pass --encrypt-to (or TUVL_BUNDLE_ENCRYPT_TO) and --recipient-key-id, "
            "the bundle key and key id the host's console shows.",
            code="encrypt-to-missing",
        )
    previous, previous_validate = ship.console, validate_cmd.console
    ship.console = validate_cmd.console = err
    try:
        keys = ship_bundle.resolve_keys(
            sign_key=sign_key,
            encrypt_to=encrypt_to,
            recipient_key_id=recipient_key_id,
            no_encrypt=False,
        )
        return ship._bundle_steps(
            project_dir,
            strict=strict,
            extra=(),
            allow_incomplete=allow_incomplete,
            allow_dirty=allow_dirty,
            output=target,
            keys=keys,
            allow_unlocked_deps=False,
            ui_dir=ship_bundle.resolve_ui(ui.absolute() if ui else None, no_ui),
            version=version,
            tag=tag,
        )
    except BundleError as exc:
        raise PublishError(
            f"`tuvl ship --format bundle` stopped: {exc.message}", code=exc.code
        ) from None
    except typer.Exit as exc:
        if exc.exit_code:
            raise PublishError(
                "`tuvl ship --format bundle` did not succeed; what it reports is above.",
                code="ship-failed",
            ) from None
        raise
    finally:
        ship.console, validate_cmd.console = previous, previous_validate


def publish_cmd(
    project_dir: Path = typer.Option(
        Path("."), "--project-dir", "-d", help="The tuvl project to publish.", file_okay=False
    ),
    bundle: Path | None = typer.Option(
        None,
        "--bundle",
        help="Send this bundle (.tuvlpkg, signed and encrypted to the host's key) as it is, instead of building one.",
        exists=True,
        dir_okay=False,
    ),
    url: str | None = typer.Option(
        None, "--url", help=f"The host (https://host). Default: {cloud.URL_ENV}. Required."
    ),
    token_stdin: bool = typer.Option(
        False,
        "--token-stdin",
        help=f"Read the publish key from standard input. Default: {TOKEN_ENV}. It is never taken from an argument.",
    ),
    sign_key: str | None = typer.Option(
        None,
        "--sign-key",
        help="Sign with this Ed25519 private key (a file holding base64, or env:NAME). Default: TUVL_BUNDLE_SIGN_KEY.",
    ),
    encrypt_to: str | None = typer.Option(
        None,
        "--encrypt-to",
        help="The host's bundle key (X25519, a file holding base64, or base64). Default: TUVL_BUNDLE_ENCRYPT_TO.",
    ),
    recipient_key_id: str | None = typer.Option(
        None, "--recipient-key-id", help="The host's bundle key id, as its console shows it."
    ),
    tag: str | None = typer.Option(
        None,
        "--tag",
        help="The release tag; refused unless it is v<version>. Default: GITHUB_REF_NAME on a tag build, else none.",
    ),
    project_version: str | None = typer.Option(
        None,
        "--project-version",
        help="The version the bundle carries, in place of the one in pyproject.toml "
        "(a digit first, then letters, digits and . + _ -, at most 40 characters). Not with --bundle.",
    ),
    version_from_tag: bool = typer.Option(
        False,
        "--version-from-tag",
        help="The version the bundle carries is the tag without its leading v. With --bundle: only checks that "
        "the tag is v<the bundle's version>.",
    ),
    commit: str | None = typer.Option(
        None, "--commit", help="The commit, for the host to show. Default: GITHUB_SHA."
    ),
    repository: str | None = typer.Option(
        None,
        "--repository",
        help="The repository, for the host to show. Default: from GitHub Actions.",
    ),
    ci_run: str | None = typer.Option(
        None, "--ci-run", help="A link to the CI run. Default: from GitHub Actions."
    ),
    ui: Path | None = typer.Option(
        None, "--ui", help="Carry this web UI folder. Default: spec.ui.dir in config.yaml."
    ),
    no_ui: bool = typer.Option(False, "--no-ui", help="Leave the web UI out."),
    allow_dirty: bool = typer.Option(
        False, "--allow-dirty", help="Build although the working tree has uncommitted changes."
    ),
    allow_incomplete: bool = typer.Option(
        False, "--allow-incomplete", help="Build although some spec tasks are not done."
    ),
    strict: bool = typer.Option(False, "--strict", help="Treat validation warnings as errors."),
    as_json: bool = typer.Option(
        False, "--json", help="Print the host's answer as JSON on stdout."
    ),
) -> None:
    """Send a signed bundle to a host's version store with a publish key, without deploying it (for CI)."""
    try:
        _publish(
            project_dir,
            bundle=bundle,
            url=url,
            token_stdin=token_stdin,
            sign_key=sign_key,
            encrypt_to=encrypt_to,
            recipient_key_id=recipient_key_id,
            source=source_of(tag, commit, repository, ci_run),
            project_version=project_version,
            version_from_tag=version_from_tag,
            ui=ui,
            no_ui=no_ui,
            allow_dirty=allow_dirty,
            allow_incomplete=allow_incomplete,
            strict=strict,
            as_json=as_json,
        )
    except PublishError as exc:
        if as_json:
            print(json.dumps({"ok": False, "code": exc.code, "detail": str(exc)}))
        err.print(f"[red]Not published ({escape(exc.code)}): {escape(str(exc))}[/red]")
        raise typer.Exit(1) from None


def _publish(
    project_dir: Path,
    *,
    bundle: Path | None,
    url: str | None,
    token_stdin: bool,
    sign_key: str | None,
    encrypt_to: str | None,
    recipient_key_id: str | None,
    source: dict[str, str],
    project_version: str | None,
    version_from_tag: bool,
    ui: Path | None,
    no_ui: bool,
    allow_dirty: bool,
    allow_incomplete: bool,
    strict: bool,
    as_json: bool,
) -> None:
    if bundle and (
        sign_key or encrypt_to or recipient_key_id or ui or no_ui or project_version is not None
    ):
        raise PublishError(
            "--bundle sends that file as it is; --sign-key, --encrypt-to, --recipient-key-id, --project-version, --ui and --no-ui build one.",
            code="usage",
        )
    if project_version is not None and version_from_tag:
        raise PublishError(
            "--project-version and --version-from-tag exclude each other", code="version_conflict"
        )
    base = host_url(url)
    piped = sys.stdin.read().strip() if token_stdin else ""
    if not piped and not os.environ.get(TOKEN_ENV):
        raise PublishError(
            f"No publish key: set {TOKEN_ENV} or pipe it to --token-stdin.", code="no-token"
        )
    token = check_token(piped or os.environ[TOKEN_ENV])

    origin = ship_bundle.PYPROJECT_VERSION
    with tempfile.TemporaryDirectory(prefix="tuvl-publish-") as tmp:
        if bundle:
            path = bundle
            origin = "the version of the bundle"
            if version_from_tag and not source["tag"]:
                resolve_version(None, True, "")
        else:
            from tuvl_insight.cli.commands.ship import _project_meta

            project = project_dir.resolve()
            if not (project / "pyproject.toml").is_file():
                raise PublishError(
                    f"{project} has no pyproject.toml: is it a tuvl project?", code="not-a-project"
                )
            slug, version = _project_meta(project)
            override = resolve_version(project_version, version_from_tag, source["tag"])
            version = override or version
            if project_version is not None:
                origin = "the version given with --project-version"
            check_tag(source["tag"], version, origin=origin)
            path = Path(tmp) / f"{slug}-{version}.tuvlpkg"
            built = _build(
                project,
                path,
                sign_key=sign_key,
                encrypt_to=encrypt_to,
                recipient_key_id=recipient_key_id,
                ui=ui,
                no_ui=no_ui,
                allow_dirty=allow_dirty,
                allow_incomplete=allow_incomplete,
                strict=strict,
                version=override,
                tag=source["tag"],
            )
            # the host shows the commit the bundle was built from when nothing else says
            if not source["commit"]:
                source = {**source, "commit": (built.get("source") or {}).get("commit", "")}
        blob = path.read_bytes()
        meta = envelope(blob)
        name, version = str(meta.get("project_name") or ""), str(meta.get("project_version") or "")
        check_tag(source["tag"], version, origin=origin)
        err.print(f"[bold]Sending[/bold] {escape(name)} {escape(version)} to {escape(base)}...")
        answer = send(base, token, name, blob, filename=path.name, source=source)

    if as_json:
        print(json.dumps({"ok": True, **answer}))
        return
    migrations = answer.get("migrations") or []
    what = f"{escape(str(answer.get('project') or name))} {escape(str(answer.get('version') or version))}"
    out.print(
        f"[green]{what} was stored on {escape(base)} already[/green] (the same content). Nothing was deployed."
        if answer.get("already")
        else f"[green]Published {what}[/green] to {escape(base)}. Nothing was deployed."
    )
    out.print(f"  digest      sha256:{escape(str(answer.get('content_sha256') or ''))}")
    out.print(f"  migrations  {escape(', '.join(map(str, migrations))) if migrations else 'none'}")
