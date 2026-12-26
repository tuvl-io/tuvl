"""`tuvl publish`: a signed bundle goes to a host's version store with a publish key; nothing is deployed and no approval is asked."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from tests.insight.cli import gitrepo
from tuvl.bundle import collector, crypto, packer, verifier
from tuvl.cli import app
from tuvl_insight.cli import cloud
from tuvl_insight.cli.commands import publish

runner = CliRunner()
TOKEN = "tvp_0123456789abcdef_" + "A" * 43
URL = "https://host.test"
REAL_CLIENT = httpx.Client
GITHUB = (
    "GITHUB_REF_TYPE",
    "GITHUB_REF_NAME",
    "GITHUB_SHA",
    "GITHUB_SERVER_URL",
    "GITHUB_REPOSITORY",
    "GITHUB_RUN_ID",
)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for var in (
        publish.TOKEN_ENV,
        cloud.URL_ENV,
        cloud.TOKEN_ENV,
        "TUVL_BUNDLE_SIGN_KEY",
        "TUVL_BUNDLE_ENCRYPT_TO",
        *GITHUB,
    ):
        monkeypatch.delenv(var, raising=False)


class FakeHost:
    """The host's publish endpoint: records each request and answers as told."""

    def __init__(self) -> None:
        self.private, public = crypto.generate_encrypt_keypair()
        self.public = crypto.b64e(public)
        self.requests: list[httpx.Request] = []
        self.answer: tuple[int, dict] | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.answer:
            return httpx.Response(self.answer[0], json=self.answer[1])
        return httpx.Response(
            201,
            json={
                "project": request.url.path.split("/")[4],
                "version": "0.1.0",
                "state": "stored",
                "content_sha256": "ab" * 32,
                "migrations": ["0001_init.sql"],
            },
        )

    def form(self) -> dict[str, tuple[str | None, bytes]]:
        (request,) = self.requests
        boundary = request.headers["content-type"].split("boundary=")[1].encode()
        fields: dict[str, tuple[str | None, bytes]] = {}
        for part in request.content.split(b"--" + boundary)[1:-1]:
            head, _, body = part.strip(b"\r\n").partition(b"\r\n\r\n")
            text = head.decode()
            name = text.split('name="')[1].split('"')[0]
            filename = text.split('filename="')[1].split('"')[0] if "filename=" in text else None
            fields[name] = (filename, body)
        return fields


@pytest.fixture
def host(monkeypatch):
    h = FakeHost()
    monkeypatch.setattr(
        publish.httpx,
        "Client",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(h.handler), **kw),
    )
    return h


@pytest.fixture
def sign_key(tmp_path):
    private, public = crypto.generate_sign_keypair()
    path = tmp_path / "sign.key"
    path.write_text(crypto.b64e(private) + "\n")
    return path, private, public


