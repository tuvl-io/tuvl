"""``tuvl ship --format bundle``: a signed, optionally encrypted ``.tuvlpkg`` plugin bundle."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from rich.console import Console
from rich.markup import escape

from tuvl.bundle import BundleError

VERSION_RE = re.compile(r"[0-9][A-Za-z0-9.+_-]{0,39}")
PYPROJECT_VERSION = "the version in pyproject.toml"


@dataclass(frozen=True)
class Keys:
    sign: bytes
    encrypt_to: bytes | None
    recipient_key_id: str | None


def resolve_keys(
    *,
    sign_key: str | None,
    encrypt_to: str | None,
    recipient_key_id: str | None,
    no_encrypt: bool,
) -> Keys:
    """Fail closed: a signing key is required, and so is a recipient unless --no-encrypt."""
    from tuvl.bundle import crypto
    from tuvl.core import env as runtime_env

    # a project's .env must not choose who signs or who can decrypt
    runtime_env.drop_env_file_values("TUVL_BUNDLE_")
    sign_spec = sign_key or (
        "env:TUVL_BUNDLE_SIGN_KEY" if os.environ.get("TUVL_BUNDLE_SIGN_KEY") else None
    )
    if not sign_spec:
        raise BundleError(
            "sign_key_missing",
            "a bundle must be signed: pass --sign-key or set TUVL_BUNDLE_SIGN_KEY "
            "(`tuvl generate key --type bundle-sign --write`)",
        )
    encrypt_spec = encrypt_to or os.environ.get("TUVL_BUNDLE_ENCRYPT_TO") or None
    if encrypt_spec and no_encrypt:
        raise BundleError("encrypt_conflict", "--no-encrypt and --encrypt-to exclude each other")
    if not encrypt_spec and not no_encrypt:
        raise BundleError(
            "encrypt_to_missing",
            "pass --encrypt-to (or set TUVL_BUNDLE_ENCRYPT_TO) to encrypt the payload, or "
            "--no-encrypt to ship it unencrypted on purpose",
        )
    if recipient_key_id is not None and not recipient_key_id.strip():
        raise BundleError("bad_recipient_key_id", "--recipient-key-id must not be empty")
    return Keys(
        sign=crypto.resolve_key(sign_spec, what="--sign-key"),
        encrypt_to=crypto.resolve_key(encrypt_spec, what="--encrypt-to") if encrypt_spec else None,
        recipient_key_id=recipient_key_id,
    )


def resolve_ui(ui: Path | None, no_ui: bool) -> Path | Literal[False] | None:
    """The web UI to carry: a folder, ``False`` for none, or ``None`` for what config.yaml says."""
    if ui is not None and no_ui:
        raise BundleError("ui_conflict", "--ui and --no-ui exclude each other")
    return False if no_ui else ui


def default_tag(tag: str | None) -> str:
    """The release tag: the one given, else ``GITHUB_REF_NAME`` on a GitHub Actions tag build, else none."""
    if tag is not None:
        return tag
    env = os.environ
    return env.get("GITHUB_REF_NAME", "") if env.get("GITHUB_REF_TYPE") == "tag" else ""


def check_version(version: str, *, what: str) -> str:
    if not VERSION_RE.fullmatch(version):
        raise BundleError(
            "bad_version",
            f"{what} {version!r} is not a bundle version: it starts with a digit, then letters, "
            "digits and . + _ - only, at most 40 characters",
        )
    return version


def resolve_version(project_version: str | None, from_tag: bool, tag: str) -> str | None:
    """The version that replaces pyproject.toml's: ``--project-version``, the tag without its ``v``, or ``None``."""
    if project_version is not None and from_tag:
        raise BundleError(
            "version_conflict", "--project-version and --version-from-tag exclude each other"
        )
    if project_version is not None:
        return check_version(project_version, what="--project-version")
    if not from_tag:
        return None
    if not tag:
        raise BundleError(
            "no_tag",
            "--version-from-tag needs a tag: pass --tag, or run on a GitHub Actions tag build",
        )
    if not tag.startswith("v"):
        raise BundleError("bad_tag", f"--version-from-tag: the tag {tag!r} does not start with v")
    return check_version(tag[1:], what=f"--version-from-tag: the version of the tag {tag!r},")


