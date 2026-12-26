"""`tuvl ship --format bundle`: fail-closed keys, the stable JSON result and the runtime-only payload."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.insight.cli import gitrepo
from tuvl.bundle import crypto, verifier
from tuvl.cli import app

runner = CliRunner()

JSON_KEYS = {
    "output_path",
    "format",
    "encrypted",
    "payload_sha256",
    "content_sha256",
    "signer_key_id",
    "recipient_key_id",
    "tuvl_version",
    "extras",
    "has_code_agents",
    "file_count",
}


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tuvl_insight.coding_agents.detect", lambda *a, **k: [])
    monkeypatch.setattr("tuvl_insight.shipgate.uv_lock_current", lambda project: None)
    monkeypatch.delenv("TUVL_BUNDLE_SIGN_KEY", raising=False)
    monkeypatch.delenv("TUVL_BUNDLE_ENCRYPT_TO", raising=False)


@pytest.fixture
def demo(tmp_path: Path) -> Path:
    done = runner.invoke(
        app, ["init", str(tmp_path / "demo"), "--sample", "-y", "--preset", "ollama", "--no-git"]
    )
    assert done.exit_code == 0, done.output
    project = tmp_path / "demo"
    (project / "uv.lock").write_text("version = 1\n")
    return project


@pytest.fixture
def keys(tmp_path: Path) -> dict[str, Path]:
    sign, sign_pub = crypto.generate_sign_keypair()
    enc, enc_pub = crypto.generate_encrypt_keypair()
    out = {}
    for name, raw in {"sign": sign, "sign_pub": sign_pub, "enc": enc, "enc_pub": enc_pub}.items():
        out[name] = tmp_path / f"{name}.b64"
        out[name].write_text(crypto.b64e(raw))
    return out


def ship(project: Path, *args: str):
    return runner.invoke(app, ["ship", "-d", str(project), "--format", "bundle", *args])


def test_an_encrypted_bundle_ships_and_verifies(demo: Path, keys: dict[str, Path]) -> None:
    done = ship(
        demo,
        "--sign-key",
        str(keys["sign"]),
        "--encrypt-to",
        str(keys["enc_pub"]),
        "--recipient-key-id",
        "cloud-2026-q4",
        "--json",
    )
    assert done.exit_code == 0, done.output
    out = json.loads(done.stdout)
    assert set(out) == JSON_KEYS
    assert out["encrypted"] and out["recipient_key_id"] == "cloud-2026-q4"
    assert out["output_path"].endswith("dist/demo-0.1.0.tuvlpkg") and out["has_code_agents"]
    result = verifier.verify(
        Path(out["output_path"]).read_bytes(),
        verify_key=crypto.resolve_key(str(keys["sign_pub"]), what="v"),
        decrypt_key=crypto.resolve_key(str(keys["enc"]), what="d"),
    )
    assert result.content_sha256 == out["content_sha256"]
    assert len(result.files) + 1 == out["file_count"]
    assert {"pyproject.toml", "uv.lock", "tuvl.lock", "workflows/triage_ticket.yaml"} <= set(
        result.files
    )
    assert not [
        n
        for n in result.files
        if n.startswith(("specs/", "tests/", ".agents/", "deploy/", ".claude/", "idea/", "ui/"))
        or n in {"AGENTS.md", "CLAUDE.md", "README.md", ".env", ".env.example"}
    ]


def test_without_a_signing_key_nothing_is_written(demo: Path) -> None:
    done = ship(demo, "--no-encrypt", "--json")
    assert done.exit_code == 1
    assert json.loads(done.stdout)["error"]["code"] == "sign_key_missing"
    assert not (demo / "dist").exists()


def test_encryption_must_be_chosen_or_refused_on_purpose(demo: Path, keys: dict[str, Path]) -> None:
    done = ship(demo, "--sign-key", str(keys["sign"]))
    assert done.exit_code == 1 and "encrypt_to_missing" in done.output
    both = ship(
        demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--encrypt-to", str(keys["enc_pub"])
    )
    assert both.exit_code == 1 and "encrypt_conflict" in both.output


def test_keys_from_the_environment_and_an_unencrypted_bundle(
    demo: Path, keys: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TUVL_BUNDLE_SIGN_KEY", keys["sign"].read_text())
    out_path = demo / "out" / "plain.tuvlpkg"
    done = ship(demo, "--no-encrypt", "--output", str(out_path), "--json")
    assert done.exit_code == 0, done.output
    out = json.loads(done.stdout)
    assert not out["encrypted"] and out["recipient_key_id"] is None
    assert out["output_path"] == str(out_path)
    again = ship(demo, "--no-encrypt", "--output", str(out_path), "--json")
    assert json.loads(again.stdout)["content_sha256"] == out["content_sha256"]


def test_a_hardcoded_secret_aborts_the_ship(demo: Path, keys: dict[str, Path]) -> None:
    (demo / "llms" / "default.yaml").write_text(
        (demo / "llms" / "default.yaml").read_text() + "# key: sk-live-0123456789abcdefghijklmnop\n"
    )
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--json")
    assert done.exit_code == 1
    assert json.loads(done.stdout)["error"]["code"] == "secret_found"


def test_a_skipped_nested_directory_is_named(demo: Path, keys: dict[str, Path]) -> None:
    (demo / "workflows" / "build").mkdir()
    (demo / "workflows" / "build" / "nightly.yaml").write_text("kind: Workflow\n")
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt")
    assert done.exit_code == 0, done.output
    assert "left out workflows/build/" in done.output


def test_the_other_formats_are_unchanged(demo: Path) -> None:
    done = runner.invoke(app, ["ship", "-d", str(demo), "--format", "nope"])
    assert done.exit_code == 2 and "bundle" in done.output
    done = runner.invoke(app, ["ship", "-d", str(demo), "--format", "image", "--json"])
    assert done.exit_code == 2 and done.stdout == "" and "--format bundle" in done.stderr


def test_a_project_env_file_chooses_no_bundle_key(demo: Path, keys: dict[str, Path]) -> None:
    with (demo / ".env").open("a") as env:
        env.write(f"\nTUVL_BUNDLE_SIGN_KEY={keys['sign'].read_text()}\n")
        env.write(f"TUVL_BUNDLE_ENCRYPT_TO={keys['enc_pub'].read_text()}\n")
    done = ship(demo, "--json")
    assert done.exit_code == 1
    assert json.loads(done.stdout)["error"]["code"] == "sign_key_missing"


def test_the_apps_migrations_ship_in_apply_order(demo: Path, keys: dict[str, Path]) -> None:
    (demo / "migrations").mkdir()
    (demo / "migrations" / "0002_b.sql").write_text("SELECT 2;\n")
    (demo / "migrations" / "0001_a.sql").write_text("SELECT 1;\n")
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--json")
    assert done.exit_code == 0, done.output
    result = verifier.verify(
        Path(json.loads(done.stdout)["output_path"]).read_bytes(),
        verify_key=crypto.resolve_key(str(keys["sign_pub"]), what="v"),
    )
    assert result.manifest is not None
    assert [m["name"] for m in result.manifest["migrations"]] == ["0001_a.sql", "0002_b.sql"]
    assert result.files["migrations/0001_a.sql"] == b"SELECT 1;\n"


def _web_ui(project: Path, folder: str = "ui", **files: str) -> None:
    for rel, text in {
        "index.html": "<p>app</p>",
        "js/app.js": "1",
        "serve.py": "dev",
        **files,
    }.items():
        (project / folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / folder / rel).write_text(text)


def _payload(out: dict, keys: dict[str, Path]) -> verifier.Verified:
    return verifier.verify(
        Path(out["output_path"]).read_bytes(),
        verify_key=crypto.resolve_key(str(keys["sign_pub"]), what="v"),
    )


def test_the_web_ui_config_yaml_names_ships_and_no_ui_leaves_it_out(
    demo: Path, keys: dict[str, Path]
) -> None:
    _web_ui(demo)
    (demo / "config.yaml").write_text("kind: ProjectConfig\nspec:\n  ui:\n    dir: ui\n")
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt")
    assert done.exit_code == 0, done.output
    assert "web UI: 2 files from ui/ under ui/" in done.output
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--json")
    verified = _payload(json.loads(done.stdout), keys)
    assert verified.manifest is not None and verified.manifest["ui"]["files"] == 2
    assert [n for n in verified.files if n.startswith("ui/")] == ["ui/index.html", "ui/js/app.js"]
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--no-ui", "--json")
    verified = _payload(json.loads(done.stdout), keys)
    assert verified.manifest is not None and "ui" not in verified.manifest
    assert not [n for n in verified.files if n.startswith("ui/")]


def test_ui_picks_another_folder_and_its_mistakes_stop_the_ship(
    demo: Path, keys: dict[str, Path]
) -> None:
    _web_ui(demo, "web", **{"api/x.js": "1"})
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--ui", "web", "--json")
    assert done.exit_code == 1
    assert json.loads(done.stdout)["error"]["code"] == "ui_reserved_path"
    (demo / "web" / "api" / "x.js").unlink()
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--ui", "web", "--json")
    assert done.exit_code == 0, done.output
    assert _payload(json.loads(done.stdout), keys).manifest["ui"]["files"] == 2  # type: ignore[index]
    (demo / "web" / "index.html").unlink()
    done = ship(demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--ui", "web", "--json")
    assert json.loads(done.stdout)["error"]["code"] == "ui_no_index"
    done = ship(
        demo, "--sign-key", str(keys["sign"]), "--no-encrypt", "--ui", "web", "--no-ui", "--json"
    )
    assert json.loads(done.stdout)["error"]["code"] == "ui_conflict"
    done = runner.invoke(app, ["ship", "-d", str(demo), "--format", "image", "--ui", "web"])
    assert done.exit_code == 2 and "--format bundle" in done.output


@pytest.mark.parametrize(
    ("ui", "message"),
    [("../elsewhere", "without '..'"), ("missing", "no such folder"), ("{dir: 3}", "must name")],
)
def test_validate_checks_the_web_ui_setting(demo: Path, ui: str, message: str) -> None:
    from tuvl_insight.cli.commands.validate import run_validation

    if not ui.startswith("{"):
        ui = f"{{dir: {ui}}}"
    (demo / "config.yaml").write_text(f"kind: ProjectConfig\nspec:\n  ui: {ui}\n")
    result, *_ = run_validation(demo, echo=False)
    assert [i.message for i in result.errors if message in i.message], result.errors


# --- the version and the source of a bundle (ISS-0360) ---

GITHUB = ("GITHUB_REF_TYPE", "GITHUB_REF_NAME")


@pytest.fixture(autouse=True)
def _no_github(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in GITHUB:
        monkeypatch.delenv(var, raising=False)


def _open(out: dict, keys: dict[str, Path]) -> verifier.Verified:
    return verifier.verify(
        Path(out["output_path"]).read_bytes(),
        verify_key=crypto.resolve_key(str(keys["sign_pub"]), what="v"),
        decrypt_key=crypto.resolve_key(str(keys["enc"]), what="d"),
    )


def build(demo: Path, keys: dict[str, Path], *args: str):
    return ship(
        demo,
        "--sign-key",
        str(keys["sign"]),
        "--encrypt-to",
        str(keys["enc_pub"]),
        "--json",
        *args,
    )


def test_project_version_replaces_the_version_in_every_place_it_is_named(
    demo: Path, keys: dict[str, Path]
) -> None:
    done = build(demo, keys, "--project-version", "2.0.0+rc.1")
    assert done.exit_code == 0, done.output
    out = json.loads(done.stdout)
    assert out["output_path"].endswith("dist/demo-2.0.0+rc.1.tuvlpkg")
    opened = _open(out, keys)
    assert opened.envelope["project_version"] == "2.0.0+rc.1"
    assert opened.manifest is not None and opened.manifest["project"]["version"] == "2.0.0+rc.1"
    assert b'version = "0.1.0"' in opened.files["pyproject.toml"]
    assert "demo v2.0.0+rc.1" in done.stderr
    assert (demo / "pyproject.toml").read_text().count('version = "0.1.0"') == 1


@pytest.mark.parametrize(
    "version", ["", "v1.0", "1 0", "a1", "-1", "1/2", "1" * 41, "1.0\n", "1.0é"]
)
def test_a_bad_project_version_is_refused_and_nothing_is_written(
    demo: Path, keys: dict[str, Path], version: str
) -> None:
    done = build(demo, keys, "--project-version", version)
    assert done.exit_code == 1
    assert json.loads(done.stdout)["error"]["code"] == "bad_version"
    assert not (demo / "dist").exists()


def test_the_longest_version_is_forty_characters(demo: Path, keys: dict[str, Path]) -> None:
    assert build(demo, keys, "--project-version", "1" * 40).exit_code == 0


def test_the_version_can_come_from_the_tag(demo: Path, keys: dict[str, Path]) -> None:
    done = build(demo, keys, "--version-from-tag", "--tag", "v1.4.0")
    assert done.exit_code == 0, done.output
    out = json.loads(done.stdout)
    assert out["output_path"].endswith("demo-1.4.0.tuvlpkg")
    opened = _open(out, keys)
    assert opened.envelope["project_version"] == "1.4.0"
    assert opened.manifest is not None
    assert opened.manifest["source"] == {"tag": "v1.4.0"} and out["source"] == {"tag": "v1.4.0"}


def test_the_version_can_come_from_the_github_tag_build(
    demo: Path, keys: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", "v1.5.0-rc.1")
    out = json.loads(build(demo, keys, "--version-from-tag").stdout)
    assert out["output_path"].endswith("demo-1.5.0-rc.1.tuvlpkg")
    assert out["source"] == {"tag": "v1.5.0-rc.1"}
    explicit = json.loads(build(demo, keys, "--version-from-tag", "--tag", "v1.6.0").stdout)
    assert explicit["output_path"].endswith("demo-1.6.0.tuvlpkg"), "--tag wins over the build's"


@pytest.mark.parametrize(
    ("args", "env", "code"),
    [
        (["--version-from-tag"], {}, "no_tag"),
        (["--version-from-tag"], {"GITHUB_REF_TYPE": "branch", "GITHUB_REF_NAME": "v1"}, "no_tag"),
        (["--version-from-tag", "--tag", "1.4.0"], {}, "bad_tag"),
        (["--version-from-tag", "--tag", "vnext"], {}, "bad_version"),
        (["--version-from-tag", "--tag", "v"], {}, "bad_version"),
        (["--version-from-tag", "--tag", "v" + "1" * 41], {}, "bad_version"),
        (["--version-from-tag", "--project-version", "1.0"], {}, "version_conflict"),
        (
            ["--version-from-tag", "--project-version", "1.0", "--tag", "v1.0"],
            {},
            "version_conflict",
        ),
    ],
)
def test_a_version_from_a_tag_that_cannot_give_one_is_refused(
    demo: Path,
    keys: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    env: dict[str, str],
    code: str,
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    done = build(demo, keys, *args)
    assert done.exit_code == 1
    assert json.loads(done.stdout)["error"]["code"] == code
    assert not (demo / "dist").exists()


def test_a_given_tag_must_be_v_version(demo: Path, keys: dict[str, Path]) -> None:
    done = build(demo, keys, "--tag", "v9.9.9")
    assert done.exit_code == 1
    error = json.loads(done.stdout)["error"]
    assert error["code"] == "tag-not-version"
    assert "v0.1.0, the version in pyproject.toml" in error["message"]
    assert build(demo, keys, "--tag", "v0.1.0").exit_code == 0

    set_by_option = json.loads(
        build(demo, keys, "--tag", "v0.1.0", "--project-version", "3.0").stdout
    )
    assert set_by_option["error"]["code"] == "tag-not-version"
    assert "--project-version" in set_by_option["error"]["message"]
    assert "pyproject.toml" not in set_by_option["error"]["message"]
    assert build(demo, keys, "--tag", "v3.0", "--project-version", "3.0").exit_code == 0


def test_a_plain_ship_on_a_tag_build_does_not_read_the_builds_tag(
    demo: Path, keys: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", "nightly-2026")
    done = build(demo, keys)
    assert done.exit_code == 0
    assert "source" not in json.loads(done.stdout)


@pytest.mark.parametrize("tag", ["v" + "0" * 100, "v0.1.0 "])
def test_a_tag_the_manifest_cannot_hold_is_refused(
    demo: Path, keys: dict[str, Path], tag: str
) -> None:
    done = build(demo, keys, "--tag", tag)
    assert done.exit_code == 1
    assert json.loads(done.stdout)["error"]["code"] == "bad_tag"


def test_without_a_tag_or_git_the_manifest_has_no_source(demo: Path, keys: dict[str, Path]) -> None:
    out = json.loads(build(demo, keys).stdout)
    assert "source" not in out and set(out) == JSON_KEYS
    opened = _open(out, keys)
    assert opened.manifest is not None and "source" not in opened.manifest
    assert "source" not in opened.summary()


def test_a_clean_git_tree_records_its_full_commit(demo: Path, keys: dict[str, Path]) -> None:
    head = gitrepo.init(demo)
    out = json.loads(build(demo, keys).stdout)
    assert out["source"] == {"commit": head} and len(head) == 40
    assert _open(out, keys).manifest["source"] == {"commit": head}  # type: ignore[index]

    gitrepo.git(demo, "tag", "v0.1.0")
    both = json.loads(build(demo, keys, "--tag", "v0.1.0").stdout)
    assert both["source"] == {"commit": head, "tag": "v0.1.0"}


def test_a_dirty_tree_records_no_commit(demo: Path, keys: dict[str, Path]) -> None:
    gitrepo.init(demo)
    (demo / "notes.txt").write_text("not committed\n")
    refused = build(demo, keys)
    assert refused.exit_code == 1 and "uncommitted" in refused.stderr
    out = json.loads(build(demo, keys, "--allow-dirty", "--tag", "v0.1.0").stdout)
    assert out["source"] == {"tag": "v0.1.0"}
    assert "commit" not in _open(out, keys).manifest["source"]  # type: ignore[index]
    plain = json.loads(build(demo, keys, "--allow-dirty").stdout)
    assert "source" not in plain


def test_a_tag_on_another_commit_is_refused(demo: Path, keys: dict[str, Path]) -> None:
    first = gitrepo.init(demo)
    gitrepo.git(demo, "tag", "v0.1.0")
    gitrepo.git(demo, "tag", "-a", "-m", "annotated", "v0.1.1")
    gitrepo.commit(demo, "second")
    done = build(demo, keys, "--tag", "v0.1.0", "--project-version", "0.1.0")
    assert done.exit_code == 1
    error = json.loads(done.stdout)["error"]
    assert error["code"] == "tag-not-commit" and first[:12] in error["message"]
    assert not (demo / "dist").exists()
    annotated = build(demo, keys, "--tag", "v0.1.1", "--project-version", "0.1.1")
    assert json.loads(annotated.stdout)["error"]["code"] == "tag-not-commit"


def test_a_tag_on_head_or_not_yet_made_is_accepted(demo: Path, keys: dict[str, Path]) -> None:
    head = gitrepo.init(demo)
    assert json.loads(build(demo, keys, "--tag", "v0.1.0").stdout)["source"] == {
        "commit": head,
        "tag": "v0.1.0",
    }
    gitrepo.git(demo, "tag", "-a", "-m", "annotated", "v0.1.0")
    assert json.loads(build(demo, keys, "--tag", "v0.1.0").stdout)["source"]["tag"] == "v0.1.0"


def test_a_dirty_tree_still_refuses_a_tag_on_another_commit(
    demo: Path, keys: dict[str, Path]
) -> None:
    gitrepo.init(demo)
    gitrepo.git(demo, "tag", "v0.1.0")
    gitrepo.commit(demo, "second")
    (demo / "notes.txt").write_text("x\n")
    done = build(demo, keys, "--allow-dirty", "--tag", "v0.1.0")
    assert json.loads(done.stdout)["error"]["code"] == "tag-not-commit"


@pytest.mark.parametrize("fmt", ["image", "archive", "both"])
def test_the_version_options_are_for_bundles(demo: Path, fmt: str) -> None:
    for option in (["--project-version", "1.0"], ["--version-from-tag"]):
        done = runner.invoke(app, ["ship", "-d", str(demo), "--format", fmt, *option])
        assert done.exit_code == 2 and "are for --format bundle" in done.output


def test_tag_keeps_naming_the_image_for_the_other_formats(demo: Path) -> None:
    done = runner.invoke(
        app, ["ship", "-d", str(demo), "--format", "image", "--no-image", "--tag", "demo:custom"]
    )
    assert "demo:custom" in done.output
