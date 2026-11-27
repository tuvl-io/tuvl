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
