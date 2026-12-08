"""The ledger's head is kept outside the project; an approval counts only where the chain reaches it."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tuvl.core import env
from tuvl_insight import approvals, audit
from tuvl_insight.audit import ledger

WHO = {"initials": "AB", "git": "A B <ab@example.com>"}
DIGEST = "d" * 64


def _month(project: Path) -> Path:
    return sorted(ledger.files(project))[-1]


def test_the_head_is_kept_in_the_user_folder_and_follows_every_append(tmp_path: Path) -> None:
    project = tmp_path / "p"
    audit.append(project, "init.completed", command="init", who=WHO)
    audit.append(project, "init.completed", command="init", who=WHO)
    head = ledger.recorded_head(project)
    last = _month(project).read_text().splitlines()[-1]
    assert head is not None and head["count"] == 2
    assert head["digest"] == ledger._digest(last)
    assert not ledger.head_path(project).is_relative_to(project)
    assert audit.verify(project).ok


def test_a_line_added_by_hand_is_not_an_approval(tmp_path: Path) -> None:
    project = tmp_path
    audit.append(project, "init.completed", command="init", who=WHO)
    forged = {
        "id": "7ZZZZZZZZZZZZZZZZZZZZZZZZZ",
        "ts": "2026-12-07T00:00:00.000Z",
        "actor": WHO,
        "command": "approve deploy",
        "kind": "action.approved",
        "entities": [DIGEST[:12]],
        "result": "ok",
        "detail": "A B",
        "refs": {
            "action": "deploy",
            "digest": DIGEST,
            "target": "prod",
            "expires": time.time() + 600,
        },
        "prev": ledger._digest(_month(project).read_text().splitlines()[-1]),
    }
    with _month(project).open("a") as fh:  # even with a correct `prev`
        fh.write(json.dumps(forged) + "\n")
    assert not audit.verify(project).ok
    assert approvals.find(project, "deploy", DIGEST, "prod") is None


def test_a_used_approval_is_not_usable_again_after_the_tail_is_cut(tmp_path: Path) -> None:
    project = tmp_path
    audit.append(project, "init.completed", command="init", who=WHO)
    approval = approvals.record(project, "deploy", DIGEST, "prod", by="A B")
    kept = _month(project).read_text()
    assert approvals.find(project, "deploy", DIGEST, "prod") is not None
    approvals.consume(project, approval)
    assert approvals.find(project, "deploy", DIGEST, "prod") is None
    _month(project).write_text(kept)
    checked = audit.verify(project)
    assert not checked.ok and "does not end where it last ended" in checked.problem
    assert approvals.find(project, "deploy", DIGEST, "prod") is None
    audit.append(
        project, "init.completed", command="init", who=WHO
    )  # appending does not launder the cut
    assert not audit.verify(project).ok


def test_a_rewritten_chain_does_not_verify(tmp_path: Path) -> None:
    project = tmp_path
    audit.append(project, "init.completed", command="init", who=WHO)
    approvals.record(project, "deploy", DIGEST, "prod", by="A B")
    head = ledger.recorded_head(project)
    for path in ledger.files(project):
        path.unlink()
    audit.append(project, "init.completed", command="init", who=WHO)  # a fresh, valid chain
    assert ledger.recorded_head(project) == head
    assert not audit.verify(project).ok


def test_an_existing_ledger_without_a_head_is_adopted_on_the_next_append(tmp_path: Path) -> None:
    project = tmp_path
    audit.append(project, "init.completed", command="init", who=WHO)
    audit.append(project, "init.completed", command="init", who=WHO)
    ledger.head_path(project).unlink()  # a ledger written before heads were kept
    assert audit.verify(project).ok
    assert approvals.find(project, "deploy", DIGEST, "prod") is None  # no head: no approval counts
    approvals.record(project, "deploy", DIGEST, "prod", by="A B")
    assert ledger.recorded_head(project)["count"] == 3  # type: ignore[index]
    assert approvals.find(project, "deploy", DIGEST, "prod") is not None


def test_the_projects_env_file_does_not_move_the_user_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real"
    monkeypatch.setenv("TUVL_HOME", str(real))
    monkeypatch.setattr(env, "_from_env_files", {"TUVL_HOME", "XDG_CONFIG_HOME"})
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "from-dotenv"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert ledger.user_config_dir() == tmp_path / "home" / ".config" / "tuvl"
    monkeypatch.setattr(env, "_from_env_files", set())
    assert ledger.user_config_dir() == real
