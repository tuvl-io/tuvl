"""Guardrails — artifact-backed I/O validation for agent steps.

A ``type: guardrail`` artifact declares a closed set of checks::

    kind: Artifact
    metadata: { name: brief-schema-check }
    spec:
      type: guardrail
      checks:
        - check: json_schema
          schema: { type: object, required: [brief, sources] }
        - check: regex_deny
          patterns: ["(?i)api[_-]?key"]
        - check: max_chars
          limit: 20000
        - check: pii_mask                # masks secure fields, never fails

All checks are deterministic. An LLM-judged gate is a ``type: judge``
artifact listed beside guardrails (``tuvl.runtime.judges``), and fails closed.

Attached via ``agent.guardrails: {input: […], output: […], tools: […]}`` on
``llm`` and ``loop`` agents — input before the model is called, output on
the final result, tools on each tool observation. A failing check emits the
reserved signal ``guardrail_violation``.
"""

from __future__ import annotations

import json
import re
from typing import Any

import structlog

from tuvl.core.artifacts.registry import resolve_structured

logger = structlog.get_logger(__name__)

#: Closed set of guardrail checks.
GUARDRAIL_CHECKS: frozenset[str] = frozenset({"json_schema", "regex_deny", "max_chars", "pii_mask"})


class GuardrailViolationError(Exception):
    """A guardrail check failed — routed as the reserved ``guardrail_violation``
    signal, never raised to the client."""

    def __init__(self, artifact: str, check: str, detail: str) -> None:
        super().__init__(f"guardrail '{artifact}' check '{check}' failed: {detail}")
        self.artifact = artifact
        self.check = check
        self.detail = detail


def _try_parse_json(content: str) -> Any | None:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.MULTILINE)
    try:
        return json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        return None


#: The JSON-Schema keywords ``json_schema`` enforces. Any other validation keyword is refused when the
#: artifact is registered: a check that is written and not applied is worse than none.
SCHEMA_KEYWORDS: frozenset[str] = frozenset(
    {
        "type",
        "enum",
        "const",
        "required",
        "properties",
        "additionalProperties",
        "items",
        "minLength",
        "maxLength",
        "pattern",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
    }
)
#: Keywords that describe and do not constrain.
SCHEMA_ANNOTATIONS: frozenset[str] = frozenset(
    {"title", "description", "default", "examples", "$schema", "$id", "$comment"}
)
_SCHEMA_TYPES: dict[str, Any] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def schema_problems(schema: Any, path: str = "$") -> list[str]:
    """What in *schema* this check cannot apply: a keyword outside :data:`SCHEMA_KEYWORDS`, or a
    malformed one."""
    if not isinstance(schema, dict):
        return [f"{path}: a schema is a mapping"]
    problems = [
        f"{path}: keyword '{key}' is not supported (supported: {', '.join(sorted(SCHEMA_KEYWORDS))})"
        for key in schema
        if key not in SCHEMA_KEYWORDS and key not in SCHEMA_ANNOTATIONS
    ]
    if "type" in schema and schema["type"] not in _SCHEMA_TYPES:
        problems.append(f"{path}: type must be one of {', '.join(_SCHEMA_TYPES)}")
    for key in ("minLength", "maxLength", "minItems", "maxItems"):
        if key in schema and (not isinstance(schema[key], int) or isinstance(schema[key], bool)):
            problems.append(f"{path}: {key} must be an integer")
    for key in ("minimum", "maximum"):
        if key in schema and not _is_number(schema[key]):
            problems.append(f"{path}: {key} must be a number")
    if "pattern" in schema:
        try:
            re.compile(str(schema["pattern"]))
        except re.error as exc:
            problems.append(f"{path}: pattern does not compile ({exc})")
    for key, sub in (schema.get("properties") or {}).items():
        problems += schema_problems(sub, f"{path}.{key}")
    if "items" in schema:
        problems += schema_problems(schema["items"], f"{path}[]")
    extra = schema.get("additionalProperties")
    if extra is not None and not isinstance(extra, bool):
        problems += schema_problems(extra, f"{path}.*")
    return problems


