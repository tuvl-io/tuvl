"""`tuvl init` — interactive project scaffolding."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from tuvl.cli import app

runner = CliRunner()

# Decline both the postgres and LLM setup prompts.
_DECLINE_ALL = "n\nn\nn\n\n"  # postgres, LLM, laya; then the initials default


def test_init_minimal_scaffold_when_declining_pg_and_llm(tmp_path: Path) -> None:
    target = tmp_path / "myapp"
    res = runner.invoke(app, ["init", str(target)], input=_DECLINE_ALL)
    assert res.exit_code == 0, res.output

    for subdir in (
        "models",
        "workflows",
        "datasources",
        "llms",
        "agents",
        "federation",
        "idea",
        "specs",
        "artifacts",
    ):
        assert (target / subdir).is_dir()

    assert (target / ".env").exists()
    assert (target / ".env.example").exists()
    assert ".env" in (target / ".gitignore").read_text().splitlines()
    assert (target / "pyproject.toml").exists()
    assert (target / "README.md").exists()
    assert (target / "AGENTS.md").exists()  # --no-ai-skills not passed

    system_yaml = yaml.safe_load((target / ".tuvl" / "system.yaml").read_text())
    assert system_yaml["spec"]["deployment_mode"] == "single_tenant"

    # No postgres/LLM configured -> no datasource or llm YAML written.
    assert not (target / "datasources" / "postgres.yaml").exists()
    assert not (target / "llms" / "default.yaml").exists()

    # No sample files without --sample.
    assert not (target / "workflows" / "triage_ticket.yaml").exists()


def test_init_no_ai_skills_skips_agents_scaffold(tmp_path: Path) -> None:
    target = tmp_path / "myapp"
    res = runner.invoke(app, ["init", str(target), "--no-ai-skills"], input=_DECLINE_ALL)
    assert res.exit_code == 0, res.output
    assert not (target / "AGENTS.md").exists()
    assert not (target / ".agents").exists()


def test_init_sample_writes_a_2_0_project(tmp_path: Path) -> None:
    target = tmp_path / "myapp"
    res = runner.invoke(app, ["init", str(target), "--sample"], input=_DECLINE_ALL)
    assert res.exit_code == 0, res.output

    workflow = yaml.safe_load((target / "workflows" / "triage_ticket.yaml").read_text())
    assert workflow["version"] == "tuvl/v2"
    assert {a["engine"] for a in workflow["spec"]["agents"]} == {"llm", "code", "human", "tool"}
    assert (target / "agents" / "prioritise_ticket.py").exists()
    assert (target / "models" / "ticket.yaml").exists()
    assert not (target / "nodes").exists() and not (target / "tests" / "workflows").exists()


def test_init_refuses_existing_directory(tmp_path: Path) -> None:
    target = tmp_path / "myapp"
    target.mkdir()
    res = runner.invoke(app, ["init", str(target)], input=_DECLINE_ALL)
    assert res.exit_code == 1
    assert "already exists" in res.output


def test_init_multi_tenant_requires_postgres(tmp_path: Path) -> None:
    target = tmp_path / "myapp"
    # multi_tenant forces configure_pg=True (no confirm prompt for it), so the
    # remaining input only needs to answer the 5 postgres field prompts (all
    # defaulted) followed by declining the LLM prompt.
    res = runner.invoke(app, ["init", str(target), "--multi-tenant"], input="\n\n\n\n\nn\nn\n\n")
    assert res.exit_code == 0, res.output

    system_yaml = yaml.safe_load((target / ".tuvl" / "system.yaml").read_text())
    assert system_yaml["spec"]["deployment_mode"] == "multi_tenant"
    assert (target / "datasources" / "postgres.yaml").exists()


def test_init_configures_postgres_and_llm_with_defaults(tmp_path: Path) -> None:
    target = tmp_path / "myapp"
    # pg confirm(y) -> 5 defaulted field prompts -> llm confirm(y) -> provider,
    # value, model all defaulted (ollama) -> no decision model.
    res = runner.invoke(app, ["init", str(target)], input="\n" * 12)
    assert res.exit_code == 0, res.output

    env_content = (target / ".env").read_text()
    assert "POSTGRES_HOST=localhost" in env_content
    assert "OLLAMA_BASE_URL=" in env_content

    ds = yaml.safe_load((target / "datasources" / "postgres.yaml").read_text())
    assert ds["spec"]["connection"]["host"] == "${POSTGRES_HOST:localhost}"

    agent = yaml.safe_load((target / "llms" / "default.yaml").read_text())
    assert agent["spec"]["model"] == "ollama/llama3.1"


def test_init_laya_decision_model_scaffolds_the_model_env_and_compose(tmp_path: Path) -> None:
    target = tmp_path / "decider"
    res = runner.invoke(app, ["init", str(target), "-y", "--decision-model", "laya"])
    assert res.exit_code == 0, res.output

    model = yaml.safe_load((target / "llms" / "laya.yaml").read_text())
    assert model["spec"] == {
        "type": "decision",
        "provider": "laya",
        "model": "english",
        "api_base": "${LAYA_API_BASE:http://localhost:8000}",
        "api_key": "${LAYA_API_KEY:}",
    }
    compose = yaml.safe_load((target / "compose.yaml").read_text())
    assert compose["services"]["laya"]["ports"] == ["127.0.0.1:8000:8000"]
    assert compose["services"]["laya"]["image"].endswith("-en}")
    env = (target / ".env").read_text()
    assert "LAYA_API_BASE=http://localhost:8000" in env and "LAYA_API_KEY=" in env
    assert "## Decision model: Laya" in (target / "README.md").read_text()


def test_init_asks_about_laya_and_defaults_to_no(tmp_path: Path) -> None:
    target = tmp_path / "plain"
    res = runner.invoke(app, ["init", str(target)], input=_DECLINE_ALL)
    assert res.exit_code == 0, res.output
    assert "Laya decision model" in res.output
    assert not (target / "llms" / "laya.yaml").exists()
    assert not (target / "compose.yaml").exists()


def test_init_rejects_an_unknown_decision_model(tmp_path: Path) -> None:
    res = runner.invoke(app, ["init", str(tmp_path / "x"), "-y", "--decision-model", "jev"])
    assert res.exit_code == 2 and "Unknown decision model" in res.output


def _pyproject(tmp_path, monkeypatch, version: str | None) -> str:
    import importlib.metadata

    from tuvl_insight.cli.commands.init import _write_pyproject

    if version is None:

        def missing(_name: str) -> str:
            raise importlib.metadata.PackageNotFoundError

        monkeypatch.setattr(importlib.metadata, "version", missing)
    else:
        monkeypatch.setattr(importlib.metadata, "version", lambda _name: version)
    path = tmp_path / "pyproject.toml"
    _write_pyproject(path, name="demo")
    return path.read_text()


def test_pyproject_python_range_matches_the_package(tmp_path, monkeypatch) -> None:
    text = _pyproject(tmp_path, monkeypatch, "2.0.0b6")
    assert 'requires-python = ">=3.13,<3.15"' in text


def test_a_prerelease_tuvl_is_pinned_explicitly_not_by_a_global_prerelease_flag(
    tmp_path, monkeypatch
) -> None:
    import tomllib

    beta = tomllib.loads(_pyproject(tmp_path, monkeypatch, "2.0.0b6"))
    # the flag would let every dependency go pre-release (httpx 1.0 dev, protobuf rc, wrapt dev)
    assert "prerelease" not in beta["tool"]["uv"]
    assert beta["project"]["dependencies"] == ["tuvl>=2.0.0b6"]
    # tuvl-insight is pinned by the standard extra, so it needs its own pre-release specifier
    assert beta["dependency-groups"]["dev"] == ["tuvl[standard]>=2.0.0b6", "tuvl-insight>=2.0.0b6"]
    (tmp_path / "pyproject.toml").unlink()
    stable = tomllib.loads(_pyproject(tmp_path, monkeypatch, "2.0.0"))
    assert "prerelease" not in stable["tool"]["uv"]
    assert stable["dependency-groups"]["dev"] == ["tuvl[standard]>=2.0.0"]


@pytest.fixture(autouse=True)
def _no_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    """Interactive init asks which agent to use only when one is installed; keep that out of these tests."""
    monkeypatch.setattr("tuvl_insight.coding_agents.detect", lambda *a, **k: [])


# ── the pieces init is made of ───────────────────────────────────────────────


def test_the_target_follows_the_name_and_the_project_dir(tmp_path: Path) -> None:
    from tuvl_insight.cli.commands.init import _resolve_target

    assert _resolve_target("trade", None) == (Path.cwd() / "trade").resolve()
    assert _resolve_target("trade", tmp_path) == (tmp_path / "trade").resolve()
    assert _resolve_target(".", tmp_path / "trade") == (tmp_path / "trade").resolve()


def test_options_are_refused_before_anything_is_asked(tmp_path: Path) -> None:
    import typer

    from tuvl_insight.cli.commands.init import _check_options

    ok = {"preset": None, "decision_model": None, "ci": "none", "agent": None, "initials": None}
    target = tmp_path / "new"
    assert _check_options(**ok, project_dir=target) == (None, None)
    assert _check_options(**{**ok, "initials": " ab "}, project_dir=target) == ("AB", None)
    for bad, code in (
        ({"preset": "nope"}, 2),
        ({"decision_model": "x"}, 2),
        ({"ci": "svn"}, 2),
        ({"agent": "no-such-agent"}, 2),
        ({"initials": "1x"}, 2),
    ):
        with pytest.raises(typer.Exit) as exc:
            _check_options(**{**ok, **bad}, project_dir=target)
        assert exc.value.exit_code == code, bad
    tmp_path.joinpath("there").mkdir()
    with pytest.raises(typer.Exit) as exc:
        _check_options(**ok, project_dir=tmp_path / "there")
    assert exc.value.exit_code == 1


def test_the_answers_become_the_env_file() -> None:
    from tuvl_insight.cli.commands.init import Answers, LlmAnswers, PgAnswers, _env_values

    answers = Answers(
        pg=PgAnswers("h", "1", "d", "u", "pw"),
        llm=LlmAnswers("openai", "OPENAI_API_KEY", "sk-x", True, "m"),
        use_laya=True,
        initials="AB",
        agent="none",
    )
    env = _env_values(answers)
    assert env["POSTGRES_PASSWORD"] == ("pw", True) and env["POSTGRES_HOST"] == ("h", False)
    assert env["OPENAI_API_KEY"] == ("sk-x", True) and "LAYA_API_BASE" in env
    assert _env_values(Answers(None, None, False, "AB", "none")) == {}


def test_yes_accepts_the_postgres_defaults_and_asks_nothing() -> None:
    from tuvl_insight.cli.commands.init import (
        PgAnswers,
        _ask_decision_model,
        _ask_llm,
        _ask_postgres,
    )

    assert _ask_postgres(multi_tenant=False, yes=True) == PgAnswers(
        "localhost", "5432", "tuvl", "postgres", "postgres"
    )
    assert _ask_llm(None, yes=True) is None
    assert _ask_decision_model(None, yes=True) is False
    assert _ask_decision_model("laya", yes=True) is True
    preset = _ask_llm("ollama", yes=True)
    assert preset is not None and preset.provider == "ollama"


# ── a folder that already holds a project ────────────────────────────────────

_MINE = {
    ".env": "POSTGRES_PASSWORD=my-own\nSTRIPE_KEY=precious\n",
    ".env.example": "STRIPE_KEY=\n",
    ".tuvl/system.yaml": (
        "kind: SystemConfig\nversion: v1\nmetadata: {name: system}\n"
        "spec:\n  deployment_mode: multi_tenant\n  api: {expose_model_crud: false}\n"
    ),
    ".tuvl/project.yaml": "# not finished yet\n",
    ".tuvl/agent.yaml": "kind: DeveloperSettings\ndeveloper: {initials: ZZ}\nagent: claude\n",
    ".tuvl/dev-telemetry.yaml": "# mine\n",
    "datasources/postgres.yaml": (
        "kind: DataSource\nversion: v1\nmetadata: {name: main, primary: true}\n"
        "spec: {type: postgresql, connection: {host: db, database: app, username: me, "
        "password: '${POSTGRES_PASSWORD}'}}\n"
    ),
    "llms/default.yaml": "kind: AgentModel\nversion: v1\nmetadata: {name: default}\nspec: {model: x/y}\n",
    "llms/laya.yaml": "# mine\n",
    "compose.yaml": "services: {}\n",
    "ui/specs/README.md": "# mine\n",
    "README.md": "# mine\n",
    "AGENTS.md": "# mine\n",
    "CLAUDE.md": "# mine\n",
    "tuvl.lock": "# mine\n",
    "models/ticket.yaml": "kind: ModelDefinition\nenabled: false\n",
    "agents/prioritise_ticket.py": "# mine\n",
    ".github/workflows/tuvl.yml": "# mine\n",
    ".gitlab-ci.yml": "# mine\n",
}


@pytest.fixture
def existing_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    project = tmp_path / "mine"
    for relative, text in _MINE.items():
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.chdir(project)
    return project


@pytest.mark.parametrize(
    ("args", "answers"),
    [
        (["-y"], None),
        (["."], "\n" * 12),
        (["../mine", "-y", "--preset", "ollama", "--decision-model", "laya"], None),
        (["-d", ".", "-y", "--ci", "github", "--dev-telemetry", "https://c.example.com"], None),
        (["-y", "--ci", "gitlab", "--sample"], None),
    ],
)
def test_init_keeps_every_file_of_an_existing_project(
    existing_project: Path, args: list[str], answers: str | None
) -> None:
    res = runner.invoke(app, ["init", "--no-git", *args], input=answers)
    assert res.exit_code == 0, res.output
    after = {name: (existing_project / name).read_text() for name in _MINE}
    # an agent's own file keeps its text and gets the line that reads AGENTS.md
    assert after.pop("CLAUDE.md") == "@AGENTS.md\n\n" + _MINE["CLAUDE.md"]
    assert after == {name: text for name, text in _MINE.items() if name != "CLAUDE.md"}
    assert "tuvl update skills --diff" in res.output
    listed = {line.strip() for line in res.output.splitlines()}
    assert {".env", ".env.example", ".tuvl/system.yaml", "datasources/postgres.yaml"} <= listed
    # what was missing is written
    assert (existing_project / "pyproject.toml").is_file()
    assert ".env" in (existing_project / ".gitignore").read_text().splitlines()


def test_init_names_what_a_kept_env_file_lacks(existing_project: Path) -> None:
    res = runner.invoke(app, ["init", "-y", "--no-git"])
    assert res.exit_code == 0, res.output
    line = next(row for row in res.output.splitlines() if row.startswith("Not in your .env"))
    assert "POSTGRES_HOST" in line and "POSTGRES_PASSWORD" not in line


def test_a_second_init_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "twice"
    project.mkdir()
    monkeypatch.chdir(project)
    args = ["init", "-y", "--no-git", "--sample", "--ci", "github"]

    def files() -> dict[str, bytes]:
        return {
            str(p.relative_to(project)): p.read_bytes()
            for p in project.rglob("*")
            if p.is_file() and "audit" not in p.parts and p.suffix != ".pyc"
        }

    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert "Already there" not in first.output
    before = files()
    again = runner.invoke(app, args)
    assert again.exit_code == 0, again.output
    assert files() == before
