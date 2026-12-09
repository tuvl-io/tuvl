import pytest

from tuvl.contract import presence
from tuvl_insight.coding_agents import (
    Settings,
    delegated_by,
    grant_consent,
    read_settings,
    write_settings,
)


def test_round_trip(tmp_path) -> None:
    assert read_settings(tmp_path) is None
    path = write_settings(tmp_path, Settings("SK", "claude"))
    assert path == tmp_path / ".tuvl" / "agent.yaml"
    assert read_settings(tmp_path) == Settings("SK", "claude")


def test_a_broken_file_reads_as_absent(tmp_path) -> None:
    (tmp_path / ".tuvl").mkdir()
    (tmp_path / ".tuvl" / "agent.yaml").write_text("agent: [")
    assert read_settings(tmp_path) is None


def test_the_gates_a_person_handed_over_are_kept(tmp_path) -> None:
    write_settings(tmp_path, Settings("SK", "claude", agent_approvals=("spec", "deploy")))
    assert read_settings(tmp_path) == Settings("SK", "claude", agent_approvals=("spec", "deploy"))
    grant_consent(tmp_path, now="2026-12-09T10:00:00Z")
    kept = read_settings(tmp_path)
    assert kept is not None and kept.agent_approvals == ("spec", "deploy")
    assert kept.consent == "2026-12-09T10:00:00Z"


def test_a_single_name_reads_as_a_list(tmp_path) -> None:
    (tmp_path / ".tuvl").mkdir()
    (tmp_path / ".tuvl" / "agent.yaml").write_text("agent: none\nagent_approvals: spec\n")
    settings = read_settings(tmp_path)
    assert settings is not None and settings.agent_approvals == ("spec",)


def test_delegated_by_names_where_the_person_allowed_it(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert delegated_by(tmp_path, "spec") is None
    write_settings(tmp_path, Settings("SK", "none", agent_approvals=("spec",)))
    assert delegated_by(tmp_path, "spec") == ".tuvl/agent.yaml"
    assert delegated_by(tmp_path, "deploy") is None
    monkeypatch.setenv("TUVL_AGENT_APPROVALS", "deploy")
    assert delegated_by(tmp_path, "deploy") == "TUVL_AGENT_APPROVALS"


def test_nothing_is_delegated_to_an_agent_tuvl_started(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_settings(tmp_path, Settings("SK", "none", agent_approvals=("all",)))
    monkeypatch.setenv("TUVL_AGENT_APPROVALS", "all")
    assert delegated_by(tmp_path, "spec") == "TUVL_AGENT_APPROVALS"
    monkeypatch.setenv(presence.SESSION_ENV, "abc")
    assert delegated_by(tmp_path, "spec") is None
