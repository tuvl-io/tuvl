"""`tuvl ship --format bundle`: fail-closed keys, the stable JSON result and the runtime-only payload."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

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
