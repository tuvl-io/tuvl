"""Project-wide checks for the dev API, each in a Python process of its own.

Validation, task status, spec verification, codegen and the offline tests load the whole project: they reload the
registries the live dev server serves from, import the project's agents, swap the decision providers for offline
stubs and take seconds to minutes. Run in the server they froze its event loop (every request waited, the live app's
included) and changed what the live app ran. Here each runs in a child process, from a thread, so neither happens:

- the child calls the same function the dev route used to call and writes its JSON to a file (project code may
  print to stdout), so the document is unchanged;
- identical requests share one run, and the last result is reused until a project file changes;
- a run is killed when its timeout passes or when every request waiting for it has gone.

``python -m tuvl_insight.isolated <op> <json args> <result file>`` is the child.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

#: ops whose result depends only on the project's files (no writes, no live model calls)
_PURE = frozenset({"validate", "status", "verify", "codegen", "tests"})
_TIMEOUT_S = {"tests": 900.0, "status:tests": 900.0, "verify:tests": 900.0}
_DEFAULT_TIMEOUT_S = 180.0
_KILL_GRACE_S = 5.0
_MAX_PARALLEL = 2
_MEMO_SIZE = 32
#: folders that never change what a check reports; anything else in the project does
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "deploy",
        "ui",
        "jobs",
    }  # fmt: skip
)


class CheckError(Exception):
    """The check could not produce its document: ``status`` and ``detail`` are the HTTP answer."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


# ── the parent: in the dev server ─────────────────────────────────────────────


@dataclass
class _Flight:
    task: asyncio.Task[Any]
    waiters: int = 0


@dataclass
class _State:
    flights: dict[str, _Flight] = field(default_factory=dict)
    memo: OrderedDict[str, Any] = field(default_factory=OrderedDict)
    slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(_MAX_PARALLEL))


_STATES: dict[asyncio.AbstractEventLoop, _State] = {}


def _state() -> _State:
    loop = asyncio.get_running_loop()
    if loop not in _STATES:
        _STATES[loop] = _State()
    return _STATES[loop]


def fingerprint(project: Path) -> tuple[tuple[str, int, int], ...]:
    """Every file that can change a check's answer, with its size and modification time."""
    seen: list[tuple[str, int, int]] = []
    for root, dirs, files in os.walk(project):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for name in sorted(files):
            path = os.path.join(root, name)
            with contextlib.suppress(OSError):
                st = os.stat(path)
                seen.append((path, st.st_size, st.st_mtime_ns))
    return tuple(seen)


def _timeout(op: str, args: dict[str, Any]) -> float:
    key = f"{op}:tests" if args.get("run_tests") else op
    return _TIMEOUT_S.get(key, _DEFAULT_TIMEOUT_S)


def _child_env(project: Path) -> dict[str, str]:
    from tuvl_insight import childenv

    # TUVL_DEV_RELOADER goes with the rest of TUVL_DEV_*: a child that ran the app's lifespan with it set would
    # stop the dev server's reloader
    return childenv.for_command(project, NO_COLOR="1")


def _detach() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _kill(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        kill = ["taskkill", "/F", "/T", "/PID", str(proc.pid)]
        subprocess.run(kill, capture_output=True, check=False)  # noqa: S603, S607 - Windows' own tool
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=_KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)


def _spawn(
    op: str, args: dict[str, Any], result_file: Path, log: IO[bytes]
) -> subprocess.Popen[bytes]:
    argv = [sys.executable, "-m", "tuvl_insight.isolated", op, json.dumps(args), str(result_file)]
    return subprocess.Popen(  # noqa: S603 - this interpreter and this module
        argv,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        env=_child_env(Path(args["project"])),
        **_detach(),
    )


async def _run_child(op: str, args: dict[str, Any]) -> Any:
    timeout = _timeout(op, args)
    async with _state().slots:
        with tempfile.TemporaryDirectory(prefix="tuvl-check-") as tmp:
            result_file = Path(tmp) / "result.json"
            log_file = Path(tmp) / "stderr.log"
            with log_file.open("wb") as log:
                proc = _spawn(op, args, result_file, log)
                try:
                    code = await asyncio.to_thread(proc.wait, timeout)
                except subprocess.TimeoutExpired:
                    await asyncio.to_thread(_kill, proc)
                    raise CheckError(
                        504, f"{op} took longer than {int(timeout)} s and was stopped"
                    ) from None
                except BaseException:
                    # cancelled (every caller left, or the server stops): the child must not outlive the request
                    await asyncio.shield(asyncio.to_thread(_kill, proc))
                    raise
            if result_file.is_file():
                doc = json.loads(result_file.read_text())
                if "error" in doc:
                    raise CheckError(int(doc["error"]["status"]), str(doc["error"]["detail"]))
                return doc["result"]
            tail = log_file.read_text(errors="replace")[-2000:].strip()
            raise CheckError(
                500, f"{op} stopped (exit {code}) without a result: {tail or 'no output'}"
            )


