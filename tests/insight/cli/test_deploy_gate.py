import json
import shlex
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from tuvl.contract import presence

pytestmark = pytest.mark.requires_insight

approvals = pytest.importorskip("tuvl_insight.approvals")
deploy = pytest.importorskip("tuvl_insight.cli.commands.deploy")

TARGET = "https://cloud.example"


def _archive(tmp_path: Path) -> Path:
    path = tmp_path / "app.tar.gz"
    path.write_bytes(b"archive bytes")
    return path


def _gate(project: Path, archive: Path) -> None:
    deploy._gate(
        project,
        action="deploy",
        digest=approvals.digest_file(archive),
        target=TARGET,
        what="app",
        keep=archive.read_bytes(),
    )


def test_person_at_terminal_deploys_directly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(presence, "interactive", lambda: True)
    _gate(tmp_path, _archive(tmp_path))
    assert not (tmp_path / deploy.KEEP_DIR).exists()


def test_ci_deploys_directly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(presence, "interactive", lambda: False)
    monkeypatch.setenv("CI", "true")
    _gate(tmp_path, _archive(tmp_path))


def test_agent_waits_then_deploys_once_after_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _archive(tmp_path)
    code = approvals.short(approvals.digest_file(archive))
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CI", "true")  # an agent never counts as CI
    with pytest.raises(typer.Exit) as stop:
        _gate(tmp_path, archive)
    assert stop.value.exit_code == deploy.WAITING
    kept = tmp_path / deploy.KEEP_DIR / f"{code}.tar.gz"
    assert kept.read_bytes() == archive.read_bytes()
    waiting = json.loads((tmp_path / deploy.KEEP_DIR / f"{code}.json").read_text())
    assert waiting["target"] == TARGET

    app = typer.Typer()
    app.command()(deploy.approve_cmd)
    refused = CliRunner().invoke(app, [code, "-d", str(tmp_path)])
    assert refused.exit_code == 1 and "own terminal" in refused.output

    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.setattr(presence, "interactive", lambda: True)
    monkeypatch.setattr("tuvl_insight.cli.commands.spec._who", lambda _p: "Pat <pat@example.com>")
    approved = CliRunner().invoke(app, [code, "-d", str(tmp_path)], input="y\n")
    assert approved.exit_code == 0, approved.output

    monkeypatch.setenv("CLAUDECODE", "1")
    _gate(tmp_path, kept)  # approved: passes, and uses the approval up
    with pytest.raises(typer.Exit):
        _gate(tmp_path, kept)


def test_approval_matches_only_its_digest_target_and_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    approvals.record(tmp_path, "deploy", "a" * 64, TARGET, by="Pat")
    assert approvals.find(tmp_path, "deploy", "b" * 64, TARGET) is None
    assert approvals.find(tmp_path, "deploy", "a" * 64, "https://other") is None
    assert approvals.find(tmp_path, "deploy", "a" * 64, TARGET) is not None
    monkeypatch.setattr(approvals.time, "time", lambda: 10**12)
    assert approvals.find(tmp_path, "deploy", "a" * 64, TARGET) is None


def test_approve_spec_refuses_an_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tuvl_insight.cli.commands import spec

    monkeypatch.setenv("TUVL_AGENT_SESSION", "abc")
    app = typer.Typer()
    app.command()(spec.approve_cmd)
    result = CliRunner().invoke(app, ["S1", "-d", str(tmp_path)])
    assert result.exit_code == 1
    assert "own terminal" in result.output


def test_approve_spec_refuses_without_a_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl_insight.cli.commands import spec

    monkeypatch.setattr(presence, "interactive", lambda: False)  # no agent marker, no terminal
    app = typer.Typer()
    app.command()(spec.approve_cmd)
    result = CliRunner().invoke(app, ["S1", "-d", str(tmp_path)])
    assert result.exit_code == 1
    assert "person at a terminal" in result.output


def _events(project: Path, kind: str) -> list[dict]:
    from tuvl_insight import audit

    return [e for e in audit.read_events(project) if e["kind"] == kind]


