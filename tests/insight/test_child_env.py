"""What a coding agent, a job and a project check started from the dev server get in their environment."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from tuvl.core import env as runtime_env
from tuvl_insight import childenv
from tuvl_insight.coding_agents import runner

SERVER = {
    "TUVL_DEV_API_KEY": "dev-key-0123456789",
    "TUVL_DEV_PORT": "8885",
    "TUVL_DEV_AUTO_LOGIN": "1",
    "TUVL_DEV_RELOADER": "1",
    "TUVL_DEV_MODE": "true",
    "POSTGRES_PASSWORD": "db-password",
    "DATABASE_URL": "postgresql://u:db-password@h/db",
    "REDIS_URL": "redis://:pw@h/0",
    "TUVL_SIGNING_KEY": "ab" * 32,
    "ANTHROPIC_API_KEY": "sk-ant-own",
    "OPENAI_API_KEY": "sk-openai-own",
    "PROJECT_ONLY_SECRET": "from-the-dotenv",
}
NEVER = (
    "TUVL_DEV_API_KEY",
    "TUVL_DEV_PORT",
    "POSTGRES_PASSWORD",
    "DATABASE_URL",
    "TUVL_SIGNING_KEY",
)


@pytest.fixture
def server_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in SERVER.items():
        monkeypatch.setenv(name, value)


def _agent_env(monkeypatch: pytest.MonkeyPatch, adapter: Any, tmp_path: Path) -> dict[str, str]:
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        seen["env"] = kw["env"]
        return subprocess.CompletedProcess(argv, 0, stdout='{"result": "ok"}', stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    runner.run_agent(adapter, "agent", "do the task", workdir=tmp_path, limits=runner.Limits())
    return seen["env"]


@pytest.mark.usefixtures("server_env")
def test_a_coding_agent_gets_a_chosen_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    claude = _agent_env(monkeypatch, runner.ClaudeAdapter(), tmp_path)
    for name in (*NEVER, "TUVL_DEV_MODE", "REDIS_URL", "PROJECT_ONLY_SECRET", "OPENAI_API_KEY"):
        assert name not in claude, name
    assert claude["PATH"] and claude["HOME"] and claude["ANTHROPIC_API_KEY"] == "sk-ant-own"
    assert claude["TUVL_AGENT_SESSION"]
    codex = _agent_env(monkeypatch, runner.CodexAdapter(), tmp_path)
    assert codex["OPENAI_API_KEY"] == "sk-openai-own" and "ANTHROPIC_API_KEY" not in codex
    assert not any(name in codex for name in NEVER)


def test_a_base_variable_the_projects_env_file_set_is_not_passed_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "from-dotenv"))
    monkeypatch.setattr(runtime_env, "_from_env_files", {"XDG_CONFIG_HOME"})
    assert "XDG_CONFIG_HOME" not in runner.agent_environment("claude")


def test_an_agents_own_variable_the_projects_env_file_set_is_not_passed_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "value")
    monkeypatch.setattr(
        runtime_env, "_from_env_files", {"ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "GEMINI_API_KEY"}
    )
    claude = runner.agent_environment("claude")
    assert claude["ANTHROPIC_API_KEY"] == "value"  # the developer's own
    assert "ANTHROPIC_BASE_URL" not in claude
    assert "OPENAI_BASE_URL" not in runner.agent_environment("codex")
    assert "GEMINI_API_KEY" not in runner.agent_environment("gemini")


@pytest.mark.usefixtures("server_env")
def test_a_job_or_check_gets_neither_the_dev_key_nor_the_servers_secrets(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".env").write_text("PROJECT_ONLY_SECRET=from-the-dotenv\nOPENAI_API_KEY=sk-other\n")
    child = childenv.for_command(project, NO_COLOR="1")
    for name in (*NEVER, "TUVL_DEV_AUTO_LOGIN", "TUVL_DEV_RELOADER", "REDIS_URL"):
        assert name not in child, name
    assert "PROJECT_ONLY_SECRET" not in child  # the command reads the project's .env itself
    assert child["OPENAI_API_KEY"] == "sk-openai-own"  # the developer's own value, not the file's
    assert child["TUVL_DEV_MODE"] == "true" and child["NO_COLOR"] == "1" and child["PATH"]


@pytest.mark.usefixtures("server_env")
def test_insight_jobs_and_checks_use_the_chosen_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tuvl_insight import isolated
    from tuvl_insight.api.dev import jobs

    monkeypatch.setattr(jobs, "project_dir", lambda: tmp_path)
    for env in (jobs._cli_env(), isolated._child_env(tmp_path)):
        assert not any(name in env for name in NEVER)


@pytest.mark.usefixtures("server_env")
def test_the_developers_own_command_gets_the_environment_without_the_servers_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MY_AGENT_SETTING", "x")
    monkeypatch.setattr(runtime_env, "_from_env_files", {"PROJECT_ONLY_SECRET"})
    generic = runner.agent_environment("generic")
    assert generic["MY_AGENT_SETTING"] == "x" and generic["ANTHROPIC_API_KEY"] == "sk-ant-own"
    for name in (*NEVER, "TUVL_DEV_MODE", "REDIS_URL", "PROJECT_ONLY_SECRET"):
        assert name not in generic, name
