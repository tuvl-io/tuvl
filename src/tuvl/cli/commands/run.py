import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from rich.console import Console
from rich.panel import Panel

if TYPE_CHECKING:
    from tuvl.bundle.runtime import PreparedBundle, RunningBundle

console = Console()


def serve_cmd(
    port: int = typer.Option(8885, "--port", "-p", help="Port to bind the engine on."),
    host: str = typer.Option("0.0.0.0", "--host", help="Host interface to bind."),
    workers: int = typer.Option(1, "--workers", "-w", help="Number of uvicorn workers."),
    project_dir: Path = typer.Option(
        None,
        "--project-dir",
        "-d",
        help="Path to the tuvl project directory (contains models/, workflows/, etc.). Defaults to current directory.",
        exists=True,
        file_okay=False,
    ),
    allow_hosts: list[str] = typer.Option(
        [],
        "--allow-host",
        "-H",
        help=(
            "Restrict access to this IP or CIDR (e.g. --allow-host 10.0.0.0/8). "
            "Can be repeated. When set, all other IPs (except localhost) are rejected."
        ),
    ),
    role: str = typer.Option(
        "all",
        "--role",
        help=(
            "all: serve HTTP and execute queued runs; api: serve HTTP, executing only "
            "synchronous requests inline; worker: execute queued runs (HTTP still serves health)."
        ),
    ),
    concurrency: int = typer.Option(
        8, "--concurrency", "-c", help="Runs each process executes at once.", min=1
    ),
    graceful_timeout: int = typer.Option(
        20,
        "--graceful-timeout",
        help="Seconds to let open requests finish after SIGTERM, before the runtime drains.",
        min=1,
    ),
    drain_timeout: float = typer.Option(
        20.0,
        "--drain-timeout",
        help=(
            "Seconds the worker waits for running runs at shutdown. A run still going is "
            "interrupted; its lease expires and another worker resumes it."
        ),
        min=0,
    ),
    forwarded_allow_ips: str = typer.Option(
        None,
        "--forwarded-allow-ips",
        help=(
            "Proxies (IPs or CIDRs, comma-separated) whose X-Forwarded-For is trusted, so "
            "--allow-host sees the real client. Behind an ingress set the ingress network; "
            "'*' trusts every sender and lets a client spoof its address. Default: 127.0.0.1."
        ),
    ),
    limit_max_requests: int = typer.Option(
        None,
        "--limit-max-requests",
        help="Restart each worker after this many requests (bounds slow memory growth).",
        min=1,
    ),
    bundle: Path = typer.Option(
        None,
        "--bundle",
        help="Serve a signed .tuvlpkg bundle instead of a project directory.",
        exists=True,
        dir_okay=False,
    ),
    verify_key: str = typer.Option(
        None,
        "--verify-key",
        help="With --bundle: the trusted Ed25519 public key (file, base64 or env:NAME). "
        "Default: TUVL_BUNDLE_VERIFY_KEY. Required.",
    ),
    decrypt_key: str = typer.Option(
        None,
        "--decrypt-key",
        help="With --bundle: the X25519 private key (file, base64 or env:NAME). "
        "Default: TUVL_BUNDLE_DECRYPT_KEY.",
    ),
    env_file: Path = typer.Option(
        None,
        "--env-file",
        help="With --bundle: variables added to the environment the bundle runs with.",
        exists=True,
        dir_okay=False,
    ),
    extract_dir: Path = typer.Option(
        None,
        "--extract-dir",
        help="With --bundle: extract here (empty, or private to you) and keep it; "
        "default: a private temporary directory removed at shutdown.",
    ),
) -> None:
    """Start the engine in production mode (uvicorn)."""
    if role not in ("all", "api", "worker"):
        raise typer.BadParameter("--role must be one of: all, api, worker")
    if bundle is not None:
        if project_dir is not None:
            raise typer.BadParameter("--bundle and --project-dir exclude each other")
        if workers != 1:
            raise typer.BadParameter("--bundle serves one process: run more instances instead")
        _serve_bundle(
            bundle,
            verify_key=verify_key,
            decrypt_key=decrypt_key,
            env_file=env_file,
            extract_dir=extract_dir,
            role=role,
            host=host,
            port=port,
            allow_hosts=allow_hosts,
            concurrency=concurrency,
            graceful_timeout=graceful_timeout,
            drain_timeout=drain_timeout,
            forwarded_allow_ips=forwarded_allow_ips,
            limit_max_requests=limit_max_requests,
        )
        return
    if any(v is not None for v in (verify_key, decrypt_key, env_file, extract_dir)):
        raise typer.BadParameter(
            "--verify-key, --decrypt-key, --env-file and --extract-dir need --bundle"
        )
    resolved = (project_dir or Path(".")).resolve()
    hosts_line = (
        f"\n[dim]Allowed hosts:[/dim] [cyan]{', '.join(allow_hosts)}[/cyan]" if allow_hosts else ""
    )
    console.print(
        Panel(
            f"Starting tuvl engine in [bold]production mode[/bold]\n"
            f"Project: [bold]{resolved}[/bold]\n"
            f"Listening on [bold]{host}:{port}[/bold] with [bold]{workers}[/bold] worker(s), "
            f"role [bold]{role}[/bold].{hosts_line}",
            title="[blue]tuvl serve app[/blue]",
            border_style="blue",
        )
    )

    env = os.environ.copy()
    env["TUVL_PROJECT_DIR"] = str(resolved)
    env["TUVL_ROLE"] = role
    env["TUVL_WORKER_CONCURRENCY"] = str(concurrency)
    env["TUVL_SHUTDOWN_DRAIN_SECONDS"] = str(drain_timeout)
    if allow_hosts:
        env["TUVL_ALLOWED_HOSTS"] = ",".join(allow_hosts)

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "tuvl.core.app:app",
        "--host",
        host,
        "--port",
        str(port),
        "--workers",
        str(workers),
        "--timeout-graceful-shutdown",
        str(graceful_timeout),
        "--no-server-header",
    ]
    if forwarded_allow_ips:
        cmd += ["--forwarded-allow-ips", forwarded_allow_ips]
    if limit_max_requests:
        cmd += ["--limit-max-requests", str(limit_max_requests)]

    if os.name == "nt":  # no exec on Windows: run uvicorn as a child
        raise typer.Exit(subprocess.run(cmd, env=env).returncode)
    # uvicorn replaces this process, so it is PID 1 in a container and receives SIGTERM itself;
    # a child process would be killed with its parent and never shut down cleanly.
    sys.stdout.flush()
    sys.stderr.flush()
    os.execvpe(cmd[0], cmd, env)


