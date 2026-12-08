"""Guardrails fail closed: a check the engine cannot apply is refused when the artifact is registered,
whatever its source, and is a violation if it runs anyway."""

from __future__ import annotations

from typing import Any

import pytest

from tuvl.core.artifacts import registry
from tuvl.core.artifacts.loader import _register_artifact_from_dict, structured_spec_problem
from tuvl.core.engine.guardrails import GuardrailViolationError, run_guardrails

LEAK = '"my API_KEY is sk-123 and this text is far longer than three characters"'


@pytest.fixture(autouse=True)
def artifacts(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    fresh: dict[str, Any] = {}
    monkeypatch.setattr(registry, "ARTIFACT_REGISTRY", fresh)
    return fresh


def _stored(name: str, checks: list[dict[str, Any]]) -> list[str]:
    """As a row written before the shape was checked would be loaded: straight into the registry."""
    registry.register_artifact(
        name=name, type_="guardrail", version=1, source="db", content={"checks": checks}
    )
    return [f"artifact://{name}"]


@pytest.mark.parametrize(
    "check",
    [
        {"check": "regex-deny", "patterns": ["(?i)api[_-]?key"]},  # the name is regex_deny
        {"check": "max_chars"},
        {"check": "max_chars", "limit": 0},
        {"check": "regex_deny", "patterns": []},
        {"check": "regex_deny", "patterns": ["("]},
        {"check": "json_schema", "schema": {"type": "string", "format": "email"}},
        {"check": "json_schema", "schema": {"oneOf": [{"type": "string"}]}},
        {"check": "json_schema"},
    ],
)
async def test_a_check_the_engine_cannot_apply_is_a_violation(check: dict[str, Any]) -> None:
    assert structured_spec_problem("guardrail", {"checks": [check]})
    with pytest.raises(GuardrailViolationError) as refused:
        await run_guardrails(_stored("g", [check]), LEAK, gate="output", step_id="a")
    assert refused.value.check == "invalid"


async def test_a_guardrail_without_checks_is_a_violation() -> None:
    registry.register_artifact(name="g", type_="guardrail", version=1, source="db", content={})
    with pytest.raises(GuardrailViolationError):
        await run_guardrails(["artifact://g"], LEAK, gate="output", step_id="a")


def test_such_a_guardrail_is_refused_when_it_is_registered() -> None:
    document = {
        "kind": "Artifact",
        "metadata": {"name": "no-keys"},
        "spec": {"type": "guardrail", "checks": [{"check": "regex-deny", "patterns": ["x"]}]},
    }
    for source in ("file", "external"):
        with pytest.raises(ValueError, match="unknown check 'regex-deny'"):
            _register_artifact_from_dict(document, "g.yaml", source=source)
    assert "no-keys" not in registry.ARTIFACT_REGISTRY


@pytest.mark.parametrize(
    ("schema", "content", "problem"),
    [
        ({"type": "string", "maxLength": 3}, '"four"', "longer than 3"),
        ({"type": "string", "minLength": 5}, '"four"', "shorter than 5"),
        ({"type": "string", "pattern": "^[a-z]+$"}, '"Four"', "does not match"),
        ({"type": "integer", "minimum": 1, "maximum": 5}, "9", "more than 5"),
        ({"type": "integer", "minimum": 1}, "0", "less than 1"),
        ({"const": "ok"}, '"no"', "is not 'ok'"),
        ({"type": "array", "maxItems": 1}, "[1, 2]", "more than 1 items"),
        ({"type": "array", "minItems": 1}, "[]", "fewer than 1 items"),
        (
            {
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "additionalProperties": False,
            },
            '{"a": "x", "admin": true}',
            "unexpected key 'admin'",
        ),
        (
            {"type": "object", "additionalProperties": {"type": "integer"}},
            '{"a": "x"}',
            "expected integer",
        ),
    ],
)
async def test_the_schema_keywords_it_accepts_are_enforced(
    schema: dict[str, Any], content: str, problem: str
) -> None:
    refs = _stored("shape", [{"check": "json_schema", "schema": schema}])
    with pytest.raises(GuardrailViolationError, match=problem):
        await run_guardrails(refs, content, gate="output", step_id="a")


async def test_content_that_meets_every_check_passes() -> None:
    schema = {
        "title": "An answer",
        "type": "object",
        "required": ["brief"],
        "additionalProperties": False,
        "properties": {
            "brief": {"type": "string", "minLength": 1, "maxLength": 20},
            "sources": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
        },
    }
    refs = _stored(
        "ok",
        [
            {"check": "json_schema", "schema": schema},
            {"check": "regex_deny", "patterns": ["(?i)api[_-]?key"]},
            {"check": "max_chars", "limit": 200},
            {"check": "pii_mask"},
        ],
    )
    content = '{"brief": "fine", "sources": ["a"]}'
    assert await run_guardrails(refs, content, gate="output", step_id="a") == content