def test_an_agent_deploys_directly_when_its_person_allowed_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(
        "tuvl_insight.cli.commands.spec._identity", lambda _p: "Pat <pat@example.com>"
    )
    archive = _archive(tmp_path)
    with pytest.raises(typer.Exit):
        _gate(tmp_path, archive)

    monkeypatch.setenv("TUVL_AGENT_APPROVALS", "deploy")
    _gate(tmp_path, archive)
    approved = _events(tmp_path, "action.approved")[-1]
    assert approved["detail"] == "Pat <pat@example.com> (by Claude Code)"
    assert approved["refs"]["agent"] == "Claude Code"
    assert approved["refs"]["delegated_by"] == "TUVL_AGENT_APPROVALS"
    assert _events(tmp_path, "action.consumed")
    assert approvals.find(tmp_path, "deploy", approvals.digest_file(archive), TARGET) is None


def test_the_project_setting_lets_a_process_without_a_terminal_deploy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl_insight.coding_agents import Settings, write_settings

    monkeypatch.setattr(presence, "interactive", lambda: False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    archive = _archive(tmp_path)
    with pytest.raises(typer.Exit):
        _gate(tmp_path, archive)
    write_settings(tmp_path, Settings("SK", "none", agent_approvals=("deploy",)))
    _gate(tmp_path, archive)
    refs = _events(tmp_path, "action.approved")[-1]["refs"]
    assert (
        refs["agent"] == "a process with no terminal" and refs["delegated_by"] == ".tuvl/agent.yaml"
    )


@pytest.mark.parametrize(
    ("allowed", "marker"),
    [("spec", "CLAUDECODE"), ("all", "TUVL_AGENT_SESSION")],
)
def test_a_deploy_still_waits_unless_it_was_named_for_this_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allowed: str, marker: str
) -> None:
    monkeypatch.setenv(marker, "1")
    monkeypatch.setenv("TUVL_AGENT_APPROVALS", allowed)
    with pytest.raises(typer.Exit) as stop:
        _gate(tmp_path, _archive(tmp_path))
    assert stop.value.exit_code == deploy.WAITING
    assert not _events(tmp_path, "action.approved")


def test_a_delegated_agent_approves_a_waiting_deploy_without_a_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(
        "tuvl_insight.cli.commands.spec._identity", lambda _p: "Pat <pat@example.com>"
    )
    monkeypatch.setattr("tuvl_insight.cli.commands.spec._who", lambda _p: "Pat <pat@example.com>")
    archive = _archive(tmp_path)
    code = approvals.short(approvals.digest_file(archive))
    with pytest.raises(typer.Exit):
        _gate(tmp_path, archive)

    app = typer.Typer()
    app.command()(deploy.approve_cmd)
    assert CliRunner().invoke(app, [code, "-d", str(tmp_path)]).exit_code == 1
    monkeypatch.setenv("TUVL_AGENT_APPROVALS", "deploy")
    approved = CliRunner().invoke(app, [code, "-d", str(tmp_path)])
    assert approved.exit_code == 0, approved.output
    event = _events(tmp_path, "action.approved")[-1]
    assert event["detail"] == "Pat <pat@example.com> (by Claude Code)"
    assert event["refs"]["delegated_by"] == "TUVL_AGENT_APPROVALS"


def test_the_printed_commands_name_the_cloud_and_are_quoted_for_a_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, ui = tmp_path / "my proj", tmp_path / "web ui"
    project.mkdir()
    ui.mkdir()
    printed: list[str] = []
    monkeypatch.setattr(
        deploy.console, "print", lambda panel, **kw: printed.extend(panel.renderable.splitlines())
    )
    monkeypatch.setenv("CLAUDECODE", "1")
    archive = _archive(tmp_path)
    with pytest.raises(typer.Exit):
        deploy._gate(
            project,
            action="deploy",
            digest=approvals.digest_file(archive),
            target=TARGET,
            what="app",
            keep=archive.read_bytes(),
            ui_dir=ui,
            options=("--plan", "hobby", "--admin-email", "o'neil@acme.example"),
        )
    code = approvals.short(approvals.digest_file(archive))
    commands = [
        shlex.split(line.split("[bold]")[1].split("[/bold]")[0])
        for line in printed
        if "[bold]tuvl " in line
    ]
    kept = project.resolve() / deploy.KEEP_DIR / f"{code}.tar.gz"
    assert commands == [
        ["tuvl", "approve", "deploy", code, "-d", str(project.resolve())],
        ["tuvl", "deploy", "-d", str(project.resolve()), "--archive", str(kept), "--url", TARGET]
        + ["--ui", str(ui.resolve()), "--plan", "hobby", "--admin-email", "o'neil@acme.example"],
    ]