def open_bundle(
    path: Path,
    *,
    verify_key: str | None,
    decrypt_key: str | None,
    env_file: Path | None,
    extract_dir: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
    role: str = "all",
    preimport_agents: bool = True,
) -> tuple["PreparedBundle", "RunningBundle"]:
    """Verify, extract and start a bundle for a command, with the key rules of ``serve app --bundle``.

    The bundle's environment is ``os.environ`` with *env_file*, then *extra_env*, over it. A ``.env``
    in the current directory supplies nothing, and the decrypt key leaves ``os.environ`` before any
    bundle code is imported. An error is printed and ends the command; otherwise the caller closes
    ``running``, which also removes the extracted files.
    """
    import atexit

    from dotenv import dotenv_values

    from tuvl.bundle import BundleError, crypto
    from tuvl.bundle.runtime import BundleRuntime
    from tuvl.core import env as runtime_env

    # a .env in the current directory must not choose the trusted key or configure the bundle
    runtime_env.drop_env_file_values()
    verify = verify_key or (
        "env:TUVL_BUNDLE_VERIFY_KEY" if os.environ.get("TUVL_BUNDLE_VERIFY_KEY") else None
    )
    if not verify:
        console.print(
            "[red]A bundle is opened only with --verify-key (or TUVL_BUNDLE_VERIFY_KEY).[/red]"
        )
        raise typer.Exit(2)
    decrypt = decrypt_key or (
        "env:TUVL_BUNDLE_DECRYPT_KEY" if os.environ.get("TUVL_BUNDLE_DECRYPT_KEY") else None
    )
    try:
        trusted = crypto.resolve_key(verify, what="--verify-key")
        private = crypto.resolve_key(decrypt, what="--decrypt-key") if decrypt else None
    except BundleError as exc:
        console.print(f"[red]✗ {exc.code}:[/red] {exc.message}")
        raise typer.Exit(1) from exc
    # the private key is not left where the bundle's code can read it
    private_names = {"TUVL_BUNDLE_DECRYPT_KEY"}
    if decrypt and decrypt.startswith("env:"):
        private_names.add(decrypt[4:])
    for name in private_names:
        os.environ.pop(name, None)
    env = dict(os.environ)
    if env_file is not None:
        env.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
        for name in private_names:
            env.pop(name, None)
    env.update(extra_env or {})
    try:
        prepared = BundleRuntime.prepare(
            path,
            verify_key=trusted,
            decrypt_key=private,
            extract_dir=extract_dir,
            preimport_agents=preimport_agents,
        )
    except BundleError as exc:
        console.print(f"[red]✗ {exc.code}:[/red] {exc.message}")
        raise typer.Exit(1) from exc
    atexit.register(prepared.cleanup)
    try:
        running = prepared.start(env=env, role=role)  # type: ignore[arg-type]
    except BundleError as exc:
        prepared.cleanup()
        console.print(f"[red]✗ {exc.code}:[/red] {exc.message}")
        raise typer.Exit(1) from exc
    return prepared, running


