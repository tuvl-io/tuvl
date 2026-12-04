"""``tuvl verify bundle`` — check a ``.tuvlpkg`` signature, payload and file hashes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from rich.console import Console
from rich.markup import escape

from tuvl.bundle import BundleError

console = Console()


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
    from tuvl.bundle import crypto, verifier
    from tuvl.core import env as runtime_env

    runtime_env.drop_env_file_values()
    try:
        trusted = crypto.resolve_key(verify_key, what="--verify-key")
        spec = decrypt_key or (
            "env:TUVL_BUNDLE_DECRYPT_KEY" if os.environ.get("TUVL_BUNDLE_DECRYPT_KEY") else None
        )
        private = crypto.resolve_key(spec, what="--decrypt-key") if spec else None
        result = verifier.verify(
            verifier.read_bundle(path), verify_key=trusted, decrypt_key=private
        )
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


def _fail(as_json: bool, exc: BundleError) -> NoReturn:
    if as_json:
        print(json.dumps({"ok": False, "error": exc.as_dict()}, sort_keys=True))
    else:
        Console(stderr=True).print(f"[red]✗ {exc.code}:[/red] {escape(exc.message)}")
    raise typer.Exit(1)