def check_tag(tag: str, version: str, *, origin: str = PYPROJECT_VERSION) -> None:
    """A tag, when there is one, is ``v<version>`` and fits the manifest."""
    from tuvl.bundle.verifier import MAX_TAG_CHARS

    if len(tag) > MAX_TAG_CHARS or not tag.isprintable() or tag != tag.strip():
        raise BundleError(
            "bad_tag",
            f"the tag must be at most {MAX_TAG_CHARS} printable characters, no spaces around",
        )
    if tag and tag != f"v{version}":
        raise BundleError(
            "tag-not-version",
            f"The tag {tag} is not v{version}, {origin}: bump the version or tag v{version}.",
        )


def build(
    console: Console,
    project_dir: Path,
    *,
    keys: Keys,
    tuvl_version: str,
    extras: list[str],
    output: Path | None,
    allow_unlocked_deps: bool,
    ui_dir: Path | Literal[False] | None = None,
    version: str | None = None,
    source: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Collect, pack and write the bundle; returns the stable ``--json`` result.

    ``version`` replaces pyproject.toml's in the manifest, the envelope and the file name;
    ``source`` is what the manifest records of where the bundle came from.
    """
    from tuvl.bundle import collector, packer

    collection = collector.collect(
        project_dir, require_uv_lock=not allow_unlocked_deps, ui_dir=ui_dir
    )
    for rel in collection.skipped:
        if rel.endswith("/"):
            name = rel.rstrip("/").rsplit("/", 1)[-1]
            console.print(
                f"  [yellow]left out {escape(rel)}[/yellow] (a directory named {escape(name)}/ "
                "is never bundled; rename it if the bundle needs its files)"
            )
        else:
            console.print(f"  [dim]left out {escape(rel)} (development file)[/dim]")
    if collection.ui is not None:
        shown = collection.ui.source.relative_to(collection.root).as_posix()
        left = f"; left out {', '.join(collection.ui.skipped)}" if collection.ui.skipped else ""
        console.print(
            f"  web UI: {len(collection.ui.files)} files from {escape(shown)}/ under ui/"
            f"[dim]{escape(left)}[/dim]"
        )
    info = collector.project_info(project_dir)
    if version is not None:
        info["version"] = version
    packed = packer.pack(
        collection,
        project=info,
        tuvl_version=tuvl_version,
        extras=extras,
        sign_key=keys.sign,
        encrypt_to=keys.encrypt_to,
        recipient_key_id=keys.recipient_key_id,
        source=source,
    )
    target = output or Path("dist") / f"{info['name']}-{info['version']}.tuvlpkg"
    target = target if target.is_absolute() else project_dir / target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    partial.write_bytes(packed.data)
    partial.replace(target)

    env = packed.envelope
    summary = packed.manifest["runtime_summary"]
    console.print(
        f"[green]✓ bundle[/green] {escape(str(target))} — {packed.file_count} files, "
        f"{'encrypted' if env['encrypted'] else '[yellow]not encrypted[/yellow]'}, "
        f"signer {env['signer']['key_id']}"
    )
    console.print(
        f"    [dim]code agents: {len(summary['code_agents'])} · workflows: "
        f"{len(summary['workflows'])} · env vars: {len(summary['declared_env_vars'])} · "
        f"egress hosts: {', '.join(summary['declared_egress_hosts']) or 'none'}[/dim]"
    )
    recorded = packed.manifest.get("source")
    if recorded:
        console.print(
            "    [dim]source: "
            + " · ".join(f"{k} {escape(v)}" for k, v in recorded.items())
            + "[/dim]"
        )
    return {
        "output_path": str(target),
        "format": env["format"],
        "encrypted": env["encrypted"],
        "payload_sha256": env["payload_sha256"],
        "content_sha256": packed.content_sha256,
        "signer_key_id": env["signer"]["key_id"],
        "recipient_key_id": (env["encryption"] or {}).get("recipient_key_id"),
        "tuvl_version": env["tuvl_version"],
        "extras": env["extras"],
        "has_code_agents": summary["has_code_agents"],
        "file_count": packed.file_count,
        **({"source": recorded} if recorded else {}),
    }