@pytest.fixture
def demo(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr("tuvl_insight.coding_agents.detect", lambda *a, **k: [])
    monkeypatch.setattr("tuvl_insight.shipgate.uv_lock_current", lambda project: None)
    done = runner.invoke(
        app, ["init", str(tmp_path / "demo"), "--sample", "-y", "--preset", "ollama", "--no-git"]
    )
    assert done.exit_code == 0, done.output
    (tmp_path / "demo" / "uv.lock").write_text("version = 1\n")
    return tmp_path / "demo"


@pytest.fixture
def never_built(monkeypatch):
    def fail(*a, **k):
        raise AssertionError("nothing may be built")

    monkeypatch.setattr(publish, "_build", fail)


def run(*args, env=None, input=None):
    return runner.invoke(app, ["publish", *args], env=env, input=input)


def made_bundle(
    tmp_path: Path, private: bytes, recipient: bytes | None, version: str = "0.1.0"
) -> Path:
    project = tmp_path / "mini"
    project.mkdir(exist_ok=True)
    (project / "pyproject.toml").write_text(f'[project]\nname = "shop"\nversion = "{version}"\n')
    (project / "tuvl.lock").write_text("tuvl: 2.2.0\n")
    packed = packer.pack(
        collector.collect(project, require_uv_lock=False, ui_dir=False),
        project=collector.project_info(project),
        tuvl_version="2.2.0",
        extras=[],
        sign_key=private,
        encrypt_to=recipient,
        recipient_key_id="host-2026-12" if recipient else None,
    )
    path = tmp_path / f"shop-{version}.tuvlpkg"
    path.write_bytes(packed.data)
    return path


def test_a_tag_build_sends_a_bundle_signed_by_you_and_encrypted_to_the_host_and_deploys_nothing(
    host, demo, sign_key, tmp_path
):
    key_file, private, public = sign_key
    (tmp_path / "host.pub").write_text(host.public)
    github = {
        "GITHUB_REF_TYPE": "tag",
        "GITHUB_REF_NAME": "v0.1.0",
        "GITHUB_SHA": "c0ffee" * 6 + "abcd",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "acme/demo",
        "GITHUB_RUN_ID": "42",
    }
    res = run(
        "-d", str(demo), "--url", URL, "--sign-key", str(key_file),
        "--encrypt-to", str(tmp_path / "host.pub"), "--recipient-key-id", "host-2026-12",
        env={publish.TOKEN_ENV: TOKEN, **github},
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    (request,) = host.requests
    assert (request.method, request.url.path) == ("POST", "/client/v1/projects/demo/versions")
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    fields = host.form()
    assert {k: v[1].decode() for k, v in fields.items() if k != "bundle"} == {
        "tag": "v0.1.0",
        "commit": github["GITHUB_SHA"],
        "repository": "github.com/acme/demo",
        "ci_run": "https://github.com/acme/demo/actions/runs/42",
    }
    name, data = fields["bundle"]
    opened = verifier.verify(data, verify_key=public, decrypt_key=host.private)
    assert (
        name == "demo-0.1.0.tuvlpkg"
        and opened.envelope["encryption"]["recipient_key_id"] == "host-2026-12"
    )
    assert "Published demo 0.1.0" in res.output and "Nothing was deployed" in res.output
    assert "sha256:" + "ab" * 32 in res.output and "0001_init.sql" in res.output
    assert TOKEN not in res.output and crypto.b64e(private) not in res.output
    assert not (demo / ".tuvl" / "approvals").exists(), "publishing asks for no approval"


def test_a_tag_that_is_not_v_version_is_refused_before_anything_is_built_or_sent(
    host, demo, never_built
):
    res = run("-d", str(demo), "--url", URL, "--tag", "v9.9.9", env={publish.TOKEN_ENV: TOKEN})
    assert res.exit_code == 1 and not host.requests
    assert "tag-not-version" in res.output and "v0.1.0" in res.output


def test_a_branch_build_sends_no_tag(monkeypatch):
    monkeypatch.setenv("GITHUB_REF_TYPE", "branch")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    assert publish.source_of(None, None, None, None)["tag"] == ""
    assert publish.source_of("v1.0.0", "abc", "r", "u") == {
        "tag": "v1.0.0",
        "commit": "abc",
        "repository": "r",
        "ci_run": "u",
    }


def test_without_a_publish_key_or_an_address_nothing_is_built_or_sent(host, demo, never_built):
    res = run("-d", str(demo), "--url", URL)
    assert res.exit_code == 1 and "no-token" in res.output and publish.TOKEN_ENV in res.output
    res = run("-d", str(demo), env={publish.TOKEN_ENV: TOKEN})
    assert res.exit_code == 1 and "no-url" in res.output, "there is no default host"
    res = run("-d", str(demo), "--url", URL, env={publish.TOKEN_ENV: cloud.TOKEN_RE.pattern})
    assert res.exit_code == 1 and "bad-token" in res.output
    client_token = "tvc_0123456789abcdef_" + "A" * 43
    res = run("-d", str(demo), "--url", URL, env={publish.TOKEN_ENV: client_token})
    assert res.exit_code == 1 and "not a publish key" in " ".join(res.output.split())
    assert not host.requests


def test_plain_http_to_another_machine_is_refused(host, demo, never_built):
    res = run("-d", str(demo), "--url", "http://host.test", env={publish.TOKEN_ENV: TOKEN})
    assert res.exit_code == 1 and "plain http" in res.output and not host.requests


def test_there_is_no_option_that_takes_the_publish_key_as_an_argument():
    import inspect

    assert not [
        p
        for p in inspect.signature(publish.publish_cmd).parameters
        if "token" in p and p != "token_stdin"
    ]


def test_a_bundle_file_is_sent_unchanged_with_the_key_piped_in(
    host, sign_key, tmp_path, never_built, monkeypatch
):
    _, private, _ = sign_key
    bundle = made_bundle(
        tmp_path, private, crypto.b64d(host.public, size=crypto.KEY_BYTES, what="key")
    )
    monkeypatch.setenv(cloud.URL_ENV, URL)
    res = run("--bundle", str(bundle), "--token-stdin", "--tag", "v0.1.0", input=TOKEN + "\n")
    assert res.exit_code == 0, res.output
    assert host.requests[0].url.path == "/client/v1/projects/shop/versions"
    assert host.form()["bundle"] == ("shop-0.1.0.tuvlpkg", bundle.read_bytes())


def test_a_bundle_file_is_checked_before_it_is_sent(host, sign_key, tmp_path, never_built):
    _, private, _ = sign_key
    env = {publish.TOKEN_ENV: TOKEN}
    plain = made_bundle(tmp_path, private, None)
    res = run("--bundle", str(plain), "--url", URL, env=env)
    assert res.exit_code == 1 and "not-encrypted" in res.output
    junk = tmp_path / "junk.tuvlpkg"
    junk.write_bytes(b"not a bundle")
    res = run("--bundle", str(junk), "--url", URL, env=env)
    assert res.exit_code == 1 and "bad-bundle" in res.output
    good = made_bundle(
        tmp_path, private, crypto.b64d(host.public, size=crypto.KEY_BYTES, what="key"), "0.2.0"
    )
    res = run("--bundle", str(good), "--url", URL, "--tag", "v0.1.0", env=env)
    assert res.exit_code == 1 and "tag-not-version" in res.output
    res = run("--bundle", str(good), "--url", URL, "--sign-key", "k", env=env)
    assert res.exit_code == 1 and "usage" in res.output
    assert not host.requests


def build_args(tmp_path, host, key_file):
    (tmp_path / "host.pub").write_text(host.public)
    return [
        "--url", URL, "--sign-key", str(key_file),
        "--encrypt-to", str(tmp_path / "host.pub"), "--recipient-key-id", "host-2026-12",
    ]  # fmt: skip


def test_project_version_sets_the_version_of_the_bundle_that_is_sent(
    host, demo, sign_key, tmp_path
):
    key_file, _, public = sign_key
    res = run(
        "-d", str(demo), *build_args(tmp_path, host, key_file), "--project-version", "4.2.0+build.7",
        env={publish.TOKEN_ENV: TOKEN},
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    name, data = host.form()["bundle"]
    opened = verifier.verify(data, verify_key=public, decrypt_key=host.private)
    assert name == "demo-4.2.0+build.7.tuvlpkg"
    assert opened.envelope["project_version"] == "4.2.0+build.7"
    assert opened.manifest["project"]["version"] == "4.2.0+build.7"  # type: ignore[index]
    assert "Sending demo 4.2.0+build.7" in res.output


def test_version_from_tag_takes_the_version_from_the_github_tag(host, demo, sign_key, tmp_path):
    key_file, _, public = sign_key
    github = {"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v7.1.0", "GITHUB_SHA": "ab" * 20}
    res = run(
        "-d", str(demo), *build_args(tmp_path, host, key_file), "--version-from-tag",
        env={publish.TOKEN_ENV: TOKEN, **github},
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    fields = host.form()
    assert fields["tag"][1] == b"v7.1.0" and fields["bundle"][0] == "demo-7.1.0.tuvlpkg"
    opened = verifier.verify(fields["bundle"][1], verify_key=public, decrypt_key=host.private)
    assert opened.envelope["project_version"] == "7.1.0"
    assert opened.manifest["source"] == {"tag": "v7.1.0"}  # type: ignore[index]


def test_version_from_tag_with_tag_given(host, demo, sign_key, tmp_path):
    key_file, _, _ = sign_key
    res = run(
        "-d", str(demo), *build_args(tmp_path, host, key_file), "--version-from-tag", "--tag", "v1.0.1",
        env={publish.TOKEN_ENV: TOKEN},
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    assert host.form()["bundle"][0] == "demo-1.0.1.tuvlpkg"


@pytest.mark.parametrize(
    ("args", "env", "code"),
    [
        (["--version-from-tag"], {}, "no_tag"),
        (
            ["--version-from-tag"],
            {"GITHUB_REF_TYPE": "branch", "GITHUB_REF_NAME": "v1.0"},
            "no_tag",
        ),
        (["--version-from-tag", "--tag", "1.0"], {}, "bad_tag"),
        (["--version-from-tag", "--tag", "v1 0"], {}, "bad_version"),
        (["--project-version", "v1.0"], {}, "bad_version"),
        (["--project-version", "1." * 21], {}, "bad_version"),
        (
            ["--project-version", "1.0", "--version-from-tag", "--tag", "v1.0"],
            {},
            "version_conflict",
        ),
        (["--project-version", "1.0", "--tag", "v0.1.0"], {}, "tag-not-version"),
    ],
)
def test_a_version_that_cannot_be_used_is_refused_before_anything_is_built_or_sent(
    host, demo, never_built, args, env, code
):
    res = run("-d", str(demo), "--url", URL, *args, env={publish.TOKEN_ENV: TOKEN, **env})
    assert res.exit_code == 1 and not host.requests
    assert f"({code})" in res.output, res.output


def test_a_tag_that_does_not_match_a_version_from_an_option_says_so(host, demo, never_built):
    res = run(
        "-d", str(demo), "--url", URL, "--project-version", "5.0.0", "--tag", "v0.1.0",
        env={publish.TOKEN_ENV: TOKEN},
    )  # fmt: skip
    flat = " ".join(res.output.split())
    assert "The tag v0.1.0 is not v5.0.0, the version given with --project-version" in flat
    assert "pyproject.toml" not in flat


def test_the_manifest_commit_is_sent_when_nothing_else_names_one(host, demo, sign_key, tmp_path):
    key_file, _, _ = sign_key
    head = gitrepo.init(demo)
    res = run(
        "-d", str(demo), *build_args(tmp_path, host, key_file), env={publish.TOKEN_ENV: TOKEN}
    )
    assert res.exit_code == 0, res.output
    assert host.form()["commit"][1].decode() == head


def test_a_commit_that_is_given_or_in_the_environment_is_not_replaced(
    host, demo, sign_key, tmp_path
):
    key_file, _, _ = sign_key
    gitrepo.init(demo)
    args = ["-d", str(demo), *build_args(tmp_path, host, key_file)]
    res = run(*args, "--commit", "given", env={publish.TOKEN_ENV: TOKEN})
    assert res.exit_code == 0, res.output
    assert host.form()["commit"][1] == b"given"
    host.requests.clear()
    res = run(*args, env={publish.TOKEN_ENV: TOKEN, "GITHUB_SHA": "cd" * 20})
    assert res.exit_code == 0, res.output
    assert host.form()["commit"][1] == b"cd" * 20


def test_no_commit_is_sent_outside_git(host, demo, sign_key, tmp_path):
    key_file, _, _ = sign_key
    res = run(
        "-d", str(demo), *build_args(tmp_path, host, key_file), env={publish.TOKEN_ENV: TOKEN}
    )
    assert res.exit_code == 0, res.output
    assert "commit" not in host.form()


def test_a_bundle_file_cannot_be_given_a_version(host, sign_key, tmp_path, never_built):
    _, private, _ = sign_key
    bundle = made_bundle(
        tmp_path, private, crypto.b64d(host.public, size=crypto.KEY_BYTES, what="key")
    )
    res = run(
        "--bundle", str(bundle), "--url", URL, "--project-version", "9.9.9",
        env={publish.TOKEN_ENV: TOKEN},
    )  # fmt: skip
    assert res.exit_code == 1 and "(usage)" in res.output and not host.requests


def test_version_from_tag_with_a_bundle_file_only_checks_the_tag(host, sign_key, tmp_path):
    _, private, _ = sign_key
    bundle = made_bundle(
        tmp_path, private, crypto.b64d(host.public, size=crypto.KEY_BYTES, what="key"), "0.3.0"
    )
    env = {publish.TOKEN_ENV: TOKEN}
    args = ["--bundle", str(bundle), "--url", URL, "--version-from-tag"]
    none = run(*args, env=env)
    assert none.exit_code == 1 and "(no_tag)" in none.output
    wrong = run(*args, "--tag", "v0.4.0", env=env)
    flat = " ".join(wrong.output.split())
    assert wrong.exit_code == 1 and "(tag-not-version)" in flat
    assert "v0.3.0, the version of the bundle" in flat and not host.requests
    ok = run(*args, "--tag", "v0.3.0", env=env)
    assert ok.exit_code == 0, ok.output
    assert host.form()["bundle"] == ("shop-0.3.0.tuvlpkg", bundle.read_bytes())


def test_building_needs_the_hosts_key_and_its_id(host, demo, sign_key, tmp_path):
    key_file, _, _ = sign_key
    res = run(
        "-d", str(demo), "--url", URL, "--sign-key", str(key_file), env={publish.TOKEN_ENV: TOKEN}
    )
    assert res.exit_code == 1 and "encrypt-to-missing" in res.output and not host.requests


@pytest.mark.parametrize(
    ("status", "body", "fragments"),
    [
        (
            422,
            {"code": "migration-changed", "detail": "0001_init.sql differs from 0.1.0's"},
            ["migration-changed", "0001_init.sql differs"],
        ),
        (
            401,
            {"detail": "the publish key is unknown, wrong or revoked"},
            ["http-401", "publish key"],
        ),
        (
            403,
            {"detail": "this publish key belongs to another project"},
            ["http-403", "another project"],
        ),
        (500, {"detail": "Traceback (most recent call last)"}, ["http-500", "try again"]),
    ],
)
def test_a_refusal_exits_non_zero_with_the_hosts_reason(
    host, sign_key, tmp_path, status, body, fragments
):
    _, private, _ = sign_key
    bundle = made_bundle(
        tmp_path, private, crypto.b64d(host.public, size=crypto.KEY_BYTES, what="key")
    )
    host.answer = (status, body)
    res = run("--bundle", str(bundle), "--url", URL, env={publish.TOKEN_ENV: TOKEN})
    flat = " ".join(res.output.split())
    assert res.exit_code == 1 and "Not published" in flat
    assert all(f in flat for f in fragments), flat
    assert "Traceback" not in flat


def test_json_gives_the_hosts_answer_or_its_refusal(host, sign_key, tmp_path):
    _, private, _ = sign_key
    bundle = made_bundle(
        tmp_path, private, crypto.b64d(host.public, size=crypto.KEY_BYTES, what="key")
    )
    env = {publish.TOKEN_ENV: TOKEN}
    host.answer = (
        200,
        {"project": "shop", "version": "0.1.0", "content_sha256": "cd" * 32, "migrations": []},
    )
    res = run("--bundle", str(bundle), "--url", URL, "--json", env=env)
    assert res.exit_code == 0
    assert json.loads(res.stdout.splitlines()[-1]) == {
        "ok": True, "already": True, "project": "shop", "version": "0.1.0", "content_sha256": "cd" * 32, "migrations": [],
    }  # fmt: skip
    host.answer = (422, {"code": "version-exists", "detail": "0.1.0 is stored with other content"})
    res = run("--bundle", str(bundle), "--url", URL, "--json", env=env)
    assert res.exit_code == 1
    assert json.loads(res.stdout.splitlines()[0]) == {
        "ok": False, "code": "version-exists", "detail": "0.1.0 is stored with other content",
    }  # fmt: skip


def test_the_same_version_again_is_said_to_be_stored_already(host, sign_key, tmp_path):
    _, private, _ = sign_key
    bundle = made_bundle(
        tmp_path, private, crypto.b64d(host.public, size=crypto.KEY_BYTES, what="key")
    )
    host.answer = (
        200,
        {"project": "shop", "version": "0.1.0", "content_sha256": "cd" * 32, "migrations": []},
    )
    res = run("--bundle", str(bundle), "--url", URL, env={publish.TOKEN_ENV: TOKEN})
    assert (
        res.exit_code == 0
        and "shop 0.1.0 was stored on https://host.test already" in res.output
        and "migrations  none" in res.output
    )


def test_publish_is_listed_in_the_help_screen():
    res = runner.invoke(app, ["--help"])
    assert res.exit_code == 0 and "publish" in res.output
