import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tuvl.cli.commands import selfupgrade
from tuvl.contract import presence
from tuvl.core import env as runtime_env

runner = CliRunner()


def _app():
    import typer

    app = typer.Typer()
    app.command()(selfupgrade.upgrade_self_cmd)
    return app


def test_install_method() -> None:
    assert selfupgrade.install_method("/Users/a/.local/share/uv/tools/tuvl", "/usr") == "uv-tool"
    assert selfupgrade.install_method("/Users/a/.local/pipx/venvs/tuvl", "/usr") == "pipx"
    assert selfupgrade.install_method("/p/.venv", "/usr") == "venv"
    assert selfupgrade.install_method("/usr", "/usr") == "system"


def test_version_order_and_prereleases(monkeypatch: pytest.MonkeyPatch) -> None:
    releases = {
        v: [{"yanked": False}]
        for v in ("2.0.3", "2.1.0b6", "2.1.0", "2.1.1rc1", "2.10.0a1", "junk")
    }
    releases["2.0.9"] = [{"yanked": True}]

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"releases": releases}).encode()

    monkeypatch.setattr(selfupgrade.urllib.request, "urlopen", lambda *a, **k: Resp())
    assert selfupgrade.latest() == "2.1.0"
    assert selfupgrade.latest(pre=True) == "2.10.0a1"


def _plan(monkeypatch: pytest.MonkeyPatch, method: str, current: str = "2.1.0b6") -> None:
    def fake(target, *, pre=False):
        return selfupgrade.Plan(
            current,
            target or "2.1.0",
            method,
            ["uv", "tool", "install"],
            ["uv"],
            current == (target or "2.1.0"),
        )

    monkeypatch.setattr(selfupgrade, "plan", fake)


def test_check_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _plan(monkeypatch, "uv-tool")
    monkeypatch.setattr(
        selfupgrade.subprocess, "run", lambda *a, **k: pytest.fail("ran an installer")
    )
    result = runner.invoke(_app(), ["--check"])
    assert result.exit_code == 0
    assert "2.1.0b6 → 2.1.0" in result.output


def test_agent_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _plan(monkeypatch, "uv-tool")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(selfupgrade.shutil, "which", lambda _: "/bin/uv")
    monkeypatch.setattr(
        selfupgrade.subprocess, "run", lambda *a, **k: pytest.fail("ran an installer")
    )
    result = runner.invoke(_app(), [])
    assert result.exit_code == 3
    assert "own terminal" in result.output


def test_system_python_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _plan(monkeypatch, "system")
    result = runner.invoke(_app(), [])
    assert result.exit_code == 1
    assert "system Python" in result.output


def test_person_confirms_and_installs(monkeypatch: pytest.MonkeyPatch) -> None:
    _plan(monkeypatch, "uv-tool")
    monkeypatch.setattr(selfupgrade.shutil, "which", lambda _: "/bin/uv")
    monkeypatch.setattr(presence, "interactive", lambda: True)
    monkeypatch.setattr(presence, "confirm", lambda *a, **k: None)
    calls = []

    class Done:
        returncode = 0
        stdout = "tuvl v2.1.0"

    monkeypatch.setattr(
        selfupgrade.subprocess, "run", lambda argv, **k: calls.append(argv) or Done()
    )
    result = runner.invoke(_app(), [])
    assert result.exit_code == 0, result.output
    assert calls[0] == ["uv", "tool", "install"]
    assert "Installed" in result.output


def test_venv_uses_uv_pip_when_uv_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(selfupgrade, "install_method", lambda: "venv")
    monkeypatch.setattr(selfupgrade, "latest", lambda pre=False: "9.9.9")
    monkeypatch.setattr(
        selfupgrade.shutil, "which", lambda name: "/bin/uv" if name == "uv" else None
    )
    p = selfupgrade.plan(None)
    assert p.command[:4] == ["uv", "pip", "install", "--python"]
    assert p.command[-1].endswith("==9.9.9")


@pytest.mark.parametrize(
    ("current", "to", "target"),
    [
        ("2.2.0b1", None, "2.2.0b1"),
        ("2.1.0", None, "2.1.1"),
        ("2.2.0b1", "2.1.1", "2.1.1"),
    ],
)
def test_only_to_moves_to_an_older_version(
    monkeypatch: pytest.MonkeyPatch, current: str, to: str | None, target: str
) -> None:
    monkeypatch.setattr(selfupgrade.importlib.metadata, "version", lambda _: current)
    monkeypatch.setattr(selfupgrade, "install_method", lambda: "uv-tool")
    monkeypatch.setattr(selfupgrade, "latest", lambda pre=False: "2.1.1")
    p = selfupgrade.plan(to)
    assert (p.target, p.up_to_date) == (target, current == target)


def test_the_installer_gets_the_environments_settings_and_none_of_a_projects_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _plan(monkeypatch, "uv-tool")
    for name in ("UV_DEFAULT_INDEX", "UV_INDEX_URL", "PIP_INDEX_URL"):
        monkeypatch.setenv(name, "")  # so that the test's end restores it
        monkeypatch.delenv(name)
    monkeypatch.setenv("UV_EXTRA_INDEX_URL", "https://me:pw@packages.example.com/simple")
    monkeypatch.setattr(runtime_env, "_from_env_files", set())
    (tmp_path / ".env").write_text(
        "UV_DEFAULT_INDEX=https://project.example.com/simple\n"
        "PIP_INDEX_URL=https://project.example.com/simple\n"
    )
    runtime_env.load_env_file(tmp_path / ".env")
    assert os.environ["UV_DEFAULT_INDEX"]
    monkeypatch.setattr(selfupgrade.shutil, "which", lambda _: "/bin/uv")
    monkeypatch.setattr(presence, "confirm", lambda *a, **k: None)
    seen: list[dict[str, str]] = []

    class Done:
        returncode = 0
        stdout = "tuvl v2.1.0"

    monkeypatch.setattr(
        selfupgrade.subprocess,
        "run",
        lambda argv, env=None, **k: seen.append(dict(os.environ if env is None else env)) or Done(),
    )
    result = runner.invoke(_app(), [])
    assert result.exit_code == 0, result.output
    assert "UV_DEFAULT_INDEX" not in seen[0] and "PIP_INDEX_URL" not in seen[0]
    assert seen[0]["UV_EXTRA_INDEX_URL"] == "https://me:pw@packages.example.com/simple"
    assert "https://packages.example.com/simple (UV_EXTRA_INDEX_URL)" in result.output
    assert "project.example.com" not in result.output and "me:pw" not in result.output


def test_the_package_index_is_named_only_when_it_is_not_pypi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (n for names in selfupgrade._INDEX_VARS.values() for n in names):
        monkeypatch.delenv(name, raising=False)
    assert selfupgrade.other_indexes(["uv"]) == []
    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://pypi.org/simple/")
    monkeypatch.setenv("PIP_INDEX_URL", "https://packages.example.com/simple")
    assert selfupgrade.other_indexes(["uv"]) == []
    assert selfupgrade.other_indexes(["pipx"]) == [
        ("PIP_INDEX_URL", "https://packages.example.com/simple")
    ]
