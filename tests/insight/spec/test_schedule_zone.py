"""A spec's `schedule <cron> <zone>`: parsed, scaffolded into `trigger.schedule.timezone` and verified."""

from __future__ import annotations

from typing import Any

import pytest

from tuvl.contract.schema import WorkflowDocument
from tuvl_insight.codegen import scaffold
from tuvl_insight.spec.grammar import parse_structure
from tuvl_insight.spec.parse import parse_text
from tuvl_insight.spec.verify import verify_spec

SPEC = """---
name: digest
workflow: digest
---
# Flows

## Flow: digest
Trigger: schedule 0 9 * * * Asia/Riyadh
Ends: default 200 · failed 500

1. `write` — code · out `text` (str)
"""

NO_ZONE = SPEC.replace("schedule 0 9 * * * Asia/Riyadh", "schedule 0 9 * * *")


def skeleton(text: str) -> dict[str, Any]:
    spec = parse_text(text, path="specs/digest.md", default_name="digest")
    structure = parse_structure(text)
    return scaffold.workflow_skeleton(spec, structure.flows["digest"], structure)


def schedule_findings(text: str, schedule: Any) -> list[str]:
    raw = skeleton(text)
    raw["spec"]["trigger"]["schedule"] = schedule
    spec = parse_text(text, path="specs/digest.md", default_name="digest")
    result = verify_spec(spec, text, {"digest": WorkflowDocument.model_validate(raw)}, {})
    return [f.message for f in result.errors if f.code == "R001" and "schedule" in f.message]


def test_the_zone_is_the_sixth_word() -> None:
    flow = parse_structure(SPEC).flows["digest"]
    assert (flow.schedule, flow.schedule_timezone) == ("0 9 * * *", "Asia/Riyadh")
    plain = parse_structure(NO_ZONE).flows["digest"]
    assert (plain.schedule, plain.schedule_timezone) == ("0 9 * * *", None)
    assert not parse_structure(SPEC).problems


def test_the_scaffold_writes_the_zone_and_keeps_the_shorthand_without_one() -> None:
    zoned = skeleton(SPEC)
    assert zoned["spec"]["trigger"]["schedule"] == {"cron": "0 9 * * *", "timezone": "Asia/Riyadh"}
    assert WorkflowDocument.model_validate(zoned).spec.trigger.schedule.timezone == "Asia/Riyadh"  # type: ignore[union-attr]
    assert skeleton(NO_ZONE)["spec"]["trigger"]["schedule"] == "0 9 * * *"


@pytest.mark.parametrize(
    ("text", "schedule", "expected"),
    [
        (SPEC, {"cron": "0 9 * * *", "timezone": "Asia/Riyadh"}, []),
        (NO_ZONE, "0 9 * * *", []),
        (
            SPEC,
            {"cron": "0 9 * * *", "timezone": "Europe/Berlin"},
            ["flow digest: schedule time zone Europe/Berlin ≠ spec Asia/Riyadh"],
        ),
        (SPEC, "0 9 * * *", ["flow digest: schedule time zone not set ≠ spec Asia/Riyadh"]),
        (
            NO_ZONE,
            {"cron": "0 9 * * *", "timezone": "Asia/Riyadh"},
            ["flow digest: schedule time zone Asia/Riyadh ≠ spec not set"],
        ),
    ],
)
def test_verify_compares_the_zone(text: str, schedule: Any, expected: list[str]) -> None:
    assert schedule_findings(text, schedule) == expected