async def run_check(
    op: str,
    args: dict[str, Any],
    *,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    poll_s: float = 0.5,
) -> Any:
    """The JSON document of check *op* on ``args["project"]``, from a child process (see the module doc)."""
    state = _state()
    pure = op in _PURE and not args.get("write") and not args.get("live") and not args.get("draft")
    key = json.dumps([op, args], sort_keys=True)
    if pure:
        key += str(hash(await asyncio.to_thread(fingerprint, Path(args["project"]))))
        if key in state.memo:
            state.memo.move_to_end(key)
            return state.memo[key]
    flight = state.flights.get(key)
    if flight is None or flight.task.done() or flight.task.cancelling():
        flight = _Flight(asyncio.create_task(_run_child(op, args)))
        state.flights[key] = flight

        def _landed(task: asyncio.Task[Any], key: str = key) -> None:
            if state.flights.get(key) is flight:
                del state.flights[key]
            if (
                task.cancelled() or task.exception() is not None
            ):  # retrieved: no warning when nobody waits
                return
            if pure:
                state.memo[key] = task.result()
                while len(state.memo) > _MEMO_SIZE:
                    state.memo.popitem(last=False)

        flight.task.add_done_callback(_landed)
    flight.waiters += 1
    try:
        while True:
            done, _ = await asyncio.wait({flight.task}, timeout=poll_s)
            if done:
                return flight.task.result()
            if is_disconnected is not None and await is_disconnected():
                raise CheckError(499, "the client went away")
    finally:
        flight.waiters -= 1
        if flight.waiters == 0 and not flight.task.done():
            flight.task.cancel()


# ── the child: a process of its own ──────────────────────────────────────────


def _load(project: Path, *, agents: bool = False) -> None:
    from tuvl.core.config import settings, use_project
    from tuvl.core.config_loader import load_all_configs
    from tuvl.runtime.code import load_agents

    use_project(str(project))
    load_all_configs(project)
    if agents:
        load_agents(settings.dir_for("agents"))


def _validate(project: Path) -> dict[str, Any]:
    from tuvl.core.config import use_project
    from tuvl_insight.cli.commands.validate import run_validation

    use_project(str(project))
    result, *_ = run_validation(project, echo=False)
    return {
        "valid": not result.errors,
        "errors": [i.to_json() for i in result.errors],
        "warnings": [i.to_json() for i in result.warnings],
        "notes": [i.to_json() for i in result.notes],
        "profiles": result.profiles,
    }


def _status(project: Path, spec: str | None, run_tests: bool) -> dict[str, Any]:
    from tuvl.core.config import use_project
    from tuvl_insight.spec.tasks import TaskPlanError, status_report

    use_project(str(project))
    try:
        return asyncio.run(status_report(project, spec, run_tests=run_tests))
    except TaskPlanError as exc:
        raise CheckError(422, str(exc)) from exc


def _verify(project: Path, spec: str | None, run_tests: bool) -> dict[str, Any]:
    from tuvl_insight.spec.parse import SpecError
    from tuvl_insight.spec.verify import verify_report

    _load(project, agents=run_tests)
    try:
        return asyncio.run(verify_report(project, spec, run_tests=run_tests))
    except SpecError as exc:
        raise CheckError(422, str(exc)) from exc


def _codegen(project: Path, write: bool) -> dict[str, Any]:
    from tuvl_insight import codegen as generator

    return generator.run(project, write=write)


def _tests(project: Path, only: str | None, live: bool) -> dict[str, Any]:
    from tuvl.core.config import use_project
    from tuvl_insight.cli.commands.test import _run

    use_project(str(project))
    results, warnings = asyncio.run(
        _run(project, live=live, allow_uncertain=False, only=only, strict=False)
    )
    return {
        "passed": all(r.status == "passed" for r in results),
        "stubbed": [r.name for r in results if r.status == "stubbed"],
        "tests": [r.to_json() for r in results],
        "warnings": warnings,
    }


def _child(op: str, args: dict[str, Any]) -> Any:
    project = Path(args["project"])
    if op == "validate":
        return _validate(project)
    if op == "status":
        return _status(project, args.get("spec"), bool(args.get("run_tests")))
    if op == "verify":
        return _verify(project, args.get("spec"), bool(args.get("run_tests")))
    if op == "codegen":
        return _codegen(project, bool(args.get("write")))
    if op == "tests":
        return _tests(project, args.get("only"), bool(args.get("live")))
    raise CheckError(400, f"unknown check {op!r}")


def main(argv: list[str]) -> int:
    op, raw, out = argv
    try:
        doc: dict[str, Any] = {"result": _child(op, json.loads(raw))}
    except CheckError as exc:
        doc = {"error": {"status": exc.status, "detail": exc.detail}}
    Path(out).write_text(json.dumps(doc, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