def spec_problems(spec: Any) -> list[str]:
    """Why a guardrail's spec cannot be applied as written, or ``[]``. Checked when the artifact is
    registered, whatever its source, and again before it runs: a guardrail fails closed."""
    checks = spec.get("checks") if isinstance(spec, dict) else None
    if not isinstance(checks, list) or not checks:
        return ["`checks` must be a non-empty list"]
    problems: list[str] = []
    for index, check in enumerate(checks):
        where = f"checks[{index}]"
        kind = check.get("check") if isinstance(check, dict) else None
        if kind not in GUARDRAIL_CHECKS:
            problems.append(
                f"{where}: unknown check {kind!r} (one of {', '.join(sorted(GUARDRAIL_CHECKS))})"
            )
        elif kind == "max_chars":
            limit = check.get("limit")
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
                problems.append(f"{where}: max_chars needs a positive `limit`")
        elif kind == "regex_deny":
            patterns = check.get("patterns")
            if not isinstance(patterns, list) or not patterns:
                problems.append(f"{where}: regex_deny needs a non-empty `patterns` list")
                continue
            for pattern in patterns:
                try:
                    re.compile(str(pattern))
                except re.error as exc:
                    problems.append(f"{where}: pattern {pattern!r} does not compile ({exc})")
        elif kind == "json_schema":
            problems += [f"{where}: {p}" for p in schema_problems(check.get("schema"))]
    return problems


def _check_json_schema(schema: dict[str, Any], value: Any, path: str = "$") -> str | None:
    """The first way *value* breaks *schema* (the keywords of :data:`SCHEMA_KEYWORDS`), or None."""
    expected = schema.get("type")
    if expected and not _SCHEMA_TYPES[expected](value):
        return f"{path}: expected {expected}, got {type(value).__name__}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: value {value!r} not in enum {schema['enum']}"
    if "const" in schema and value != schema["const"]:
        return f"{path}: value {value!r} is not {schema['const']!r}"
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            return f"{path}: shorter than {schema['minLength']} characters"
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return f"{path}: longer than {schema['maxLength']} characters"
        if "pattern" in schema and not re.search(str(schema["pattern"]), value):
            return f"{path}: does not match {schema['pattern']!r}"
    if _is_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: less than {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: more than {schema['maximum']}"
    if isinstance(value, dict):
        for req in schema.get("required") or []:
            if req not in value:
                return f"{path}: missing required key '{req}'"
        properties = schema.get("properties") or {}
        for key, sub in properties.items():
            if key in value:
                problem = _check_json_schema(sub, value[key], f"{path}.{key}")
                if problem:
                    return problem
        extra = schema.get("additionalProperties")
        for key in value.keys() - properties.keys() if extra is not None else ():
            if extra is False:
                return f"{path}: unexpected key '{key}'"
            if isinstance(extra, dict):
                problem = _check_json_schema(extra, value[key], f"{path}.{key}")
                if problem:
                    return problem
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"{path}: fewer than {schema['minItems']} items"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{path}: more than {schema['maxItems']} items"
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(value):
                problem = _check_json_schema(schema["items"], item, f"{path}[{i}]")
                if problem:
                    return problem
    return None


async def run_guardrails(
    refs: list[str],
    content: str,
    *,
    gate: str,
    step_id: str,
) -> str:
    """Run every check of every referenced guardrail against *content*.

    Returns the (possibly transformed — ``pii_mask``) content; raises
    :class:`GuardrailViolationError` on the first failing check.
    """
    for ref in refs:
        where = f"agent:{step_id} guardrails.{gate}"
        spec = resolve_structured(ref, site="guardrails", where=where)
        name = ref.removeprefix("artifact://").split("@")[0]
        invalid = spec_problems(spec)
        if invalid:
            # a check this engine cannot apply must not read as a check that passed
            raise GuardrailViolationError(name, "invalid", invalid[0])
        for check in spec["checks"]:
            kind = str(check["check"])
            if kind == "max_chars":
                limit = int(check["limit"])
                if len(content) > limit:
                    raise GuardrailViolationError(
                        name, "max_chars", f"content is {len(content)} chars (limit {limit})"
                    )
            elif kind == "regex_deny":
                for pattern in check["patterns"]:
                    if re.search(str(pattern), content):
                        raise GuardrailViolationError(
                            name, "regex_deny", f"content matches denied pattern {pattern!r}"
                        )
            elif kind == "json_schema":
                parsed = _try_parse_json(content)
                if parsed is None:
                    raise GuardrailViolationError(name, "json_schema", "content is not valid JSON")
                problem = _check_json_schema(check.get("schema") or {}, parsed)
                if problem:
                    raise GuardrailViolationError(name, "json_schema", problem)
            elif kind == "pii_mask":
                # Transform, never a failure: mask declared secure fields in
                # JSON content so PII can't cross the gate unmasked.
                parsed = _try_parse_json(content)
                if isinstance(parsed, (dict, list)):
                    from tuvl.core.engine.masking import mask_secure_json
                    from tuvl.core.models.loader import SECURE_FIELDS

                    content = json.dumps(mask_secure_json(parsed, SECURE_FIELDS), default=str)
        logger.debug("guardrail.passed", artifact=name, gate=gate, step_id=step_id)
    return content
