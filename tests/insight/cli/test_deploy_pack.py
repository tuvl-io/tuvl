"""The packer behind a development deploy (TUVL-FR-0001): what goes up, what never does, the caps, the bytes."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import tarfile
from pathlib import Path

import pytest

from tests.insight.cli import gitrepo
from tuvl_insight.cli.commands import deploy_pack as pack_mod
from tuvl_insight.cli.commands.deploy_pack import Limits, PackError, pack

pytestmark = pytest.mark.requires_insight

LIMITS = Limits(
    max_archive_bytes=20 * 1024 * 1024,
    max_unpacked_bytes=100 * 1024 * 1024,
    max_files=5000,
    max_path_bytes=255,
)


@pytest.fixture(autouse=True)
def _own_ignore_reader(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unless a test asks for git, the packer reads the .gitignore files itself, wherever the temp folder is."""
    if "with_git" not in request.fixturenames:
        monkeypatch.setattr(pack_mod, "_git_candidates", lambda root: None)


@pytest.fixture
def with_git() -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")


def members(packed: pack_mod.Packed) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(packed.data), mode="r:gz") as tar:
        return {m.name: m for m in tar.getmembers()}


def write(root: Path, rel: str, text: str = "x", mode: int | None = None) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mode is not None:
        path.chmod(mode)
    return path


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    root.mkdir()
    write(root, "pyproject.toml", '[project]\nname = "shop"\nversion = "0.1.0"\n')
    write(root, "config.yaml", "a: 1\n")
    write(root, "agents/pick.py", "print(1)\n")
    write(root, "bin/run.sh", "#!/bin/sh\n", mode=0o755)
    write(root, ".gitignore", ".env\n*.log\nscratch/\n")
    return root


def test_the_folder_goes_up_as_regular_files_with_fixed_owners_times_and_modes(
    folder: Path,
) -> None:
    packed = pack(folder, LIMITS)
    found = members(packed)
    assert sorted(found) == [
        ".gitignore",
        "agents/pick.py",
        "bin/run.sh",
        "config.yaml",
        "pyproject.toml",
    ]
    assert list(found) == sorted(found)
    for member in found.values():
        assert member.isreg()
        assert (member.uid, member.gid, member.uname, member.gname) == (0, 0, "", "")
        assert member.mtime == pack_mod.EPOCH
    assert found["bin/run.sh"].mode == 0o755 and found["config.yaml"].mode == 0o644
    assert packed.files == 5 and packed.sha256 == hashlib.sha256(packed.data).hexdigest()
    assert packed.unpacked_bytes == sum(m.size for m in found.values())


def test_the_same_folder_twice_gives_the_same_bytes_whatever_the_times(folder: Path) -> None:
    first = pack(folder, LIMITS)
    for path in folder.rglob("*"):
        os.utime(path, (1_900_000_000, 1_900_000_000))
    again = pack(folder, LIMITS)
    assert again.data == first.data and again.sha256 == first.sha256
    write(folder, "config.yaml", "a: 2\n")
    assert pack(folder, LIMITS).sha256 != first.sha256


