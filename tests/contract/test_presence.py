import pytest

from tuvl.contract import presence


def test_agent_marker() -> None:
    assert presence.agent_marker({}) is None
    assert presence.agent_marker({"CLAUDECODE": "1"}) == "Claude Code"
    assert presence.agent_marker({"TUVL_AGENT_SESSION": "abc"}) == "a coding agent launched by tuvl"
    assert presence.agent_marker({"CLAUDECODE": "0"}) is None
    assert presence.agent_marker({"GEMINI_CLI": "1"}) == "Gemini CLI"


def test_in_ci() -> None:
    assert presence.in_ci({"CI": "true"})
    assert presence.in_ci({"GITHUB_ACTIONS": "true"})
    assert not presence.in_ci({})


def test_confirm_refuses_an_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(presence, "interactive", lambda: True)
    with pytest.raises(presence.PersonRequiredError, match="Claude Code"):
        presence.confirm("x", "123", "tuvl x", ask=lambda _: "123")


def test_confirm_needs_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(presence, "interactive", lambda: False)
    with pytest.raises(presence.PersonRequiredError, match="terminal"):
        presence.confirm("x", "123", "tuvl x", ask=lambda _: "123")


def test_confirm_checks_the_typed_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(presence, "interactive", lambda: True)
    presence.confirm("x", "123", "tuvl x", ask=lambda _: "123")
    with pytest.raises(presence.PersonRequiredError, match="did not match"):
        presence.confirm("x", "123", "tuvl x", ask=lambda _: "124")


def test_parse_gates() -> None:
    assert presence.parse_gates("spec") == {"spec"}
    assert presence.parse_gates(" Spec, deploy ") == {"spec", "deploy"}
    assert presence.parse_gates(["deploy"]) == {"deploy"}
    assert presence.parse_gates("all") == {"spec", "deploy"}
    assert presence.parse_gates("") == frozenset()
    assert presence.parse_gates("specs") == frozenset()
    assert presence.unknown_gates("spec, specs, all") == ["specs"]


def test_the_environment_hands_over_only_the_gates_it_names() -> None:
    assert presence.env_allows("spec", {"TUVL_AGENT_APPROVALS": "spec"})
    assert not presence.env_allows("deploy", {"TUVL_AGENT_APPROVALS": "spec"})
    assert presence.env_allows("deploy", {"TUVL_AGENT_APPROVALS": "all"})
    assert not presence.env_allows("spec", {})


def test_an_agent_tuvl_launched_never_gets_a_gate() -> None:
    env = {"TUVL_AGENT_APPROVALS": "all", "TUVL_AGENT_SESSION": "abc"}
    assert presence.started_by_tuvl(env)
    assert not presence.env_allows("spec", env)
    assert not presence.started_by_tuvl({"TUVL_AGENT_SESSION": "0"})


def test_a_delegated_gate_passes_an_agent_and_a_process_without_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(presence.PersonRequiredError):
        presence.require_person("x", "tuvl x")
    presence.require_person("x", "tuvl x", delegated_by="TUVL_AGENT_APPROVALS")
    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.setattr(presence, "interactive", lambda: False)
    with pytest.raises(presence.PersonRequiredError):
        presence.require_person("x", "tuvl x")
    presence.require_person("x", "tuvl x", delegated_by="TUVL_AGENT_APPROVALS")


def test_acting_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    assert presence.acting_agent({}) is None
    assert presence.acting_agent({"CLAUDECODE": "1"}) == "Claude Code"
    monkeypatch.setattr(presence, "interactive", lambda: False)
    assert presence.acting_agent({}) == "a process with no terminal"
