"""``tuvl keys`` subcommands for the access-token signing key.

Production mode (``tuvl serve app``) requires a persistent Ed25519 private key in
``TUVL_SIGNING_KEY`` so minted access tokens survive restarts and are
never signed with an ephemeral dev key. ``tuvl dev`` generates an ephemeral key
automatically; production fails closed and points the operator here.

* ``tuvl generate key`` — print a fresh 64-hex Ed25519 private key (plus the
  ``.env`` line to paste), or write it straight into the project ``.env`` with
  ``--write``.
* ``tuvl generate key --type bundle-sign|bundle-encrypt`` — an Ed25519 or X25519
  keypair for ``tuvl ship --format bundle``, as raw 32-byte keys in base64.
* ``tuvl generate key --type oidc-rsa`` — the RSA key an OpenID provider signs RS256 ID
  tokens with (``TUVL_OIDC_RSA_KEY``).
"""

from __future__ import annotations

import os
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel

console = Console()

keys_app = typer.Typer(
    name="keys",
    help="Manage the access-token signing key (TUVL_SIGNING_KEY).",
    no_args_is_help=True,
)

_ENV_VAR = "TUVL_SIGNING_KEY"


def _generate_hex() -> str:
    """Return a fresh 32-byte Ed25519 private key as 64 hex chars."""
    from tuvl.core.auth.keys import generate_private_key_hex

    return generate_private_key_hex()


_BUNDLE_TYPES = {
    "bundle-sign": ("Ed25519", "TUVL_BUNDLE_SIGN_KEY", "--verify-key"),
    "bundle-encrypt": ("X25519", "TUVL_BUNDLE_DECRYPT_KEY", "--encrypt-to"),
}


def _write_secret(path: Path, content: str, *, mode: int = 0o600) -> None:
    """A new file with *mode* from the start; an existing one (or a link) is replaced, not followed."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.exists():
        path.unlink()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
    with os.fdopen(fd, "w") as f:
        f.write(content)


def _bundle_key(
    key_type: str, *, write: bool, force: bool, out: Path | None, as_json: bool
) -> None:
    import json

    from tuvl.bundle import crypto

    alg, private_env, public_flag = _BUNDLE_TYPES[key_type]
    private, public = (
        crypto.generate_sign_keypair()
        if key_type == "bundle-sign"
        else crypto.generate_encrypt_keypair()
    )
    result = {
        "type": key_type,
        "alg": alg,
        "key_id": crypto.key_id(public),
        "public_key": crypto.b64e(public),
    }
    if write:
        stem = out or Path.home() / ".tuvl" / "keys" / key_type
        private_path, public_path = stem.with_suffix(".key"), stem.with_suffix(".pub")
        existing = [p for p in (private_path, public_path) if p.exists() or p.is_symlink()]
        if existing and not force:
            names = ", ".join(str(p) for p in existing)
            console.print(f"[red]{names} exists. Re-run with --force to overwrite.[/red]")
            raise typer.Exit(1)
        _write_secret(private_path, crypto.b64e(private) + "\n")
        _write_secret(public_path, crypto.b64e(public) + "\n", mode=0o644)
        result |= {"private_key_path": str(private_path), "public_key_path": str(public_path)}
    else:
        result["private_key"] = crypto.b64e(private)
    if as_json:
        print(json.dumps(result, sort_keys=True))
        return
    lines = [f"[bold]{alg}[/bold] key id [cyan]{result['key_id']}[/cyan]"]
    if write:
        lines += [
            f"private: [bold]{result['private_key_path']}[/bold] (0600)",
            f"public:  [bold]{result['public_key_path']}[/bold]",
        ]
    else:
        lines += [f"private: {result['private_key']}", f"public:  {result['public_key']}"]
    lines.append(
        f"\n[dim]Keep the private key secret (or set it in {private_env}); share the public key "
        f"for {public_flag}.[/dim]"
    )
    console.print(
        Panel("\n".join(lines), title=f"[green]{key_type} key[/green]", border_style="green")
    )


@keys_app.command("generate")
def generate_cmd(
    write: bool = typer.Option(
        False,
        "--write",
        "-w",
        help=f"Write {_ENV_VAR} into the project .env instead of only printing it.",
        is_flag=True,
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help=f"Overwrite an existing {_ENV_VAR} in .env (use with --write).",
        is_flag=True,
    ),
    project_dir: Path = typer.Option(
        Path("."),
        "--project-dir",
        "-d",
        help="Project directory whose .env to update (with --write).",
        file_okay=False,
    ),
    key_type: str = typer.Option(
        "signing",
        "--type",
        help="signing (TUVL_SIGNING_KEY for access tokens), oidc-rsa (TUVL_OIDC_RSA_KEY for an "
        "OpenID provider's RS256 ID tokens), bundle-sign (Ed25519 keypair) or "
        "bundle-encrypt (X25519 keypair) for `tuvl ship --format bundle`.",
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        "-o",
        help="Bundle keys with --write: path stem for <stem>.key and <stem>.pub "
        "(default: ~/.tuvl/keys/<type>). Keep it outside the project.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Bundle keys: machine-readable output."),
) -> None:
    """Generate a key: the access-token signing key, or a bundle signing or encryption keypair."""
    if key_type in _BUNDLE_TYPES:
        _bundle_key(key_type, write=write, force=force, out=out, as_json=as_json)
        return
    if key_type not in ("signing", "oidc-rsa"):
        console.print("[red]--type is signing, oidc-rsa, bundle-sign or bundle-encrypt.[/red]")
        raise typer.Exit(2)
    env_var = _ENV_VAR
    if key_type == "oidc-rsa":
        from tuvl.core.oidc.keys import ENV_VAR as RSA_ENV_VAR
        from tuvl.core.oidc.keys import generate_pem

        env_var = RSA_ENV_VAR
        key_value = '"' + generate_pem().strip().replace("\n", "\\n") + '"'
    else:
        key_value = _generate_hex()
    env_line = f"{env_var}={key_value}"

    if not write:
        # Plain write: Rich would wrap and box the line, and the copied value would not parse.
        typer.echo(env_line)
        console.print(
            Panel(
                "[dim]Add the line above to your project .env, then run `tuvl serve app`.\n"
                "Keep it secret and stable — changing it invalidates all existing "
                "tokens.[/dim]",
                title=f"[green]{env_var}[/green]",
                border_style="green",
            )
        )
        return

    env_path = (project_dir / ".env").resolve()
    existing = env_path.read_text() if env_path.exists() else ""
    lines = existing.splitlines()
    has_key = any(line.strip().startswith(f"{env_var}=") for line in lines)

    if has_key and not force:
        console.print(
            f"[red]{env_var} is already set in {env_path}. Re-run with --force to overwrite.[/red]"
        )
        raise typer.Exit(1)

    if has_key:
        lines = [env_line if line.strip().startswith(f"{env_var}=") else line for line in lines]
        new_content = "\n".join(lines) + "\n"
    else:
        sep = "" if existing == "" or existing.endswith("\n") else "\n"
        new_content = f"{existing}{sep}{env_line}\n"

    # Owner-only perms on create — the key is a secret.
    fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(new_content)

    console.print(
        Panel(
            f"[green]✓[/green] Wrote {env_var} to [bold]{env_path}[/bold]\n"
            "[dim]Keep it secret and stable — changing it invalidates all existing "
            "tokens.[/dim]",
            border_style="green",
        )
    )