def test_what_is_never_sent_stays_out_whatever_else_is_in_the_folder(folder: Path) -> None:
    write(folder, ".env", "SECRET=1")  # named in .gitignore
    write(folder, "server.log", "log")
    write(folder, "scratch/notes.txt", "notes")
    write(folder, ".git/config", "[core]")
    write(folder, "node_modules/pkg/index.js", "x")
    write(folder, "pkg/__pycache__/a.cpython-313.pyc", "x")
    write(folder, "pkg/mod.pyc", "x")
    write(folder, ".venv/bin/python", "x")
    write(folder, "venv/bin/python", "x")
    write(folder, "env/pyvenv.cfg", "x")
    write(folder, ".tuvl/deploy/abc.json", "{}")
    write(folder, ".tuvl/system.yaml", "a: 1")
    write(folder, "dist/app.tar.gz", "x")
    write(folder, "build/out.txt", "x")
    write(folder, "sub/.cache/c", "x")
    write(folder, ".pytest_cache/v", "x")
    write(folder, "ui/.mypy_cache/m", "x")
    write(folder, ".env.example", "SECRET=")
    assert sorted(members(pack(folder, LIMITS))) == [
        ".gitignore",
        "agents/pick.py",
        "bin/run.sh",
        "config.yaml",
        "pyproject.toml",
    ]


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".env.production",
        ".ENV",
        "deploy/.env.staging",
        "server.pem",
        "certs/tls.key",
        "store.p12",
        "store.pfx",
        "my_signing_key.txt",
        "id_ed25519",
        "id_ed25519.pub",
        "keys/id_rsa",
    ],
)
def test_a_secret_named_file_that_nothing_ignores_stops_the_command_and_is_named(
    folder: Path, name: str
) -> None:
    write(folder, ".gitignore", "*.log\n")
    write(folder, name, "SECRET=hunter2")
    with pytest.raises(PackError) as stop:
        pack(folder, LIMITS)
    assert name in str(stop.value) and "Nothing was deployed" in str(stop.value)
    assert "hunter2" not in str(stop.value)


def test_a_secret_named_file_that_is_ignored_is_left_out_without_a_stop(folder: Path) -> None:
    write(folder, ".gitignore", ".env\n*.pem\nkeys/\n")
    write(folder, ".env", "A=1")
    write(folder, "a.pem", "x")
    write(folder, "keys/id_rsa", "x")
    assert not any("pem" in n or "env" in n.lower() for n in members(pack(folder, LIMITS)))


def test_every_secret_is_named_not_only_the_first(folder: Path) -> None:
    write(folder, ".gitignore", "*.log\n")
    write(folder, ".env", "A=1")
    write(folder, "x/b.pem", "x")
    with pytest.raises(PackError) as stop:
        pack(folder, LIMITS)
    assert ".env" in str(stop.value) and "x/b.pem" in str(stop.value)


def test_no_option_can_send_a_secret() -> None:
    import inspect

    assert list(inspect.signature(pack).parameters) == ["root", "limits"]