def _serve_bundle(
    path: Path,
    *,
    verify_key: str | None,
    decrypt_key: str | None,
    env_file: Path | None,
    extract_dir: Path | None,
    role: str,
    host: str,
    port: int,
    allow_hosts: list[str],
    concurrency: int,
    graceful_timeout: int,
    drain_timeout: float,
    forwarded_allow_ips: str | None,
    limit_max_requests: int | None,
) -> None:
    import asyncio

    import uvicorn
    from uvicorn.main import STARTUP_FAILURE

    extra = {
        "TUVL_WORKER_CONCURRENCY": str(concurrency),
        "TUVL_SHUTDOWN_DRAIN_SECONDS": str(drain_timeout),
    }
    if allow_hosts:
        extra["TUVL_ALLOWED_HOSTS"] = ",".join(allow_hosts)
    with _StopSignals() as stop:
        prepared, running = open_bundle(
            path,
            verify_key=verify_key,
            decrypt_key=decrypt_key,
            env_file=env_file,
            extract_dir=extract_dir,
            extra_env=extra,
            role=role,
        )
        envelope = prepared.envelope
        console.print(
            Panel(
                f"Serving bundle [bold]{envelope.get('project_name')}[/bold] "
                f"{envelope.get('project_version')} (signer {envelope['signer']['key_id']})\n"
                f"Listening on [bold]{host}:{port}[/bold], role [bold]{role}[/bold].",
                title="[blue]tuvl serve app --bundle[/blue]",
                border_style="blue",
            )
        )
        server = uvicorn.Server(
            uvicorn.Config(
                running.asgi_app,
                host=host,
                port=port,
                timeout_graceful_shutdown=graceful_timeout,
                server_header=False,
                forwarded_allow_ips=forwarded_allow_ips,
                limit_max_requests=limit_max_requests,
            )
        )
        stop.server = server

        async def serve() -> None:
            try:
                if not stop.received:
                    await server.serve()
            finally:
                await running.close()

        try:
            asyncio.run(serve())
        finally:
            prepared.cleanup()
        # After a failed startup ``Server.serve`` just returns; the exit code is ``uvicorn.run``'s.
        if not server.started and not stop.received:
            raise typer.Exit(STARTUP_FAILURE)


class _StopSignals:
    """Hold SIGINT, SIGTERM and SIGHUP while a bundle is loaded and served, and raise the last one
    again once the extracted files are removed.

    uvicorn raises a stop signal again as soon as it has shut down, which would end the process
    before any cleanup; here that lands in :meth:`_remember` instead.
    """

    def __init__(self) -> None:
        self.received: list[int] = []
        self.server: Any = None
        self._previous: dict[int, Any] = {}

    def __enter__(self) -> "_StopSignals":
        import signal

        caught = [signal.SIGINT, signal.SIGTERM]
        if hasattr(signal, "SIGHUP"):
            caught.append(signal.SIGHUP)
        self._previous = {number: signal.signal(number, self._remember) for number in caught}
        return self

    def _remember(self, signum: int, _frame: Any) -> None:
        self.received.append(signum)
        if self.server is not None:
            self.server.should_exit = True

    def __exit__(self, *_exc: object) -> None:
        import signal

        for number, handler in self._previous.items():
            signal.signal(number, handler)
        if self.received:
            signal.raise_signal(self.received[-1])


run_cmd = serve_cmd
