"""`tuvl deploy` without --prod sends the working folder to a development sandbox (TUVL-FR-0001).

A fake platform (httpx's mock transport) answers like the client gateway. The other half of the contract, that `--prod`
does what plain `tuvl deploy` did before, is the whole of test_deploy.py, which runs every command with --prod."""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from pathlib import Path

import httpx
import pytest
import typer
from typer.testing import CliRunner

from tuvl.cli import app
from tuvl.contract import presence
from tuvl_insight import approvals, audit
from tuvl_insight.cli import cloud
from tuvl_insight.cli.commands import deploy as deploy_mod
from tuvl_insight.cli.commands import deploy_pack

pytestmark = pytest.mark.requires_insight

runner = CliRunner()
TOKEN = "tvc_0123456789abcdef_" + "A" * 43
URL = "https://platform.test"
REAL_CLIENT = httpx.Client
NO_DEVELOPMENT = (
    "This platform has no development sandboxes. Nothing was deployed. "
    "To deploy the signed bundle as before, run: tuvl deploy --prod"
)
CAPS = {
    "max_archive_bytes": 20971520,
    "max_unpacked_bytes": 104857600,
    "max_files": 5000,
    "max_path_bytes": 255,
    "engines": ["2.3.0b7"],
    "regions": ["north"],
}


@pytest.fixture(autouse=True)
def _a_person_at_a_terminal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(presence, "interactive", lambda: True)
    monkeypatch.setattr(deploy_pack, "_git_candidates", lambda root: None)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for var in (cloud.TOKEN_ENV, cloud.URL_ENV, "TUVL_ADMIN_EMAIL", "TUVL_AGENT_APPROVALS"):
        monkeypatch.delenv(var, raising=False)


class Platform:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.polls = 0
        self.me = {
            "client_id": "0123456789abcdef",
            "label": "ci on github",
            "customer": "Acme Trading",
            "wallet": 20000.0,
            "projects": [],
            "accepts": ["archive", "bundle", "project", "development"],
            "development": CAPS,
        }
        self.refusal: tuple[int, dict] | None = None
        self.final: dict = {
            "id": "ab" * 16,
            "project": "shop",
            "state": "succeeded",
            "step": "done",
            "steps": [
                {"name": s, "detail": "", "at": 1}
                for s in ("receive", "plan", "database", "secrets", "workload", "wake", "push")
            ]
            + [{"name": "apply", "detail": "3 files"}, {"name": "ready", "detail": ""}],
            "message": "",
            "result": {
                "kind": "development",
                "project": "shop",
                "development": {
                    "id": "box-0123456789abcdef",
                    "url": "https://box-0123456789abcdef.example.test/",
                    "state": "ready",
                    "power": "running",
                    "source": "applied",
                    "kept": [],
                },
                "open": "The address is gated.",
            },
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/client/v1/me":
            return httpx.Response(200, json=self.me)
        if path == "/client/v1/projects/shop/development" and request.method == "PUT":
            if self.refusal:
                return httpx.Response(self.refusal[0], json=self.refusal[1])
            return httpx.Response(
                202, json={"id": "ab" * 16, "project": "shop", "state": "running", "steps": []}
            )
        if path == "/client/v1/deployments" and request.method == "POST":
            if self.refusal:
                return httpx.Response(self.refusal[0], json=self.refusal[1])
            return httpx.Response(
                202, json={"id": "cd" * 16, "project": "shop", "state": "running", "steps": []}
            )
        if path.startswith("/client/v1/deployments/"):
            self.polls += 1
            return httpx.Response(200, json=self.final)
        return httpx.Response(404, json={"detail": "Not Found"})

    @property
    def calls(self) -> list[tuple[str, str]]:
        return [(r.method, r.url.path) for r in self.requests]

    @property
    def uploads(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method in ("PUT", "POST")]


@pytest.fixture
def platform(monkeypatch: pytest.MonkeyPatch) -> Platform:
    fake = Platform()
    monkeypatch.setattr(
        cloud.httpx,
        "Client",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(fake.handler), **kw),
    )
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    return fake


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "agents").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "shop"\nversion = "0.1.0"\n')
    (root / "config.yaml").write_text("a: 1\n")
    (root / "agents" / "pick.py").write_text("print(1)\n")
    (root / ".gitignore").write_text(".env\n")
    return root


