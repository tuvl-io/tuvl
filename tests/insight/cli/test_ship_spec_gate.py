"""The spec gate of ``tuvl ship``: an approved spec ships only when what it describes is built.

Each gate runs in its own interpreter on a fresh sample project (the gate loads the project into the
process-wide registries).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

TUVL = str(Path(sys.executable).with_name("tuvl"))
ENV = {"PYTHONDONTWRITEBYTECODE": "1", "NO_COLOR": "1", "TUVL_DEV_MODE": "true"}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    path = tmp_path / "demo"
    done = subprocess.run(
        [TUVL, "init", str(path), "--sample", "-y"],
        env={**os.environ, **ENV},
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return path


def probe(code: str, *args: object) -> Any:
    done = subprocess.run(
        [sys.executable, "-c", code, *map(str, args)],
        env={**os.environ, **ENV},
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


PRELUDE = """
import json, shutil, sys, yaml
from pathlib import Path
from tuvl_insight.spec import lifecycle
from tuvl_insight.shipgate import spec_gate
project = Path(sys.argv[1])
spec = project / "specs/triage-ticket.md"
def gate(allow_incomplete=False):
    return spec_gate(project, allow_incomplete=allow_incomplete)
"""


def test_the_approved_sample_passes_and_the_unapproved_one_is_a_warning(project: Path) -> None:
    result = probe(
        PRELUDE
        + """
before = gate()
spec.write_text(lifecycle.approve(spec.read_text(), by="someone"))
after = gate()
print(json.dumps({"before": [before.errors, before.warnings], "after": after.errors}))
""",
        project,
    )
    assert result["before"][0] == []
    assert any("not under approval" in w for w in result["before"][1])
    assert result["after"] == []


def test_the_gate_fails_with_nothing_of_the_approved_spec_built(project: Path) -> None:
    result = probe(
        PRELUDE
        + """
spec.write_text(lifecycle.approve(spec.read_text(), by="someone"))
for gone in ("workflows/triage_ticket.yaml", "models/ticket.yaml", "agents/prioritise_ticket.py"):
    (project / gone).unlink()
shutil.rmtree(project / "tests")
plan = project / "specs/triage-ticket.tasks.yaml"
raw = yaml.safe_load(plan.read_text())
for task in raw["spec"]["tasks"]:
    task["obsolete"] = True
plan.write_text(yaml.safe_dump(raw))
closed = gate()
plan.unlink()
no_list = gate()
print(json.dumps({"closed": closed.errors, "no_list": no_list.errors}))
""",
        project,
    )
    closed = "\n".join(result["closed"])
    assert "R001" in closed and "no workflow `triage_ticket`" in closed
    assert "R006" in closed and "task(s) not done" in closed
    no_list = "\n".join(result["no_list"])
    assert "P003" in no_list and "no task list yet" in no_list


def test_an_extra_workflow_or_agent_fails_an_approved_spec(project: Path) -> None:
    result = probe(
        PRELUDE
        + """
spec.write_text(lifecycle.approve(spec.read_text(), by="someone"))
source = project / "workflows/triage_ticket.yaml"
raw = yaml.safe_load(source.read_text())
raw["metadata"]["name"] = "unlisted"
(project / "workflows/unlisted.yaml").write_text(yaml.safe_dump(raw))
extra = gate(allow_incomplete=True)
(project / "workflows/unlisted.yaml").unlink()
raw = yaml.safe_load(source.read_text())
store = next(a for a in raw["spec"]["agents"] if a["id"] == "store")
raw["spec"]["agents"].append({**store, "id": "store_again"})
source.write_text(yaml.safe_dump(raw))
agent = gate(allow_incomplete=True)
print(json.dumps({"extra": extra.errors, "agent": agent.errors}))
""",
        project,
    )
    assert any("workflow unlisted is in no spec" in e for e in result["extra"])
    assert any("R002" in e and "`store_again`" in e for e in result["agent"])


def test_a_spec_once_approved_cannot_leave_approval_by_losing_its_status_line(
    project: Path,
) -> None:
    result = probe(
        PRELUDE
        + """
from tuvl_insight import audit
spec.write_text(lifecycle.with_front(spec.read_text(), {"status": "draft"}))
draft = gate(allow_incomplete=True)
spec.write_text(lifecycle.approve(spec.read_text(), by="someone"))
spec.write_text(lifecycle.with_front(spec.read_text(), {}, remove=("status",)))
keys_left = gate(allow_incomplete=True)
spec.write_text(lifecycle.with_front(
    spec.read_text(), {}, remove=("approved_by", "approved_at", "approved_hash")))
bare = gate(allow_incomplete=True)
audit.append(project, "spec.approved", command="approve spec", entities=["specs/triage-ticket.md"])
in_ledger = gate(allow_incomplete=True)
print(json.dumps({"draft": draft.errors, "keys_left": keys_left.errors,
                  "bare": [bare.errors, bare.warnings], "in_ledger": in_ledger.errors}))
""",
        project,
    )
    assert any("it must be approved before it ships" in e for e in result["draft"])
    assert any("has no `status:` now" in e for e in result["keys_left"])
    assert result["bare"][0] == [] and any("not under approval" in w for w in result["bare"][1])
    assert any("has no `status:` now" in e for e in result["in_ledger"])


def test_moving_an_approved_specs_examples_to_another_workflow_needs_a_new_approval(
    project: Path,
) -> None:
    result = probe(
        PRELUDE
        + """
spec.write_text(lifecycle.approve(spec.read_text(), by="someone"))
spec.write_text(lifecycle.with_front(spec.read_text(), {"workflow": "another_workflow"}))
state = lifecycle.state_of(spec.read_text())
print(json.dumps({"stale": state.stale, "effective": state.effective,
                  "gate": gate(allow_incomplete=True).errors}))
""",
        project,
    )
    assert result["stale"] is True and result["effective"] == "draft"
    assert any("changed since" in e for e in result["gate"])


def test_an_approval_recorded_before_2_2_is_refused_until_approved_again(project: Path) -> None:
    result = probe(
        PRELUDE
        + """
text = spec.read_text()
spec.write_text(lifecycle.with_front(text, {
    "status": "approved", "approved_by": "someone", "approved_hash": lifecycle.body_hash(text)}))
old = gate()
spec.write_text(lifecycle.approve(spec.read_text(), by="someone"))
print(json.dumps({"old": old.errors, "renewed": gate().errors}))
""",
        project,
    )
    assert any("before tuvl 2.2.0" in e for e in result["old"])
    assert result["renewed"] == []
