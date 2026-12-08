"""What `tuvl ship` checks is what it packs: the ignore file docker reads, links, stores and the walk."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tuvl_insight import shiparchive, shipgate
from tuvl_insight.cli.commands import ship, ship_templates


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / "agents").mkdir(parents=True)
    (root / "workflows").mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "1.0.0"\n')
    (root / "agents" / "work.py").write_text("x = 1\n")
    (root / "workflows" / "w.yaml").write_text("kind: Workflow\n")
    (root / ".env").write_text("POSTGRES_PASSWORD=secret\n")
    (root / ".dockerignore").write_text(ship_templates.DOCKERIGNORE)
    return root


def _files(proj: Path) -> list[str]:
    return ship._image_files(proj, ship._ignore_rules(proj / ".dockerignore"))


def test_a_clean_project_has_no_problem(proj: Path) -> None:
    assert ship._check_image_context(proj) == []
    assert _files(proj) == ["agents/work.py", "pyproject.toml", "workflows/w.yaml"]


def test_the_ignore_file_next_to_the_dockerfile_is_refused(proj: Path) -> None:
    (proj / "deploy").mkdir()
    (proj / "deploy" / "Dockerfile.dockerignore").write_text("# send everything\n")
    problems = ship._check_image_context(proj)
    assert any(
        "deploy/Dockerfile.dockerignore" in p and "root .dockerignore" in p for p in problems
    )


def test_a_link_in_what_ships_is_refused_and_never_read_through(proj: Path, tmp_path: Path) -> None:
    (proj / "agents" / "settings.txt").symlink_to("../.env")
    (proj / "workflows" / "shared").symlink_to(tmp_path)
    problems = ship._check_image_context(proj)
    assert any("agents/settings.txt" in p and "link" in p for p in problems)
    assert any("workflows/shared" in p and "link" in p for p in problems)
    assert "agents/settings.txt" not in _files(proj)
    with pytest.raises(ValueError, match="link"):
        shiparchive.build(
            tmp_path / "out",
            name="app",
            root=proj,
            files=[*_files(proj), "agents/settings.txt"],
            generated={},
            fmt="tar.gz",
        )


def test_a_local_store_keeping_uploads_in_a_packed_folder_is_refused(proj: Path) -> None:
    (proj / "storage").mkdir()
    (proj / "storage" / "files.yaml").write_text(
        "kind: Storage\nmetadata: { name: files }\nspec: { provider: local, root: ./storage/uploads }\n"
    )
    problems = ship._check_image_context(proj)
    assert any("store 'files'" in p and "./storage/uploads" in p for p in problems)
    (proj / "storage" / "files.yaml").write_text(
        "kind: Storage\nmetadata: { name: files }\nspec: { provider: local, root: ./data/storage }\n"
    )
    assert ship._check_image_context(proj) == []


def test_excluded_names_are_skipped_only_at_the_top(proj: Path) -> None:
    (proj / "deploy").mkdir()
    (proj / "deploy" / "Dockerfile").write_text("FROM scratch\n")
    for name in ("deploy", "node_modules", ".venv"):
        (proj / "agents" / name).mkdir()
        (proj / "agents" / name / "x.py").write_text("y = 2\n")
    files = _files(proj)
    assert {"agents/deploy/x.py", "agents/node_modules/x.py", "agents/.venv/x.py"} <= set(files)
    assert not any(f.startswith("deploy/") for f in files)


@pytest.mark.parametrize(
    ("rel", "pattern", "matches"),
    [
        ("agents/x.py", "*", True),  # `agents` matches; what is under it goes with it
        ("agents/x.py", "agents/*.py", True),
        ("agents/sub/x.py", "agents/*.py", False),  # `*` does not cross `/`
        ("agents/sub/x.py", "agents/**/*.py", True),
        ("agents/sub/__pycache__/x.pyc", "**/__pycache__", True),
        ("x.pyc", "**/*.pyc", True),
        ("agents/a.py", "agent?/a.py", True),
        ("agents/a.py", "/agents", True),
    ],
)
def test_patterns_match_as_docker_matches_them(rel: str, pattern: str, matches: bool) -> None:
    assert ship._matches(rel, pattern) is matches


def test_the_lock_check_fails_closed_when_uv_cannot_be_asked(
    proj: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (proj / "uv.lock").write_text("garbage\n")
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert "uv is not installed" in (shipgate.uv_lock_current(proj) or "")

    def broken(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("uv", 120)

    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(subprocess, "run", broken)
    assert "could not check uv.lock" in (shipgate.uv_lock_current(proj) or "")
