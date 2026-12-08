"""How a ``code`` agent's function is called: the :class:`CodeExecutor` seam.

The ``code`` engine validates the agent's inputs, builds a :class:`CodeInvocation` and hands it to
the active executor; the runner then checks the outputs against the contract and routes on the
signal. A custom executor (another process, a sandbox) therefore inherits the contract checks.

``inputs`` holds the validated inputs as JSON data with every ``secure: true`` field masked, and
``params`` the rendered ``code.with``. While a host environment is installed, secret values in
``params`` are masked too, unless the executor sets ``receives_secrets = True``. Only the
in-process executor receives ``local``: the unmasked typed input and the agent's ``ctx`` (its
database transaction, stores and HTTP client), which cannot leave the process.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class LocalCall:
    """What only an in-process executor may use."""

    input: Any
    ctx: Any


@dataclass(frozen=True, slots=True)
class CodeInvocation:
    agent_id: str
    module: str
    function: str
    inputs: Mapping[str, Any]
    params: Mapping[str, Any] = field(default_factory=dict, repr=False)
    timeout_ms: int | None = None
    memory_limit_mb: int | None = None
    run_id: str | None = None
    step_id: str | None = None
    bundle_sha256: str | None = None
    local: LocalCall | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class CodeResult:
    outputs: Mapping[str, Any]
    signal: str
    duration_ms: float
    #: For ``signal`` ``error`` (and ``timeout``): what failed, as the run records it.
    error_type: str | None = None
    message: str | None = None


@runtime_checkable
class CodeExecutor(Protocol):
    """An executor that runs code somewhere trusted with the project's secrets declares
    ``receives_secrets = True``; without it ``code.with`` arrives with them masked."""

    async def invoke(self, call: CodeInvocation) -> CodeResult: ...


AgentCallable = Callable[..., Any]


def _global_registry() -> Mapping[str, AgentCallable]:
    from tuvl.runtime import code

    return code.AGENT_REGISTRY


class InProcessCodeExecutor:
    """Calls the agent function in this process, from *registry*.

    Without a registry it reads the process registry that ``@agent`` fills (directory projects).
    Built-in ``tuvl.*`` agents always come from the process registry.
    """

    def __init__(self, registry: Mapping[str, AgentCallable] | None = None) -> None:
        self._registry = registry

    def resolve(self, name: str) -> AgentCallable | None:
        if self._registry is not None and name in self._registry:
            return self._registry[name]
        if self._registry is None or name.startswith("tuvl."):
            return _global_registry().get(name)
        return None

    def names(self) -> list[str]:
        if self._registry is None:
            return sorted(_global_registry())
        return sorted(
            set(self._registry) | {n for n in _global_registry() if n.startswith("tuvl.")}
        )

    async def invoke(self, call: CodeInvocation) -> CodeResult:
        started = time.perf_counter()

        def done(signal: str, outputs: Mapping[str, Any] | None = None, **error: Any) -> CodeResult:
            elapsed = (time.perf_counter() - started) * 1000
            return CodeResult(outputs or {}, signal, elapsed, **error)

        fn = self.resolve(call.agent_id)
        if fn is None:
            return done(
                "error",
                error_type="engine_unavailable",
                message=f"no @agent('{call.agent_id}') is registered",
            )
        if call.local is None:
            return done(
                "error",
                error_type="engine_unavailable",
                message="the in-process executor needs the agent's local input and ctx",
            )
        if inspect.iscoroutinefunction(fn):
            pending: Any = fn(call.local.input, call.local.ctx)
        else:
            pending = asyncio.to_thread(fn, call.local.input, call.local.ctx)
        timeout = call.timeout_ms / 1000 if call.timeout_ms else None
        try:
            returned = await asyncio.wait_for(pending, timeout)
        except TimeoutError:
            return done(
                "timeout", error_type="timeout", message=f"no result within {call.timeout_ms} ms"
            )
        except Exception as exc:
            from tuvl.runtime.engines import EngineError

            if isinstance(exc, EngineError):
                return done("error", error_type=exc.error_type, message=str(exc))
            from tuvl.runtime.runner import exception_message

            logger.exception("runtime.engine.raised", agent=call.step_id, engine="code")
            return done("error", error_type="code_exception", message=exception_message(exc))
        try:
            signal, outputs = split_result(returned)
        except NotOutputsError as exc:
            return done("error", error_type="contract_violation", message=str(exc))
        except Exception as exc:
            from tuvl.runtime.runner import exception_message

            logger.exception("runtime.engine.raised", agent=call.step_id, engine="code")
            return done("error", error_type="code_exception", message=exception_message(exc))
        return done(signal, outputs)


class NotOutputsError(ValueError):
    """An agent returned something that is not its outputs."""


def split_result(value: Any) -> tuple[str, dict[str, Any]]:
    """``(signal, outputs)`` from what an agent function returned."""
    if isinstance(value, str):
        return value, {}
    if isinstance(value, tuple):
        outputs, signal = value
        return str(signal), _as_outputs(outputs)
    return "default", _as_outputs(value)


def _as_outputs(value: Any) -> dict[str, Any]:
    from pydantic import BaseModel

    if value is None:
        return {}
    if isinstance(value, BaseModel):
        return value.model_dump(by_alias=True)
    if isinstance(value, dict):
        return value
    raise NotOutputsError(f"a code agent returned {type(value).__name__}, not its outputs")


@dataclass(frozen=True)
class _Active:
    executor: CodeExecutor
    #: agent id → (module, function), when known without importing (a bundle's manifest)
    index: Mapping[str, tuple[str, str]]
    bundle_sha256: str | None


_active: _Active | None = None


def set_executor(
    executor: CodeExecutor | None,
    *,
    index: Mapping[str, tuple[str, str]] | None = None,
    bundle_sha256: str | None = None,
) -> None:
    """Route ``code`` agents through *executor*; ``None`` restores the in-process default."""
    global _active
    _active = None if executor is None else _Active(executor, dict(index or {}), bundle_sha256)


def get_executor() -> CodeExecutor:
    return _active.executor if _active is not None else InProcessCodeExecutor()


def describe(name: str, fn: AgentCallable | None) -> tuple[str, str]:
    if _active is not None and name in _active.index:
        return _active.index[name]
    if fn is not None:
        return getattr(fn, "__module__", "") or "", getattr(fn, "__name__", "") or ""
    return "", ""


def bundle_sha256() -> str | None:
    return _active.bundle_sha256 if _active is not None else None


def agent_names() -> list[str]:
    executor = get_executor()
    names = getattr(executor, "names", None)
    return names() if callable(names) else sorted(_global_registry())
