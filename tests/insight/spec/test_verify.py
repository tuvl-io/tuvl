"""``tuvl spec verify``: the sample conforms to its spec; each divergence is reported with its rule."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tuvl.contract.schema import WorkflowDocument
from tuvl_insight.spec import parse_text
from tuvl_insight.spec.verify import model_definitions, verify_spec


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("verify")
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("TUVL_", "GEMINI_", "POSTGRES_"))
    }
    created = subprocess.run(
        [
            sys.executable,
            "-c",
            "from tuvl.cli import app; app()",
            "init",
            "demo",
            "--sample",
            "--preset",
            "ollama",
            "-y",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert created.returncode == 0, created.stdout + created.stderr
    return root / "demo"


def _verify(project: Path, edit=None, models_edit=None):
    raw = yaml.safe_load((project / "workflows" / "triage_ticket.yaml").read_text())
    if edit:
        edit(raw["spec"])
    defs = model_definitions(project)
    if models_edit:
        models_edit(defs)
    text = (project / "specs" / "triage-ticket.md").read_text()
    spec = parse_text(text, path="specs/triage-ticket.md")
    return verify_spec(spec, text, {"triage_ticket": WorkflowDocument.model_validate(raw)}, defs)


def _agent(spec: dict, agent_id: str) -> dict:
    return next(a for a in spec["agents"] if a["id"] == agent_id)


def test_the_sample_conforms(project: Path) -> None:
    result = _verify(project)
    assert not result.errors, [(f.code, f.message) for f in result.errors]
    assert result.summary() == {"steps": 4, "implemented": 4, "mismatched": 0, "exercised": 0}


@pytest.mark.parametrize(
    ("code", "edit"),
    [
        ("R001", lambda s: s["trigger"]["http"].update(path="/api/tickets")),
        ("R001", lambda s: s["trigger"]["input"].pop("customer_email")),
        ("R002", lambda s: _agent(s, "store")["tool"].update(op="upsert")),
        (
            "R003",
            lambda s: _agent(s, "classify")["outputs"].update(urgency="enum[low, medium, high]"),
        ),
        ("R004", lambda s: _agent(s, "review")["routes"].update({"false": "store"})),
        ("R005", lambda s: s["outputs"]["dismissed"].update(status=204)),
        ("R007", lambda s: _agent(s, "classify")["budget"].update(max_tokens=900)),
        ("R008", lambda s: _agent(s, "review")["human"].update(expires="8h")),
    ],
)
def test_each_divergence_is_reported(project: Path, code: str, edit) -> None:
    result = _verify(project, edit)
    assert code in {f.code for f in result.errors}, [(f.code, f.message) for f in result.findings]


def test_a_model_field_flag_divergence_is_r006(project: Path) -> None:
    def drop_secure(defs: dict) -> None:
        for f in defs["Ticket"]["fields"]:
            if f["name"] == "customer_email":
                f["secure"] = False

    result = _verify(project, models_edit=drop_secure)
    assert any(f.code == "R006" and "secure" in f.message for f in result.errors)


def test_a_pending_agent_is_unfinished_work_not_a_mismatch(project: Path) -> None:
    def to_pending(spec: dict) -> None:
        a = _agent(spec, "store")
        for key in ("tool",):
            a.pop(key)
        a["engine"] = "pending"

    result = _verify(project, to_pending)
    assert not result.errors, [(f.code, f.message) for f in result.errors]
    assert any(f.code == "R002" and "pending" in f.message for f in result.warnings)
    assert [s.impl for s in result.flows[0].steps] == ["ok", "ok", "ok", "pending"]


def test_cli_verify_runs_the_tests_and_is_strict_clean(project: Path) -> None:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("TUVL_", "GEMINI_", "POSTGRES_"))
    }
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "from tuvl.cli import app; app()",
            "verify",
            "spec",
            "--strict",
            "--json",
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    report = json.loads(done.stdout)
    assert done.returncode == 0 and report["ok"] is True, done.stdout + done.stderr
    steps = {s["step"]: s for s in report["specs"][0]["flows"][0]["steps"]}
    assert steps["store"]["tests"]["passed"] and steps["classify"]["tests"]["mocked"]


async def test_task_status_follows_spec_check_and_verify(project: Path, tmp_path: Path) -> None:
    import shutil

    from tuvl.core.config import use_project
    from tuvl_insight.spec.tasks import status_report

    copy = tmp_path / "demo"
    shutil.copytree(project, copy)
    use_project(str(copy))
    workflow = copy / "workflows" / "triage_ticket.yaml"
    workflow.write_text(workflow.read_text().replace("expires: 4h", "expires: 8h"))
    tasks = {t["id"]: t for t in (await status_report(copy, run_tests=False))["plans"][0]["tasks"]}
    assert tasks["T4"]["status"] == "in_progress"  # the review step contradicts the spec
    assert any("expires 8h, spec says 4h" in r for r in tasks["T4"]["reasons"])
    assert not any(
        t["blocked"] and "blocking finding" in " ".join(t["reasons"]) for t in tasks.values()
    )

    spec = copy / "specs" / "triage-ticket.md"
    spec.write_text(spec.read_text().replace("   - expired → `store`\n", ""))
    tasks = {t["id"]: t for t in (await status_report(copy, run_tests=False))["plans"][0]["tasks"]}
    assert all(t["blocked"] for t in tasks.values())
    assert "the spec has 1 blocking finding(s) — tuvl lint spec" in tasks["T1"]["reasons"]


def test_boolean_defaults_match_their_yaml_value() -> None:
    from tuvl_insight.spec.verify import _same_default

    assert _same_default("false", False) and _same_default("1", "1") and _same_default("0", 0)
    assert not _same_default("true", False)


def _spec_and_workflow(project: Path, spec_text: str, edit=None, models_edit=None):
    raw = yaml.safe_load((project / "workflows" / "triage_ticket.yaml").read_text())
    if edit:
        edit(raw["spec"])
    defs = model_definitions(project)
    if models_edit:
        models_edit(defs)
    spec = parse_text(spec_text, path="specs/triage-ticket.md")
    return spec, verify_spec(
        spec, spec_text, {"triage_ticket": WorkflowDocument.model_validate(raw)}, defs
    )


def test_a_line_that_reads_as_inline_code_does_not_hide_spec_lines(project: Path) -> None:
    from tuvl_insight.spec.check import check_spec
    from tuvl_insight.spec.grammar import parse_structure

    text = (project / "specs" / "triage-ticket.md").read_text()
    old = "  `customer_email` (string; required; secure),\n"
    assert old in text
    hidden = text.replace(
        old, "  ``` `contact:` the address,\n" + old + "  ``` `classification:`\n"
    )

    def drop_secure(defs: dict) -> None:
        for f in defs["Ticket"]["fields"]:
            if f["name"] == "customer_email":
                f["secure"] = False

    assert "customer_email" in parse_structure(hidden).data["Ticket"].fields
    _, result = _spec_and_workflow(project, hidden, models_edit=drop_secure)
    assert any(f.code == "R006" and "secure" in f.message for f in result.errors)

    fenced = text.replace(old, "```\n" + old + "```\n")
    spec = parse_text(fenced, path="specs/triage-ticket.md")
    assert any(
        f.code == "S001" and "code block in #Data" in f.message
        for f in check_spec(spec, fenced).errors
    )


def test_a_decide_steps_fall_through_is_compared(project: Path) -> None:
    text = (project / "specs" / "triage-ticket.md").read_text()
    step = text[text.index("2. `prioritise`") : text.index("3. `review`")]
    spec_text = text.replace(
        step,
        "2. `prioritise` — decide rules · in `category`, `urgency` · out `route` (enum[urgent, normal])\n"
        "   - `urgency == 'high'` → urgent\n   - otherwise → urgent\n"
        "   - urgent → `review`\n   - normal → `store`\n",
    )

    def to_decide(then: str):
        def edit(spec: dict) -> None:
            agent = _agent(spec, "prioritise")
            agent.pop("code")
            agent.pop("effect", None)
            agent["engine"] = "decide"
            agent["outputs"] = {"route": "enum[urgent, normal]"}
            agent["decide"] = {
                "rules": [
                    {"when": "urgency == 'high'", "then": "urgent"},
                    {"when": "true", "then": then},
                ]
            }

        return edit

    _, differs = _spec_and_workflow(project, spec_text, to_decide("normal"))
    assert any(f.code == "R007" and "rules differ" in f.message for f in differs.errors)
    _, same = _spec_and_workflow(project, spec_text, to_decide("urgent"))
    assert not [f for f in same.errors if f.code == "R007"]


@pytest.mark.parametrize(
    ("spec_trigger", "edit", "expected"),
    [
        (
            "Trigger: schedule 0 * * * *",
            lambda s: s["trigger"].update(schedule="0 * * * *"),
            "http trigger the spec doesn't declare",
        ),
        (
            "Trigger: POST /api/tickets/triage · signed-in",
            lambda s: s["trigger"].update(schedule="0 * * * *"),
            "runs on schedule '0 * * * *'",
        ),
        (
            "Trigger: POST /api/tickets/triage · signed-in",
            lambda s: s["trigger"].update(mcp={"enabled": True}),
            "is an MCP tool",
        ),
        (
            "Trigger: POST /api/tickets/triage · signed-in · mcp",
            None,
            "the spec says `mcp`",
        ),
        (
            "Trigger: POST /api/tickets/triage",
            lambda s: s["trigger"]["http"].update(public=True),
            "the trigger is public",
        ),
    ],
)
def test_every_trigger_the_spec_does_not_declare_is_reported(
    project: Path, spec_trigger: str, edit, expected: str
) -> None:
    text = (project / "specs" / "triage-ticket.md").read_text()
    changed = text.replace("Trigger: POST /api/tickets/triage · signed-in", spec_trigger)
    assert changed != text or spec_trigger in text
    _, result = _spec_and_workflow(project, changed, edit)
    assert any(f.code == "R001" and expected in f.message for f in result.errors), [
        f.message for f in result.findings
    ]


def test_the_spec_declares_an_mcp_trigger(project: Path) -> None:
    text = (project / "specs" / "triage-ticket.md").read_text()
    changed = text.replace(
        "Trigger: POST /api/tickets/triage · signed-in",
        "Trigger: POST /api/tickets/triage · signed-in · mcp",
    )
    _, result = _spec_and_workflow(
        project, changed, lambda s: s["trigger"].update(mcp={"enabled": True})
    )
    assert not result.errors, [f.message for f in result.errors]