def test_symbolic_links_are_not_followed_not_packed_and_are_listed(
    folder: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    write(outside, "passwd", "root:x")
    (folder / "link-to-file").symlink_to(folder / "config.yaml")
    (folder / "link-to-dir").symlink_to(outside, target_is_directory=True)
    (folder / "agents" / "escape").symlink_to("../../outside/passwd")
    (folder / "dangling").symlink_to(tmp_path / "nowhere")
    packed = pack(folder, LIMITS)
    assert sorted(packed.links) == ["agents/escape", "dangling", "link-to-dir", "link-to-file"]
    found = members(packed)
    assert not any("link" in n or "escape" in n or "passwd" in n or "dangling" in n for n in found)
    assert all(m.isreg() for m in found.values())


def test_a_secret_named_link_is_not_followed_and_does_not_stop_the_command(
    folder: Path, tmp_path: Path
) -> None:
    write(tmp_path / "other", ".env", "A=1")
    (folder / ".env.local").symlink_to(tmp_path / "other" / ".env")
    packed = pack(folder, LIMITS)
    assert ".env.local" in packed.links and ".env.local" not in members(packed)


def test_a_link_swapped_in_after_the_listing_is_refused_when_it_is_read(
    folder: Path, tmp_path: Path
) -> None:
    write(tmp_path / "other", "passwd", "root:x")
    target = folder / "config.yaml"
    target.unlink()
    target.symlink_to(tmp_path / "other" / "passwd")
    with pytest.raises(OSError):
        pack_mod._read(target)


def test_git_decides_what_is_ignored_in_a_repository(with_git: None, folder: Path) -> None:
    write(folder, ".gitignore", ".env\n*.log\nscratch/\ntracked-but-ignored.txt\n")
    write(folder, "tracked-but-ignored.txt", "x")
    gitrepo.init(folder)
    write(folder, "later.py", "later")
    write(folder, "server.log", "log")
    write(folder, "scratch/n.txt", "n")
    write(folder, ".env", "A=1")
    names = sorted(members(pack(folder, LIMITS)))
    assert "later.py" in names and "config.yaml" in names
    assert not {"server.log", "scratch/n.txt", ".env", "tracked-but-ignored.txt"} & set(names)
    assert not any(n.startswith(".git/") for n in names)


def test_git_an_untracked_secret_that_is_not_ignored_stops_the_command(
    with_git: None, folder: Path
) -> None:
    gitrepo.init(folder)
    write(folder, "deploy.key", "k")
    with pytest.raises(PackError) as stop:
        pack(folder, LIMITS)
    assert "deploy.key" in str(stop.value)


def test_git_a_tracked_secret_is_named_too(with_git: None, folder: Path) -> None:
    write(folder, ".env", "A=1")
    write(folder, ".gitignore", "*.log\n")
    gitrepo.init(folder)
    with pytest.raises(PackError) as stop:
        pack(folder, LIMITS)
    assert ".env" in str(stop.value)


def test_a_folder_inside_a_repository_packs_only_itself(with_git: None, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    app = repo / "apps" / "shop"
    write(app, "config.yaml", "a")
    write(repo, "README.md", "r")
    write(repo, ".gitignore", "*.tmp\n")
    gitrepo.init(repo)
    write(app, "x.tmp", "t")
    assert sorted(members(pack(app, LIMITS))) == ["config.yaml"]


def test_a_folder_git_cannot_answer_for_is_read_with_its_own_gitignore_files(
    folder: Path,
) -> None:
    write(folder, ".gitignore", "*.log\n!keep.log\n/top-only.txt\ndocs/**/draft-*.md\nbuild-*/\n")
    write(folder, "a.log", "x")
    write(folder, "keep.log", "x")
    write(folder, "top-only.txt", "x")
    write(folder, "sub/top-only.txt", "x")
    write(folder, "docs/draft-1.md", "x")
    write(folder, "docs/a/b/draft-2.md", "x")
    write(folder, "docs/final.md", "x")
    write(folder, "build-1/out", "x")
    write(folder, "sub/.gitignore", "*.cfg\n!own.cfg\n")
    write(folder, "sub/x.cfg", "x")
    write(folder, "sub/own.cfg", "x")
    write(folder, "x.cfg", "x")
    names = set(members(pack(folder, LIMITS)))
    assert {"keep.log", "sub/top-only.txt", "docs/final.md", "sub/own.cfg", "x.cfg"} <= names
    assert (
        not {
            "a.log",
            "top-only.txt",
            "docs/draft-1.md",
            "docs/a/b/draft-2.md",
            "build-1/out",
            "sub/x.cfg",
        }
        & names
    )


def test_a_file_in_an_ignored_folder_is_not_brought_back_by_a_later_rule(folder: Path) -> None:
    write(folder, ".gitignore", "logs/\n!logs/keep.txt\n")
    write(folder, "logs/keep.txt", "x")
    assert "logs/keep.txt" not in members(pack(folder, LIMITS))


def test_over_the_file_count_stops_before_anything_is_built_and_names_the_largest_folders(
    folder: Path,
) -> None:
    for i in range(20):
        write(folder, f"data/raw/f{i}.csv", "x" * 1000)
    with pytest.raises(PackError) as stop:
        pack(folder, Limits(LIMITS.max_archive_bytes, LIMITS.max_unpacked_bytes, 10, 255))
    message = str(stop.value)
    assert "25 files" in message and "at most 10" in message and "data/raw/" in message
    assert "Nothing was deployed" in message


def test_over_the_unpacked_size_names_the_largest_folders(folder: Path) -> None:
    write(folder, "assets/big.bin", "x" * 5000)
    write(folder, "assets/img/a.bin", "x" * 3000)
    with pytest.raises(PackError) as stop:
        pack(folder, Limits(LIMITS.max_archive_bytes, 4000, 5000, 255))
    assert "The largest folders" in str(stop.value)
    assert str(stop.value).index("assets/") < str(stop.value).index("assets/img/")


def test_one_file_over_the_cap_is_named(folder: Path) -> None:
    write(folder, "model.bin", "x" * 3000)
    with pytest.raises(PackError) as stop:
        pack(folder, Limits(2000, LIMITS.max_unpacked_bytes, 5000, 255))
    assert "model.bin" in str(stop.value) and "no file over" in str(stop.value)


def test_over_the_packed_size_stops_with_the_largest_folders(folder: Path) -> None:
    write(folder, "blob/a.bin", "")
    for name in ("a", "b"):
        (folder / "blob" / f"{name}.bin").write_bytes(os.urandom(20_000))
    with pytest.raises(PackError) as stop:
        pack(folder, Limits(30_000, LIMITS.max_unpacked_bytes, 5000, 255))
    assert "packed folder" in str(stop.value) and "blob/" in str(stop.value)


def test_a_name_that_is_too_long_or_too_deep_stops_the_command(folder: Path) -> None:
    write(folder, "a" * 200 + "/" + "b" * 100 + ".txt", "x")
    with pytest.raises(PackError) as stop:
        pack(folder, LIMITS)
    assert "cannot be sent" in str(stop.value)


def test_a_name_with_a_control_character_stops_the_command_and_is_printed_escaped(
    folder: Path,
) -> None:
    write(folder, "bad\x1b[31mname.txt", "x")
    with pytest.raises(PackError) as stop:
        pack(folder, LIMITS)
    assert "\x1b" not in str(stop.value) and "\\x1b" in str(stop.value)


def test_an_empty_folder_has_nothing_to_send(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(PackError, match="no files to send"):
        pack(tmp_path / "empty", LIMITS)


def test_show_escapes_what_a_terminal_could_act_on() -> None:
    assert pack_mod.show("a\x1b[2Jb\nc\x00d\u202ee\\f") == "a\\x1b[2Jb\\x0ac\\x00d\\u202ee\\\\f"
    assert pack_mod.show("plain/ünï.txt") == "plain/ünï.txt"
    assert pack_mod.show("x" * 400).endswith("...") and len(pack_mod.show("x" * 400)) == 258


@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        {},
        {"max_archive_bytes": 1, "max_unpacked_bytes": 1, "max_files": 1},
        {"max_archive_bytes": 0, "max_unpacked_bytes": 1, "max_files": 1, "max_path_bytes": 1},
        {"max_archive_bytes": "1", "max_unpacked_bytes": 1, "max_files": 1, "max_path_bytes": 1},
        {"max_archive_bytes": True, "max_unpacked_bytes": 1, "max_files": 1, "max_path_bytes": 1},
        {"max_archive_bytes": 1.5, "max_unpacked_bytes": 1, "max_files": 1, "max_path_bytes": 1},
    ],
)
def test_limits_must_be_stated_whole_by_the_platform(answer: object) -> None:
    assert Limits.from_platform(answer) is None


def test_limits_from_the_platform_are_used_as_stated_within_what_this_machine_can_hold() -> None:
    stated = {
        "max_archive_bytes": 20971520,
        "max_unpacked_bytes": 104857600,
        "max_files": 5000,
        "max_path_bytes": 255,
        "engines": ["2.3.0b7"],
    }
    assert Limits.from_platform(stated) == LIMITS
    huge = Limits.from_platform({**stated, "max_archive_bytes": 10**15})
    assert huge is not None and huge.max_archive_bytes == 256 * 1024 * 1024
