"""``tuvl verify bundle`` and ``tuvl reseal bundle``: check a ``.tuvlpkg``, or sign it again."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NoReturn

import typer
from rich.console import Console
from rich.markup import escape

from tuvl.bundle import BundleError

if TYPE_CHECKING:
    from tuvl.bundle.verifier import Verified

console = Console()


def _open(path: Path, verify_key: str, decrypt_key: str | None) -> Verified:
    from tuvl.bundle import crypto, verifier

    trusted = crypto.resolve_key(verify_key, what="--verify-key")
    spec = decrypt_key or (
        "env:TUVL_BUNDLE_DECRYPT_KEY" if os.environ.get("TUVL_BUNDLE_DECRYPT_KEY") else None
    )
    private = crypto.resolve_key(spec, what="--decrypt-key") if spec else None
    return verifier.verify(verifier.read_bundle(path), verify_key=trusted, decrypt_key=private)


def verify_cmd(
    path: Annotated[Path, typer.Argument(help="The .tuvlpkg file.", dir_okay=False)],
    verify_key: Annotated[
        str,
        typer.Option(
            "--verify-key",
            help="Trusted Ed25519 public key: a file holding base64, a base64 literal, or env:NAME.",
        ),
    ],
    decrypt_key: Annotated[
        str | None,
        typer.Option(
            "--decrypt-key",
            help="X25519 private key (file or env:NAME) to decrypt and check the payload. "
            "Default: TUVL_BUNDLE_DECRYPT_KEY when set.",
        ),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable result")] = False,
) -> None:
    """Verify a bundle: signature and payload hash first, then (with a key) decrypt and check every file."""
    from tuvl.core import env as runtime_env

    runtime_env.drop_env_file_values()
    try:
        result = _open(path, verify_key, decrypt_key)
    except OSError as exc:
        _fail(as_json, BundleError("unreadable", f"{path}: {exc.strerror or exc}"))
    except BundleError as exc:
        _fail(as_json, exc)

    payload_checked = result.manifest is not None
    out: dict[str, Any] = {"ok": True, "path": str(path), **result.summary()}
    if as_json:
        print(json.dumps(out, sort_keys=True))
        return
    console.print(
        f"[green]✓ signature[/green] signer {out['signer_key_id']} · "
        f"[green]✓ payload sha256[/green] {out['payload_sha256'][:16]}…"
    )
    if payload_checked:
        console.print(
            f"[green]✓ payload[/green] {out['file_count']} files, every file hash matches "
            f"(content sha256 {str(out['content_sha256'])[:16]}…)"
        )
    else:
        console.print(
            "[yellow]![/yellow] payload is encrypted and not checked: pass --decrypt-key to "
            "decrypt it and check every file"
        )
    console.print(
        f"[bold]{escape(str(out['project_name']))}[/bold] {escape(str(out['project_version']))} "
        f"(tuvl {escape(str(out['tuvl_version']))})"
    )
    if out.get("source"):
        console.print(
            "source: " + " · ".join(f"{k} {escape(str(v))}" for k, v in out["source"].items())
        )


def reseal_cmd(
    path: Annotated[Path, typer.Argument(help="The .tuvlpkg file.", dir_okay=False)],
    output: Annotated[
        Path,
        typer.Option(
            "--output", "-o", help="Where the re-sealed .tuvlpkg is written.", dir_okay=False
        ),
    ],
    verify_key: Annotated[
        str,
        typer.Option(
            "--verify-key",
            help="The original signer's trusted Ed25519 public key: a file holding base64, "
            "a base64 literal, or env:NAME.",
        ),
    ],
    decrypt_key: Annotated[
        str | None,
        typer.Option(
            "--decrypt-key",
            help="X25519 private key (file or env:NAME) that opens an encrypted bundle. "
            "Default: TUVL_BUNDLE_DECRYPT_KEY when set.",
        ),
    ] = None,
    sign_key: Annotated[
        str | None,
        typer.Option(
            "--sign-key",
            help="The new signer's Ed25519 private key (a file holding base64, or env:NAME). "
            "Default: TUVL_BUNDLE_SIGN_KEY. Required.",
        ),
    ] = None,
    encrypt_to: Annotated[
        str | None,
        typer.Option(
            "--encrypt-to",
            help="The new recipient's X25519 public key (a file holding base64, or base64). "
            "Default: TUVL_BUNDLE_ENCRYPT_TO.",
        ),
    ] = None,
    recipient_key_id: Annotated[
        str | None,
        typer.Option(
            "--recipient-key-id",
            help="The recipient key's name in the envelope (default: its fingerprint).",
        ),
    ] = None,
    no_encrypt: Annotated[
        bool, typer.Option("--no-encrypt", help="Write the payload unencrypted, on purpose.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable result")] = False,
) -> None:
    """Sign a verified bundle again for another host or recipient; the payload stays byte for byte."""
    from tuvl.bundle import crypto, packer
    from tuvl.core import env as runtime_env

    runtime_env.drop_env_file_values()
    try:
        sign_spec = sign_key or (
            "env:TUVL_BUNDLE_SIGN_KEY" if os.environ.get("TUVL_BUNDLE_SIGN_KEY") else None
        )
        if not sign_spec:
            raise BundleError("sign_key_missing", "pass --sign-key or set TUVL_BUNDLE_SIGN_KEY")
        encrypt_spec = encrypt_to or os.environ.get("TUVL_BUNDLE_ENCRYPT_TO") or None
        if encrypt_spec and no_encrypt:
            raise BundleError(
                "encrypt_conflict", "--no-encrypt and --encrypt-to exclude each other"
            )
        if not encrypt_spec and not no_encrypt:
            raise BundleError(
                "encrypt_to_missing",
                "pass --encrypt-to (or set TUVL_BUNDLE_ENCRYPT_TO) to encrypt the payload, or "
                "--no-encrypt to write it unencrypted on purpose",
            )
        if recipient_key_id is not None and not recipient_key_id.strip():
            raise BundleError("bad_recipient_key_id", "--recipient-key-id must not be empty")
        new_signer = crypto.resolve_key(sign_spec, what="--sign-key")
        recipient = crypto.resolve_key(encrypt_spec, what="--encrypt-to") if encrypt_spec else None
        verified = _open(path, verify_key, decrypt_key)
        packed = packer.reseal(
            verified, sign_key=new_signer, encrypt_to=recipient, recipient_key_id=recipient_key_id
        )
    except OSError as exc:
        _fail(as_json, BundleError("unreadable", f"{path}: {exc.strerror or exc}"))
    except BundleError as exc:
        _fail(as_json, exc)
    partial = output.with_name(output.name + ".partial")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(packed.data)
        partial.replace(output)
    except OSError as exc:
        _fail(as_json, BundleError("unwritable", f"{output}: {exc.strerror or exc}"))

    env = packed.envelope
    out: dict[str, Any] = {
        "ok": True,
        "output_path": str(output),
        "format": env["format"],
        "encrypted": env["encrypted"],
        "payload_sha256": env["payload_sha256"],
        "content_sha256": packed.content_sha256,
        "signer_key_id": env["signer"]["key_id"],
        "previous_signer_key_id": verified.signer_key_id,
        "recipient_key_id": (env["encryption"] or {}).get("recipient_key_id"),
        "project_name": env["project_name"],
        "project_version": env["project_version"],
        "tuvl_version": env["tuvl_version"],
        "file_count": packed.file_count,
    }
    if as_json:
        print(json.dumps(out, sort_keys=True))
        return
    console.print(
        f"[green]✓ verified[/green] signer {out['previous_signer_key_id']} · "
        f"content sha256 {out['content_sha256'][:16]}…"
    )
    console.print(
        f"[green]✓ re-sealed[/green] {escape(str(output))} — {out['file_count']} files, "
        f"{'encrypted' if out['encrypted'] else '[yellow]not encrypted[/yellow]'}, "
        f"signer {out['signer_key_id']}"
    )


def _fail(as_json: bool, exc: BundleError) -> NoReturn:
    if as_json:
        print(json.dumps({"ok": False, "error": exc.as_dict()}, sort_keys=True))
    else:
        Console(stderr=True).print(f"[red]✗ {exc.code}:[/red] {escape(exc.message)}")
    raise typer.Exit(1)