def run(proj: Path, *args: str, env: dict | None = None, input: str | None = None):
    return runner.invoke(
        app,
        ["deploy", "-d", str(proj), "--url", URL, *args],
        env={cloud.TOKEN_ENV: TOKEN, **(env or {})},
        input=input,
    )


def words(output: str) -> str:
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", output).split())


def form(request: httpx.Request) -> dict[str, tuple[str | None, bytes]]:
    boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
    fields = {}
    for part in request.content.split(b"--" + boundary)[1:-1]:
        head, _, data = part[2:].partition(b"\r\n\r\n")
        name = re.search(rb'; name="([^"]*)"', head)
        filename = re.search(rb'; filename="([^"]*)"', head)
        assert name and data.endswith(b"\r\n")
        fields[name[1].decode()] = (filename[1].decode() if filename else None, data[:-2])
    return fields


def names_in(archive: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        return [m.name for m in tar.getmembers()]


# ---- the platform has no development sandboxes


@pytest.mark.parametrize(
    "accepts",
    [
        pytest.param(None, id="an older platform sends no list"),
        pytest.param(["archive", "ui-upload"], id="a list without the word"),
        pytest.param(["archive", "bundle", "project"], id="a newer list without the word"),
        pytest.param("development", id="a text, not a list"),
        pytest.param([], id="an empty list"),
    ],
)
def test_a_platform_without_development_sandboxes_stops_after_one_question(
    platform: Platform, proj: Path, monkeypatch: pytest.MonkeyPatch, accepts: object
) -> None:
    if accepts is None:
        platform.me.pop("accepts")
    else:
        platform.me["accepts"] = accepts
    platform.me.pop("development")

    def never(*a: object, **k: object) -> None:
        raise AssertionError("the folder was packed")

    monkeypatch.setattr(deploy_pack, "pack", never)
    monkeypatch.setattr(deploy_mod, "_ship", never)
    monkeypatch.setattr(deploy_mod, "_ship_bundle", never)
    done = run(proj)
    assert done.exit_code == 2, done.output
    assert NO_DEVELOPMENT in done.output.replace("\n", "")
    assert platform.calls == [("GET", "/client/v1/me")]
    assert not (proj / ".tuvl").exists()


def test_the_stop_message_is_one_line_a_script_can_match(platform: Platform, proj: Path) -> None:
    platform.me["accepts"] = ["archive"]
    done = run(proj)
    assert NO_DEVELOPMENT in done.output.splitlines()


def test_a_platform_that_names_development_but_no_limits_stops_before_packing(
    platform: Platform, proj: Path
) -> None:
    platform.me["development"] = {"max_files": 5000}
    done = run(proj)
    assert done.exit_code == 2 and "did not state the size limits" in words(done.output)
    assert platform.calls == [("GET", "/client/v1/me")]


# ---- what goes up


def test_the_working_folder_goes_up_with_the_fields_of_the_contract(
    platform: Platform, proj: Path
) -> None:
    (proj / ".env").write_text("SECRET=hunter2")
    done = run(proj)
    assert done.exit_code == 0, done.output
    assert platform.calls[:2] == [
        ("GET", "/client/v1/me"),
        ("PUT", "/client/v1/projects/shop/development"),
    ]
    request = platform.uploads[0]
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    fields = form(request)
    archive = fields["archive"][1]
    assert fields["archive"][0] == "source.tar.gz"
    assert fields["sha256"][1].decode() == hashlib.sha256(archive).hexdigest()
    assert fields["files"][1] == b"4"
    assert int(fields["unpacked_bytes"][1]) > 0
    assert fields["plan"][1] == b"hobby" and "region" not in fields
    assert fields["engine"][1].decode().strip()
    assert names_in(archive) == [".gitignore", "agents/pick.py", "config.yaml", "pyproject.toml"]
    assert b"hunter2" not in request.content


def test_the_engine_is_the_version_the_project_is_locked_to(platform: Platform, proj: Path) -> None:
    (proj / "tuvl.lock").write_text("tuvl: 2.3.0b7\n")
    run(proj, "--plan", "standard", "--region", "north")
    fields = form(platform.uploads[0])
    assert fields["engine"][1] == b"2.3.0b7"
    assert fields["plan"][1] == b"standard" and fields["region"][1] == b"north"


def test_the_same_folder_twice_sends_the_same_archive(platform: Platform, proj: Path) -> None:
    run(proj)
    run(proj)
    first, second = (form(r) for r in platform.uploads)
    assert first["archive"][1] == second["archive"][1]
    assert first["sha256"] == second["sha256"]


def test_environment_files_and_key_files_never_go_up(platform: Platform, proj: Path) -> None:
    (proj / ".env").write_text("A=1")  # ignored by the folder's .gitignore
    (proj / ".env.example").write_text("A=")
    (proj / "node_modules").mkdir()
    (proj / "node_modules" / "x.js").write_text("x")
    (proj / "note.txt").write_text("hello")
    (proj / "link").symlink_to(proj / "note.txt")
    done = run(proj)
    assert done.exit_code == 0, done.output
    assert names_in(form(platform.uploads[0])["archive"][1]) == [
        ".gitignore",
        "agents/pick.py",
        "config.yaml",
        "note.txt",
        "pyproject.toml",
    ]
    assert "Symbolic links are never sent; skipped: link" in words(done.output)


@pytest.mark.parametrize("name", [".env", ".env.production", "tls.key", "deploy/server.pem"])
def test_a_secret_that_nothing_ignores_stops_the_command_and_is_named(
    platform: Platform, proj: Path, name: str
) -> None:
    (proj / ".gitignore").write_text("*.log\n")
    target = proj / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("SECRET=hunter2")
    done = run(proj)
    assert done.exit_code == 2, done.output
    assert name in words(done.output) and "Nothing was deployed" in words(done.output)
    assert "hunter2" not in done.output
    assert platform.uploads == []


def test_over_a_cap_it_stops_before_the_upload_and_prints_the_largest_folders(
    platform: Platform, proj: Path
) -> None:
    for i in range(12):
        (proj / "data").mkdir(exist_ok=True)
        (proj / "data" / f"{i}.csv").write_text("x" * 100)
    platform.me["development"] = {**CAPS, "max_files": 10}
    done = run(proj)
    assert done.exit_code == 2, done.output
    assert "at most 10" in words(done.output) and "data/" in done.output
    assert platform.uploads == []


def test_the_follow_output_prints_the_steps_the_address_the_state_and_the_two_notes(
    platform: Platform, proj: Path
) -> None:
    done = run(proj)
    assert done.exit_code == 0, done.output
    out = words(done.output)
    for step in ("receive", "database", "push", "apply", "ready"):
        assert step in out
    assert "https://box-0123456789abcdef.example.test/" in out and "State: ready" in out
    assert "opens only through a link from the platform's administrator or the team's tool" in out
    assert "Only the packages that the engine image has are available in the sandbox" in out
    assert platform.polls >= 1


def test_files_kept_aside_by_the_refresh_are_listed_escaped(platform: Platform, proj: Path) -> None:
    platform.final["result"]["development"]["kept"] = [
        "agents/edited.py",
        "evil\x1b[2J\nname.txt",
        "bidi\u202eexe.txt",
        7,
    ]
    done = run(proj)
    assert done.exit_code == 0, done.output
    assert "\x1b" not in done.output and "\u202e" not in done.output
    assert "agents/edited.py" in done.output
    assert "evil\\x1b[2J\\x0aname.txt" in done.output and "bidi\\u202eexe.txt" in done.output
    assert "3 files changed in the sandbox" in words(done.output)


def test_what_the_platform_says_in_a_step_an_address_or_a_refusal_is_printed_escaped(
    platform: Platform, proj: Path
) -> None:
    platform.final["steps"][0]["detail"] = "x\x1b]0;title\x07y"
    platform.final["result"]["development"]["url"] = "https://a.test/\x1b[31m"
    done = run(proj)
    assert "\x1b" not in done.output and "\x07" not in done.output
    assert "\\x1b]0;title\\x07y" in done.output and "https://a.test/\\x1b[31m" in done.output


def test_who_the_platform_says_you_are_is_printed_escaped(platform: Platform, proj: Path) -> None:
    platform.me["label"] = "ci\x1b[2Jon github"
    done = run(proj)
    assert "\x1b" not in done.output and "ci\\x1b[2Jon github" in done.output


def test_a_refusal_of_the_platform_is_printed_escaped_and_ends_with_exit_1(
    platform: Platform, proj: Path
) -> None:
    platform.refusal = (402, {"detail": "no credit for \x1b[31mshop\x1b[0m", "code": "no-credit"})
    done = run(proj)
    assert done.exit_code == 1
    assert "\x1b" not in done.output and "no credit for \\x1b[31mshop\\x1b[0m" in done.output


def test_a_failed_job_ends_with_its_reason_escaped(platform: Platform, proj: Path) -> None:
    platform.final = {
        **platform.final,
        "state": "failed",
        "step": "failed",
        "message": "apply\x1b[1m",
    }
    done = run(proj)
    assert done.exit_code == 1
    assert "The development deploy failed: apply\\x1b[1m" in words(done.output)


def test_no_follow_returns_after_the_upload(platform: Platform, proj: Path) -> None:
    done = run(proj, "--no-follow")
    assert done.exit_code == 0 and "started" in done.output
    assert platform.polls == 0


# ---- the options, and what implies production


@pytest.mark.parametrize(
    "option",
    [
        ["--hostname", "shop.example.test"],
        ["--sign-key", "env:KEY"],
        ["--ui", "ui"],
        ["--no-ui"],
        ["--ui-only"],
        ["--admin-email", "a@example.test"],
        ["--no-admin"],
        ["--set-hostname", "x.example.test"],
        ["--check-dns"],
        ["--project", "shop"],
        ["--allow-dirty"],
        ["--allow-incomplete"],
        ["--strict"],
    ],
)
def test_an_option_that_only_a_production_deploy_reads_is_refused_in_a_development_deploy(
    platform: Platform, proj: Path, option: list[str]
) -> None:
    done = run(proj, *option)
    assert done.exit_code == 2, done.output
    assert "production deploy" in words(done.output) and "--prod" in words(done.output)
    assert platform.requests == []


def test_an_administrator_email_from_the_environment_is_not_a_reason_to_refuse(
    platform: Platform, proj: Path
) -> None:
    done = run(proj, env={"TUVL_ADMIN_EMAIL": "boss@example.test"})
    assert done.exit_code == 0, done.output
    assert b"boss@example.test" not in platform.uploads[0].content


def test_region_cannot_be_combined_with_what_only_renames_or_checks(
    platform: Platform, proj: Path
) -> None:
    for other in ("--check-dns", "--ui-only"):
        done = run(proj, "--prod", other, "--region", "north")
        assert done.exit_code == 2 and "--region names where a deploy goes" in words(done.output)
    assert platform.requests == []


def test_a_region_the_platform_does_not_list_stops_before_packing(
    platform: Platform, proj: Path
) -> None:
    done = run(proj, "--region", "elsewhere")
    assert done.exit_code == 2 and "(it has: north)" in words(done.output)
    assert platform.uploads == []


@pytest.mark.parametrize("kind", ["--archive", "--bundle"])
def test_archive_and_bundle_mean_production(
    platform: Platform, proj: Path, tmp_path: Path, kind: str
) -> None:
    platform.me = {k: v for k, v in platform.me.items() if k != "development"}
    platform.me["accepts"] = ["archive", "ui-upload"]
    file = tmp_path / "given.tar.gz"
    with tarfile.open(file, "w:gz") as tar:
        data = json.dumps({"project": "shop"}).encode()
        info = tarfile.TarInfo("shop-0.1.0/BUILD-INFO.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    if kind == "--archive":
        done = run(proj, kind, str(file), "--no-admin", "--no-ui")
        assert done.exit_code == 0, done.output
        assert ("POST", "/client/v1/deployments") in platform.calls
    else:
        done = run(proj, kind, str(file))
        assert (
            done.exit_code == 2
        )  # not a bundle: refused as before, never sent as a development upload
    assert not any(p.endswith("/development") for _, p in platform.calls)


def test_login_and_logout_need_no_production_flag(platform: Platform, proj: Path) -> None:
    done = run(proj, "--login", "--token-stdin", input=TOKEN)
    assert done.exit_code == 0 and "Saved" in done.output
    assert run(proj, "--logout").exit_code == 0


# ---- an agent waits for a person, and what a person approved is exactly one kind of deploy


def _person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr("tuvl_insight.cli.commands.spec._who", lambda _p: "Pat <pat@example.com>")


def _approve(code: str, proj: Path, monkeypatch: pytest.MonkeyPatch):
    approve = typer.Typer()
    approve.command()(deploy_mod.approve_cmd)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr("tuvl_insight.cli.commands.spec._who", lambda _p: "Pat <pat@example.com>")
    done = runner.invoke(approve, [code, "-d", str(proj)], input="y\n")
    assert done.exit_code == 0, done.output
    monkeypatch.setenv("CLAUDECODE", "1")


def _waiting(proj: Path) -> dict:
    records = sorted((proj / deploy_mod.KEEP_DIR).glob("*.json"))
    assert records
    return json.loads(records[-1].read_text())


def test_an_agent_waits_for_a_person_and_deploys_once_after_the_approval(
    platform: Platform, proj: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    waiting = run(proj)
    assert waiting.exit_code == deploy_mod.WAITING, waiting.output
    assert platform.uploads == []
    held = _waiting(proj)
    assert held["action"] == deploy_mod.ACTION_DEVELOPMENT
    assert "development sandbox" in held["what"] and held["target"] == URL
    code = approvals.short(held["digest"])
    assert not list((proj / deploy_mod.KEEP_DIR).glob("*.tar.gz"))
    assert "--archive" not in words(waiting.output) and "--bundle" not in words(waiting.output)
    assert f"tuvl approve deploy {code}" in words(waiting.output)

    _approve(code, proj, monkeypatch)
    done = run(proj)
    assert done.exit_code == 0, done.output
    assert [m for m, _ in platform.calls if m == "PUT"] == ["PUT"]
    again = run(proj)
    assert again.exit_code == deploy_mod.WAITING
    assert [m for m, _ in platform.calls if m == "PUT"] == ["PUT"]


def test_a_changed_folder_needs_a_new_approval(
    platform: Platform, proj: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    run(proj)
    _approve(approvals.short(_waiting(proj)["digest"]), proj, monkeypatch)
    (proj / "config.yaml").write_text("a: 2\n")
    assert run(proj).exit_code == deploy_mod.WAITING
    assert platform.uploads == []


def test_an_approval_for_a_development_deploy_cannot_start_a_production_deploy(
    platform: Platform, proj: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    run(proj)
    dev = _waiting(proj)
    _approve(approvals.short(dev["digest"]), proj, monkeypatch)
    assert approvals.find(proj, deploy_mod.ACTION_DEVELOPMENT, dev["digest"], URL) is not None

    platform.me = {k: v for k, v in platform.me.items() if k != "development"}
    platform.me["accepts"] = ["archive", "ui-upload"]
    archive = tmp_path / "shop-0.1.0.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        data = json.dumps({"project": "shop"}).encode()
        info = tarfile.TarInfo("shop-0.1.0/BUILD-INFO.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    args = ("--prod", "--archive", str(archive), "--no-admin", "--no-ui")
    stopped = run(proj, *args)
    assert stopped.exit_code == deploy_mod.WAITING, stopped.output
    assert not any(m in ("PUT", "POST") for m, _ in platform.calls)


def test_an_approval_for_a_production_deploy_cannot_start_a_development_deploy(
    platform: Platform, proj: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "shop-0.1.0.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        data = json.dumps({"project": "shop"}).encode()
        info = tarfile.TarInfo("shop-0.1.0/BUILD-INFO.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    monkeypatch.setenv("CLAUDECODE", "1")
    platform.me["accepts"] = ["archive", "ui-upload"]
    prod = ("--prod", "--archive", str(archive), "--no-admin", "--no-ui")
    assert run(proj, *prod).exit_code == deploy_mod.WAITING
    held = _waiting(proj)
    assert held["action"] == deploy_mod.ACTION_PRODUCTION
    _approve(approvals.short(held["digest"]), proj, monkeypatch)

    platform.me["accepts"] = ["archive", "development"]
    stopped = run(proj)
    assert stopped.exit_code == deploy_mod.WAITING, stopped.output
    assert platform.uploads == []
    assert run(proj, *prod).exit_code == 0  # the production approval is still good for production


def test_neither_the_action_nor_the_digest_alone_carries_an_approval_across(
    platform: Platform, proj: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    run(proj)
    dev_digest = _waiting(proj)["digest"]
    approvals.record(proj, deploy_mod.ACTION_PRODUCTION, dev_digest, URL, by="Pat")
    assert run(proj).exit_code == deploy_mod.WAITING

    packed = deploy_pack.pack(proj, deploy_pack.Limits.from_platform(CAPS))
    prod_digest = deploy_mod.deploy_digest(
        packed.data, None, plan="hobby", hostname="", admin_email=""
    )
    assert prod_digest != dev_digest
    assert prod_digest != deploy_mod._development_digest(
        packed, slug="shop", engine="x", plan="hobby", region=""
    )
    approvals.record(proj, deploy_mod.ACTION_DEVELOPMENT, prod_digest, URL, by="Pat")
    assert approvals.find(proj, deploy_mod.ACTION_PRODUCTION, prod_digest, URL) is None
    assert platform.uploads == []


def test_a_development_digest_covers_the_folder_the_engine_the_plan_and_the_region() -> None:
    packed = deploy_pack.Packed(data=b"a", sha256="1" * 64, files=1, unpacked_bytes=1)
    other = deploy_pack.Packed(data=b"b", sha256="2" * 64, files=1, unpacked_bytes=1)
    base = deploy_mod._development_digest(packed, slug="shop", engine="1", plan="hobby", region="")
    for changed in (
        deploy_mod._development_digest(other, slug="shop", engine="1", plan="hobby", region=""),
        deploy_mod._development_digest(packed, slug="shop", engine="2", plan="hobby", region=""),
        deploy_mod._development_digest(packed, slug="shop", engine="1", plan="standard", region=""),
        deploy_mod._development_digest(packed, slug="shop", engine="1", plan="hobby", region="n"),
        deploy_mod._development_digest(packed, slug="other", engine="1", plan="hobby", region=""),
    ):
        assert changed != base


def test_a_person_who_handed_deploy_to_their_agent_lets_it_send_a_development_deploy(
    platform: Platform, proj: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("TUVL_AGENT_APPROVALS", "deploy")
    monkeypatch.setattr(
        "tuvl_insight.cli.commands.spec._identity", lambda _p: "Pat <pat@example.com>"
    )
    done = run(proj)
    assert done.exit_code == 0, done.output
    event = [e for e in audit.read_events(proj) if e["kind"] == "action.approved"][-1]
    assert event["refs"]["action"] == deploy_mod.ACTION_DEVELOPMENT


def test_a_waiting_record_of_an_unknown_action_is_not_approved(
    platform: Platform, proj: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    run(proj)
    record = next((proj / deploy_mod.KEEP_DIR).glob("*.json"))
    held = json.loads(record.read_text())
    record.write_text(json.dumps({**held, "action": "spec"}))
    approve = typer.Typer()
    approve.command()(deploy_mod.approve_cmd)
    _person(monkeypatch)
    done = runner.invoke(approve, [approvals.short(held["digest"]), "-d", str(proj)], input="y\n")
    assert done.exit_code == 1 and "does not know" in words(done.output)
    assert approvals.find(proj, "spec", held["digest"], URL) is None


# ---- the region of a deploy (TUVL-FR-0001)


def given_archive(tmp_path: Path) -> Path:
    file = tmp_path / "given.tar.gz"
    with tarfile.open(file, "w:gz") as tar:
        data = json.dumps({"project": "shop"}).encode()
        info = tarfile.TarInfo("shop-0.1.0/BUILD-INFO.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return file


def region_of(request: httpx.Request) -> bytes | None:
    found = form(request).get("region")
    return found[1] if found else None


def production(platform: Platform, proj: Path, tmp_path: Path, *args: str, **kw):
    platform.me = {k: v for k, v in platform.me.items() if k != "development"}
    platform.me["accepts"] = ["archive", "ui-upload"]
    return run(
        proj,
        "--prod",
        "--archive",
        str(given_archive(tmp_path)),
        "--no-admin",
        "--no-ui",
        *args,
        **kw,
    )


def set_region(proj: Path, name: str) -> None:
    (proj / "config.yaml").write_text(
        f"kind: ProjectConfig\nspec:\n  deploy:\n    region: {name}\n"
    )


def test_the_region_flag_is_sent_as_the_field_region_by_both_kinds(
    platform: Platform, proj: Path, tmp_path: Path
) -> None:
    assert run(proj, "--region", "north").exit_code == 0
    assert region_of(platform.uploads[0]) == b"north"
    assert production(platform, proj, tmp_path, "--region", "north").exit_code == 0
    assert region_of(platform.uploads[1]) == b"north"


def test_the_projects_own_setting_is_used_when_there_is_no_flag(
    platform: Platform, proj: Path, tmp_path: Path
) -> None:
    set_region(proj, "south-2")
    platform.me["development"] = {**CAPS, "regions": ["south-2"]}
    assert run(proj).exit_code == 0
    assert region_of(platform.uploads[0]) == b"south-2"
    assert production(platform, proj, tmp_path).exit_code == 0
    assert region_of(platform.uploads[1]) == b"south-2"


def test_the_flag_wins_over_the_projects_setting(
    platform: Platform, proj: Path, tmp_path: Path
) -> None:
    set_region(proj, "south-2")
    platform.me["development"] = {**CAPS, "regions": ["north", "south-2"]}
    assert run(proj, "--region", "north").exit_code == 0
    assert region_of(platform.uploads[0]) == b"north"
    assert production(platform, proj, tmp_path, "--region", "north").exit_code == 0
    assert region_of(platform.uploads[1]) == b"north"


def test_without_a_region_no_field_is_sent_so_older_platforms_keep_working(
    platform: Platform, proj: Path, tmp_path: Path
) -> None:
    (proj / "config.yaml").write_text("kind: ProjectConfig\nspec:\n  ui:\n    dir: ui\n")
    assert run(proj).exit_code == 0
    assert production(platform, proj, tmp_path).exit_code == 0
    assert all(region_of(r) is None for r in platform.uploads) and len(platform.uploads) == 2


@pytest.mark.parametrize("name", ["North", "1north", "no_rth", "no rth", "-north", "a" * 41, ""])
def test_a_bad_region_name_is_refused_before_anything_is_sent(
    platform: Platform, proj: Path, tmp_path: Path, name: str
) -> None:
    for extra in ((), ("--prod",)):
        done = run(proj, *extra, "--region", name)
        assert done.exit_code == 2, done.output
        out = words(done.output)
        assert "lower case letters, digits and hyphens" in out and "at most 40 characters" in out
    assert platform.requests == []


def test_the_longest_name_the_rule_allows_is_sent(platform: Platform, proj: Path) -> None:
    name = "a" + "b" * 39
    platform.me["development"] = {**CAPS, "regions": [name]}
    assert run(proj, "--region", name).exit_code == 0
    assert region_of(platform.uploads[0]) == name.encode()


def test_a_bad_setting_in_config_yaml_is_refused_naming_the_setting(
    platform: Platform, proj: Path
) -> None:
    set_region(proj, "Bad_Name")
    done = run(proj)
    assert done.exit_code == 2 and "spec.deploy.region in config.yaml" in words(done.output)
    assert platform.requests == []
    assert (
        run(proj, "--region", "north").exit_code == 0
    )  # the flag wins and the bad setting is not read


def test_a_region_in_the_setting_does_not_touch_a_rename_or_a_name_check(
    platform: Platform, proj: Path
) -> None:
    set_region(proj, "Bad_Name")
    done = run(proj, "--prod", "--check-dns")
    assert "region" not in words(done.output)


@pytest.mark.parametrize("kind", ["development", "production"])
def test_a_region_the_platform_refuses_stops_with_its_reason_and_its_list(
    platform: Platform, proj: Path, tmp_path: Path, kind: str
) -> None:
    platform.refusal = (
        422,
        {
            "detail": "no such region: moon",
            "code": "unknown-region",
            "regions": ["north", "south-2", "bad\x1b[31m"],
        },
    )
    platform.me["development"] = {**CAPS, "regions": ["moon"]}
    if kind == "development":
        done = run(proj, "--region", "moon")
    else:
        done = production(platform, proj, tmp_path, "--region", "moon")
    assert done.exit_code == 1, done.output
    out = words(done.output)
    assert "no such region: moon" in out
    assert "Regions on offer: north, south-2, bad\\x1b[31m." in out and "\x1b" not in done.output
    assert platform.polls == 0 and len(platform.uploads) == 1


def test_a_refusal_without_a_list_prints_only_its_reason(platform: Platform, proj: Path) -> None:
    platform.refusal = (422, {"detail": "this region is not offered", "code": "region-not-offered"})
    platform.me["development"] = {**CAPS, "regions": ["moon"]}
    done = run(proj, "--region", "moon")
    assert done.exit_code == 1
    assert "this region is not offered" in words(done.output) and "on offer" not in done.output


def test_a_region_is_part_of_what_an_approval_covers(proj: Path) -> None:
    base = deploy_mod.deploy_digest(b"a", None, plan="hobby", hostname="", admin_email="")
    assert base == deploy_mod.deploy_digest(
        b"a", None, plan="hobby", hostname="", admin_email="", region=""
    )
    assert base != deploy_mod.deploy_digest(
        b"a", None, plan="hobby", hostname="", admin_email="", region="north"
    )


def test_tuvl_lint_project_reports_a_bad_region_setting(tmp_path: Path) -> None:
    from tuvl_insight.cli.commands.validate import ValidateResult, _validate_project_config

    set_region(tmp_path, "Bad_Name")
    result = ValidateResult()
    _validate_project_config(tmp_path, result)
    assert any("spec.deploy.region" in str(issue) for issue in result.errors)
    set_region(tmp_path, "north")
    clean = ValidateResult()
    _validate_project_config(tmp_path, clean)
    assert not clean.errors
