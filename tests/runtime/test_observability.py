"""Per-run and per-agent OTel spans (spec §19) and observe-only hooks."""

from __future__ import annotations

from typing import Any

import pytest
import structlog
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession

import tuvl.runtime.runner as runner_mod
from tuvl.contract.schema import WorkflowDocument
from tuvl.core.artifacts import registry as artifacts
from tuvl.core.artifacts.registry import ArtifactEntry, ArtifactVersion
from tuvl.core.engine.hooks import emit_hooks
from tuvl.runtime import queue
from tuvl.runtime.code import AGENT_REGISTRY
from tuvl.runtime.queue import Worker
from tuvl.runtime.runner import Runner, workflow_hash


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runner_mod, "_tracer", provider.get_tracer("test"))
    return exporter


def _register_hook(monkeypatch: pytest.MonkeyPatch, name: str, **spec: str) -> None:
    content = {"type": "hook", **spec}
    monkeypatch.setitem(
        artifacts.ARTIFACT_REGISTRY,
        name,
        ArtifactEntry(
            name,
            "hook",
            versions={1: ArtifactVersion(content=content, content_hash="x", source="file")},
        ),
    )


@pytest.fixture
def log_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    _register_hook(monkeypatch, "on-start", on="before_step", action="log")
    _register_hook(monkeypatch, "on-end", on="after_step")
    _register_hook(monkeypatch, "on-fail", on="on_error", action="log")


async def _ok(inp: Any, ctx: Any) -> dict[str, Any]:
    return {"n": 1}


async def _boom(inp: Any, ctx: Any) -> None:
    raise RuntimeError("boom")


async def test_spans_and_hooks(
    pg_engine: AsyncEngine,
    spans: InMemorySpanExporter,
    log_hooks: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(AGENT_REGISTRY, "ok_agent", _ok)
    monkeypatch.setitem(AGENT_REGISTRY, "boom_agent", _boom)
    doc = WorkflowDocument.model_validate(
        {
            "kind": "Workflow",
            "version": "tuvl/v2",
            "metadata": {"name": "wf"},
            "spec": {
                "hooks": ["artifact://on-fail@1"],
                "agents": [
                    {
                        "id": "first",
                        "description": "d",
                        "engine": "code",
                        "code": {"run": "ok_agent"},
                        "outputs": {"n": "int"},
                        "hooks": ["artifact://on-start@1", "artifact://on-end@1"],
                        "routes": {"default": "second"},
                    },
                    {
                        "id": "second",
                        "description": "d",
                        "engine": "code",
                        "code": {"run": "boom_agent"},
                        "routes": {"default": "END", "error": "END.failed"},
                    },
                ],
                "outputs": {"default": {}, "failed": {"status": 500}},
            },
        }
    )
    async with AsyncSession(pg_engine) as s:
        await queue.enqueue(
            s, workflow="wf", workflow_hash=workflow_hash(doc), trigger="t", input={}
        )
        await s.commit()
    worker = Worker(pg_engine, Runner(pg_engine, {"wf": doc}), owner="w")
    with structlog.testing.capture_logs() as logs:
        await worker.claim_some()
        await worker.drain()

    finished = {s.name: s for s in spans.get_finished_spans()}
    assert set(finished) == {"tuvl.run", "tuvl.agent first", "tuvl.agent second"}
    first, second, run = (
        finished["tuvl.agent first"],
        finished["tuvl.agent second"],
        finished["tuvl.run"],
    )
    assert first.parent is not None and first.parent.span_id == run.context.span_id
    assert dict(first.attributes) == {
        "tuvl.workflow": "wf",
        "tuvl.agent": "first",
        "tuvl.engine": "code",
        "tuvl.determinism": "deterministic",
        "tuvl.signal": "default",
        "tuvl.tokens": 0,
        "tuvl.attempt": 1,
    }
    assert second.attributes["tuvl.error_type"] == "code_exception"
    assert second.status.status_code.name == "ERROR"

    fired = [
        (e["hook"], e["hook_event"], e["step_id"], e.get("signal"))
        for e in logs
        if e["event"] == "workflow.hook"
    ]
    assert fired == [
        ("on-start", "before_step", "first", None),
        ("on-end", "after_step", "first", "default"),
        ("on-fail", "on_error", "second", "error"),
    ]


async def _emit(name: str, **kwargs: Any) -> list[Any]:
    with structlog.testing.capture_logs() as logs:
        await emit_hooks(
            [f"artifact://{name}@1"], "before_step", workflow="wf", step_id="first", **kwargs
        )
    return logs


async def test_a_notify_hook_without_a_runner_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    _register_hook(monkeypatch, "tell", on="before_step", action="notify")
    (entry,) = await _emit("tell")
    assert (entry["event"], entry["hook"], entry["hook_event"]) == (
        "hook.notify_unavailable",
        "tell",
        "before_step",
    )


async def test_a_failing_hook_is_logged_and_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(spec: dict[str, Any], payload: dict[str, Any]) -> None:
        assert payload["event"] == "before_step"
        raise RuntimeError("no")

    _register_hook(monkeypatch, "tell", on="before_step", action="notify")
    (entry,) = await _emit("tell", notify_runner=refuse)
    assert (entry["event"], entry["hook_event"], entry["exc_type"]) == (
        "hook.failed",
        "before_step",
        "RuntimeError",
    )
