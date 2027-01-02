"""`tuvl deploy`: ship a project to a tuvl cloud with a client token.

A fake cloud (httpx's mock transport) answers like the real client gateway. The token must never be an argument, never be printed and never cross plain
http to another machine; the administrator password must be sealed before it is sent and shown once."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import stat
import tarfile
from pathlib import Path

import httpx
import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from rich.console import Console
from typer.testing import CliRunner

from tuvl.bundle import collector, crypto, packer, verifier
from tuvl.cli import app
from tuvl_insight.cli import cloud, webui
from tuvl_insight.cli.commands import deploy as deploy_mod
from tuvl_insight.cli.commands import ship as ship_mod
from tuvl_insight.cli.commands import ship_bundle

pytestmark = pytest.mark.requires_insight


@pytest.fixture(autouse=True)
def _a_person_at_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests deploy as a person would; the agent gate has its own tests (test_deploy_gate.py)."""
    from tuvl.contract import presence

    monkeypatch.setattr(presence, "interactive", lambda: True)


runner = CliRunner()
TOKEN = "tvc_0123456789abcdef_" + "A" * 43
OTHER = "tvc_fedcba9876543210_" + "B" * 43
URL = "https://cloud.test"
REAL_CLIENT = httpx.Client


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for var in (cloud.TOKEN_ENV, cloud.URL_ENV, "TUVL_ADMIN_EMAIL"):
        monkeypatch.delenv(var, raising=False)


class FakeCloud:
    """The cloud's client API: records every request, answers from tables."""

    def __init__(self):
        self.requests, self.job_polls, self.token_ok = [], [], {TOKEN}
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public_pem = (
            self.key.public_key()
            .public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            .decode()
        )
        self.me = {
            "client_id": "0123456789abcdef",
            "label": "ci on github",
            "customer": "Acme Trading",
            "wallet": 20000.0,
            "base_domain": "tuvl.app",
            "projects": [],
            "plans": [],
        }
        self.job = {
            "id": "ab" * 16,
            "project": "shop",
            "state": "running",
            "step": "upload",
            "steps": [{"name": "upload", "detail": "shop", "at": 0.1}],
            "message": "",
        }
        self.finals = [
            {
                **self.job,
                "steps": [
                    {"name": "upload", "detail": "shop", "at": 0.1},
                    {"name": "build", "detail": "", "at": 1},
                ],
            },
            {
                **self.job,
                "state": "succeeded",
                "step": "done",
                "steps": [
                    {"name": s, "detail": "", "at": 1}
                    for s in ("upload", "build", "plan", "deploy", "done")
                ],
                "result": {
                    "project": "shop",
                    "url": "http://shop.tuvl.app",
                    "hostname": "shop.tuvl.app",
                    "admin": "set",
                    "plan": "hobby",
                },
            },
        ]
        self.start_status, self.start_body, self.refusal = 202, None, None
        self.open_key, public = crypto.generate_encrypt_keypair()
        self.bundle_key = {"public_key": crypto.b64e(public), "key_id": "console-2026-12"}
        self.check = {
            "hostname": "shop.tuvl.app",
            "base_domain": "tuvl.app",
            "availability": {"status": "available", "message": "that name is available"},
            "dns": {
                "status": "ok",
                "message": "shop.tuvl.app resolves to this machine.",
                "resolved": ["93.184.216.34"],
                "expected": ["93.184.216.34"],
            },
        }
        self.rename_status, self.rename_body = 202, None
        self.ui_uploads, self.ui_status, self.ui_body = [], 202, None
        self.ui_final = {
            "id": "ee" * 16,
            "project": "shop",
            "state": "succeeded",
            "step": "done",
            "steps": [{"name": s, "detail": "", "at": 1} for s in ("upload", "done")],
            "message": "",
            "result": {
                "project": "shop",
                "url": "https://shop.tuvl.app",
                "api_url": "https://api.shop.tuvl.app",
                "hostname": "shop.tuvl.app",
                "api_hostname": "api.shop.tuvl.app",
                "key": "abc123def456",
                "files": 3,
            },
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("authorization", "").removeprefix("Bearer ") not in self.token_ok:
            return httpx.Response(401, json={"detail": "that client token is not valid"})
        path = request.url.path
        if path == "/client/v1/me":
            return httpx.Response(200, json=self.me)
        if path == "/client/v1/seal-key":
            return httpx.Response(
                200,
                json={
                    "key_id": "k" * 16,
                    "algorithm": "RSA-OAEP-256+A256GCM",
                    "public_key": self.public_pem,
                },
            )
        if path == "/client/v1/bundle-key":
            return httpx.Response(200, json=self.bundle_key)
        if path == "/client/v1/deployments" and request.method == "POST":
            if self.refusal:
                return httpx.Response(422, json=self.refusal)
            if self.start_status != 202:
                return httpx.Response(self.start_status, json={"detail": self.start_body})
            return httpx.Response(202, json=self.job)
        if path == "/client/v1/hostnames/check":
            return httpx.Response(
                200,
                json={
                    **self.check,
                    "hostname": request.url.params.get("name")
                    or f"{request.url.params.get('project')}.tuvl.app",
                },
            )
        if (
            path.startswith("/client/v1/projects/")
            and path.endswith("/hostname")
            and request.method == "POST"
        ):
            if self.rename_status != 202:
                return httpx.Response(self.rename_status, json={"detail": self.rename_body})
            return httpx.Response(202, json={**self.job, "id": "cd" * 16})
        if (
            path.startswith("/client/v1/projects/")
            and path.endswith("/ui")
            and request.method == "POST"
        ):
            if self.ui_status != 202:
                return httpx.Response(self.ui_status, json={"detail": self.ui_body})
            self.ui_uploads.append((path.split("/")[4], request.content))
            return httpx.Response(202, json={**self.job, "id": "ee" * 16})
        if path == "/client/v1/deployments/" + "ee" * 16:
            return httpx.Response(200, json=self.ui_final)
        if path.startswith("/client/v1/deployments/"):
            self.job_polls.append(path)
            return httpx.Response(
                200, json=self.finals[min(len(self.job_polls) - 1, len(self.finals) - 1)]
            )
        return httpx.Response(404, json={"detail": "no"})

    def open(self, envelope: str, slug: str, name: str = "ADMIN_PASSWORD") -> str:
        e = json.loads(envelope)
        key = self.key.decrypt(
            base64.b64decode(e["wk"]),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
        return (
            AESGCM(key)
            .decrypt(
                base64.b64decode(e["iv"]),
                base64.b64decode(e["ct"]),
                f"apphost-secret:v1:{slug}:{name}".encode(),
            )
            .decode()
        )


@pytest.fixture
def fake(monkeypatch):
    f = FakeCloud()
    monkeypatch.setattr(
        cloud.httpx,
        "Client",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(f.handler), **kw),
    )
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    return f


def make_archive(tmp_path: Path, project="shop", version="0.1.0") -> Path:
    path = tmp_path / f"{project}-{version}.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        data = json.dumps({"project": project, "version": version}).encode()
        info = tarfile.TarInfo(f"{project}-{version}/BUILD-INFO.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return path


def run(*args, env=None, input=None):
    return runner.invoke(app, ["deploy", "--prod", *args], env=env, input=input)


def form(request: httpx.Request) -> dict[str, tuple[str | None, bytes]]:
    """The fields of a multipart upload: name -> (file name, bytes), exactly as sent."""
    boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
    fields = {}
    for part in request.content.split(b"--" + boundary)[1:-1]:
        head, _, data = part[2:].partition(b"\r\n\r\n")
        name = re.search(rb'; name="([^"]*)"', head)
        filename = re.search(rb'; filename="([^"]*)"', head)
        assert name and data.endswith(b"\r\n")
        fields[name[1].decode()] = (filename[1].decode() if filename else None, data[:-2])
    return fields


# ---- addresses and tokens


@pytest.mark.parametrize(
    "given, expected",
    [
        ("https://cloud.tuvl.io", "https://cloud.tuvl.io"),
        ("https://cloud.tuvl.io/", "https://cloud.tuvl.io"),
        ("http://localhost:8951", "http://localhost:8951"),
        ("http://127.0.0.1:8951/", "http://127.0.0.1:8951"),
        ("https://cloud.example.com:8443", "https://cloud.example.com:8443"),
        (None, "https://cloud.tuvl.io"),
    ],
)
def test_the_cloud_address(given, expected):
    assert cloud.cloud_url(given) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "http://cloud.example.com",
        "http://203.0.113.9",
        "ftp://cloud.example.com",
        "cloud.tuvl.io",
        "https://",
        "https://user:pw@cloud.example.com",
        "https://cloud.example.com/path",
        "https://cloud.example.com?x=1",
        "https://cloud.example.com#frag",
        "javascript:alert(1)",
    ],
)
def test_an_address_that_could_leak_the_token_or_is_not_one_is_refused(bad):
    with pytest.raises(cloud.CloudError):
        cloud.cloud_url(bad)


def test_the_address_comes_from_the_environment_when_not_given(monkeypatch):
    monkeypatch.setenv(cloud.URL_ENV, "https://cloud.other.example")
    assert (
        cloud.cloud_url(None) == "https://cloud.other.example"
        and cloud.cloud_url("https://x.example") == "https://x.example"
    )


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "nope",
        TOKEN + "x",
        TOKEN[:-1],
        "tvc_0123456789ABCDEF_" + "A" * 43,
        "tvc_0123456789abcdef_" + "A" * 42 + "!",
        " ",
        "tvc_" + "0" * 16 + "_" + "A" * 44,
    ],
)
def test_a_token_that_is_not_one_is_refused(bad):
    with pytest.raises(cloud.CloudError):
        cloud.check_token(bad)
    assert cloud.check_token(f"  {TOKEN}\n") == TOKEN


def test_the_token_is_taken_from_standard_input_then_the_environment_then_the_saved_login(
    monkeypatch,
):
    assert cloud.resolve_token(URL) is None
    cloud.store_token(URL, OTHER)
    assert cloud.resolve_token(URL) == (OTHER, "the saved login")
    monkeypatch.setenv(cloud.TOKEN_ENV, TOKEN)
    assert cloud.resolve_token(URL) == (TOKEN, cloud.TOKEN_ENV)
    assert cloud.resolve_token(URL, stdin_token=OTHER) == (OTHER, "standard input")
    assert cloud.resolve_token("https://other.example") == (TOKEN, cloud.TOKEN_ENV), (
        "the environment applies to every cloud; a saved login is per cloud"
    )


def test_the_saved_login_is_private_one_per_cloud_and_a_damaged_file_is_ignored():
    cloud.store_token(URL, TOKEN, label="ci")
    cloud.store_token("https://other.example", OTHER)
    path = cloud._cache_path()
    assert (
        stat.S_IMODE(os.stat(path).st_mode) == 0o600
        and cloud.stored_token(URL) == TOKEN
        and cloud.stored_token("https://other.example") == OTHER
    )
    assert (
        cloud.forget_token(URL) is True
        and cloud.forget_token(URL) is False
        and cloud.stored_token(URL) is None
        and cloud.stored_token("https://other.example") == OTHER
    )
    path.write_text("not json")
    assert cloud.stored_token(URL) is None
    path.write_text(json.dumps({URL: {"token": "bogus"}}))
    assert cloud.stored_token(URL) is None, "a saved value that is not a token is not used"


def test_there_is_no_option_that_takes_the_token_as_an_argument():
    res = run("--token", TOKEN)
    assert res.exit_code == 2 and TOKEN not in res.output


# ---- sealing the administrator's password


def test_a_password_is_random_without_look_alikes_and_always_mixed():
    seen = {cloud.generate_password() for _ in range(50)}
    assert len(seen) == 50
    for pw in seen:
        assert (
            len(pw) == 20
            and not set(pw) & set("0O1lI")
            and any(c.islower() for c in pw)
            and any(c.isupper() for c in pw)
            and any(c.isdigit() for c in pw)
        )


def test_a_sealed_password_opens_for_its_own_project_and_purpose_only():
    f = FakeCloud()
    envelope = cloud.seal(f.public_pem, "k" * 16, "Correct-Horse-9-battery", slug="shop")
    assert "Correct-Horse" not in envelope and f.open(envelope, "shop") == "Correct-Horse-9-battery"
    with pytest.raises(InvalidTag):
        f.open(envelope, "other")
    with pytest.raises(InvalidTag):
        f.open(envelope, "shop", name="SMTP_PASSWORD")
    assert cloud.seal(f.public_pem, "k" * 16, "x", slug="shop") != cloud.seal(
        f.public_pem, "k" * 16, "x", slug="shop"
    ), "every envelope is new"


# ---- the cloud's answers


@pytest.mark.parametrize(
    "status, body, fragment",
    [
        (401, {"detail": "x"}, "expired or been revoked"),
        (
            402,
            {"detail": "the wallet holds 100 credits and the hobby plan needs 5000"},
            "wallet holds 100",
        ),
        (409, {"detail": "that project name is not available"}, "not available"),
        (413, {"detail": "the archive is larger than 64 MB"}, "64 MB"),
        (422, {"detail": "the archive was rejected by the platform's checks: x"}, "rejected"),
        (429, {"detail": "slow"}, "Too many failed attempts"),
        (500, {"detail": "boom with internals"}, "HTTP 500"),
        (502, None, "HTTP 502"),
    ],
)
def test_what_the_cloud_says_is_shown_plainly_and_internals_are_not(fake, status, body, fragment):
    fake.start_status, fake.start_body = status, (body or {}).get("detail") if body else None
    fake.token_ok = {TOKEN} if status != 401 else set()
    with pytest.raises(cloud.CloudError) as exc:
        cloud.Cloud(URL, TOKEN).start(
            make_archive(Path(os.environ["XDG_CONFIG_HOME"]).parent), plan="hobby"
        ) if status != 401 else cloud.Cloud(URL, TOKEN).me()
    assert (
        fragment in str(exc.value)
        and "internals" not in str(exc.value)
        and TOKEN not in str(exc.value)
    )


def test_a_cloud_that_cannot_be_reached_is_one_plain_sentence(monkeypatch):
    def down(request):
        raise httpx.ConnectError("secret internals")

    monkeypatch.setattr(
        cloud.httpx, "Client", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(down), **kw)
    )
    with pytest.raises(cloud.CloudError) as exc:
        cloud.Cloud(URL, TOKEN).me()
    assert "could not reach https://cloud.test" in str(exc.value) and "secret" not in str(exc.value)


def test_following_a_deployment_reports_each_step_once_and_gives_up_after_the_limit(fake):
    steps = []
    job = cloud.Cloud(URL, TOKEN).follow("ab" * 16, lambda n, d: steps.append(n), interval=0)
    assert job["state"] == "succeeded" and steps == ["upload", "build", "plan", "deploy", "done"]
    fake.job_polls.clear()
    fake.finals[:] = [{**fake.job, "state": "running", "step": "build"}]
    t = [0.0]
    with pytest.raises(cloud.CloudError, match="still running after 10 seconds"):
        cloud.Cloud(URL, TOKEN).follow(
            "ab" * 16,
            lambda n, d: None,
            interval=1,
            timeout=10,
            sleep=lambda s: t.__setitem__(0, t[0] + s),
            clock=lambda: t[0],
        )


def test_a_status_request_without_an_answer_is_repeated_a_few_times(fake, monkeypatch):
    answer, asked, waits = fake.handler, [], []
    trouble: list[object] = [502, httpx.ConnectError("x"), None, 503, 500, 504, 502]

    def handler(request):
        asked.append(request)
        now = trouble.pop(0) if trouble else None
        if isinstance(now, Exception):
            raise now
        return httpx.Response(now) if now else answer(request)

    monkeypatch.setattr(
        cloud.httpx,
        "Client",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw),
    )
    job = cloud.Cloud(URL, TOKEN).follow("ab" * 16, lambda n, d: None, sleep=waits.append)
    assert job["state"] == "succeeded" and len(asked) == 8
    assert waits == [4, 8, 2, 4, 8, 16, 32]  # an answer starts the count again
    asked.clear()
    trouble[:] = [502] * 99
    with pytest.raises(cloud.CloudError, match="HTTP 502.*continues on the cloud"):
        cloud.Cloud(URL, TOKEN).follow("ab" * 16, lambda n, d: None, sleep=waits.append)
    assert len(asked) == cloud.POLL_RETRIES + 1


def test_a_refused_status_request_is_not_repeated(fake):
    fake.token_ok = set()
    with pytest.raises(cloud.CloudError, match="did not accept the client token"):
        cloud.Cloud(URL, TOKEN).follow("ab" * 16, lambda n, d: None)
    assert len(fake.requests) == 1


# ---- the command


def test_with_no_token_it_says_how_to_get_one_and_uploads_nothing(fake, tmp_path):
    res = run("--archive", str(make_archive(tmp_path)), "--url", URL)
    assert (
        res.exit_code == 1
        and "Deploy tokens" in res.output
        and "--login" in res.output
        and fake.requests == []
    )


def test_a_plain_http_address_to_another_machine_is_refused_before_anything_is_sent(fake, tmp_path):
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        "http://cloud.example.com",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert (
        res.exit_code == 2
        and "refusing to send a token over plain http" in res.output
        and fake.requests == []
    )


def test_a_deployment_uploads_the_archive_follows_it_and_prints_the_address_but_never_the_token(
    fake, tmp_path
):
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--plan",
        "standard",
        "--hostname",
        "shop.tuvl.app",
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0, res.output
    assert TOKEN not in res.output and "A" * 43 not in res.output
    assert (
        "http://shop.tuvl.app" in res.output
        and "Deployed" in res.output
        and "20,000 credits" in res.output
        and "ci on github" in res.output
    )
    for step in ("upload", "build", "plan", "deploy"):
        assert step in res.output
    post = next(r for r in fake.requests if r.method == "POST")
    assert post.headers["authorization"] == f"Bearer {TOKEN}" and post.headers[
        "content-type"
    ].startswith("multipart/form-data")
    body = post.content
    assert (
        b'name="plan"' in body
        and b"standard" in body
        and b'name="hostname"' in body
        and b"shop.tuvl.app" in body
        and b'filename="shop-0.1.0.tar.gz"' in body
        and b"admin_email" not in body
    )
    assert not any(r.url.path == "/client/v1/seal-key" for r in fake.requests), (
        "no administrator, no sealing"
    )


def test_an_administrator_is_asked_for_sealed_and_shown_once(fake, tmp_path):
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--admin-email",
        "owner@acme.example",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0, res.output
    post = next(r for r in fake.requests if r.method == "POST")
    body = post.content.decode("latin-1")
    assert "owner@acme.example" in body and "admin_envelope" in body
    envelope = body.split('name="admin_envelope"')[1].split("\r\n\r\n", 1)[1].split("\r\n--", 1)[0]
    password = fake.open(envelope, "shop")
    assert len(password) == 20 and password not in body, (
        "the cloud can open it; nobody on the way can read it"
    )
    assert (
        res.output.count(password) == 1
        and "Administrator created" in res.output
        and "Save the password now" in res.output
    )


def _with_admin(tmp_path: Path, *more: str):
    args = [
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--admin-email",
        "o@acme.example",
    ]
    return run(*args, *more, env={cloud.TOKEN_ENV: TOKEN})


def _sealed_password(fake: FakeCloud) -> str:
    return fake.open(uploaded(fake)[0]["admin_envelope"][1].decode(), "shop")


def test_the_administrators_password_is_shown_without_following_the_deployment(fake, tmp_path):
    res = _with_admin(tmp_path, "--no-follow")
    assert res.exit_code == 0 and fake.job_polls == []
    assert res.output.count(_sealed_password(fake)) == 1


def test_the_administrators_password_is_shown_when_following_fails(fake, tmp_path, monkeypatch):
    def unanswered(self, job_id):
        raise cloud.CloudTroubleError("the cloud had a problem (HTTP 502); try again in a moment")

    monkeypatch.setattr(cloud.Cloud, "job", unanswered)
    monkeypatch.setitem(cloud.Cloud.follow.__kwdefaults__, "sleep", lambda s: None)
    res = _with_admin(tmp_path)
    assert res.exit_code == 1 and "HTTP 502" in res.output
    assert "continues on the cloud" in " ".join(res.output.split())
    assert res.output.count(_sealed_password(fake)) == 1


def test_a_deployment_the_cloud_refuses_shows_no_password(fake, tmp_path):
    fake.start_status, fake.start_body = 402, "the wallet holds 100 credits"
    res = _with_admin(tmp_path)
    assert res.exit_code == 1 and "Password" not in res.output


def test_a_failed_administrator_is_said_without_failing_the_deployment(fake, tmp_path):
    fake.finals[-1] = {
        **fake.finals[-1],
        "result": {**fake.finals[-1]["result"], "admin": "failed: database unreachable"},
    }
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--admin-email",
        "owner@acme.example",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert (
        res.exit_code == 0
        and "could not be created" in res.output
        and "database unreachable" in res.output
        and "password shown above does not work" in " ".join(res.output.replace("│", " ").split())
    )


def test_a_failed_deployment_exits_non_zero_with_the_reason(fake, tmp_path):
    fake.finals[-1] = {
        **fake.job,
        "state": "failed",
        "step": "failed",
        "message": "the build was rejected: the image did not start healthy",
        "steps": [
            {"name": "upload", "detail": "", "at": 0},
            {"name": "failed", "detail": "", "at": 1},
        ],
    }
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert (
        res.exit_code == 1
        and "The deployment failed" in res.output
        and "did not start healthy" in res.output
    )


def test_a_refusal_when_starting_is_shown_and_exits_non_zero(fake, tmp_path):
    fake.start_status, fake.start_body = (
        402,
        "the wallet holds 100 credits and the hobby plan needs 5000; ask the platform to add credit",
    )
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 1 and "wallet holds 100" in res.output and TOKEN not in res.output


def test_no_follow_starts_it_and_returns(fake, tmp_path):
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--no-admin",
        "--no-follow",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0 and "started" in res.output and fake.job_polls == []


def test_an_administrator_and_no_admin_together_are_a_usage_error(fake, tmp_path):
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--admin-email",
        "a@b.example",
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 2 and fake.requests == []


def test_login_checks_the_token_with_the_cloud_before_saving_it(fake):
    res = run("--login", "--token-stdin", "--url", URL, input=TOKEN + "\n")
    assert (
        res.exit_code == 0
        and "ci on github" in res.output
        and TOKEN not in res.output
        and cloud.stored_token(URL) == TOKEN
    )
    bad = run("--login", "--token-stdin", "--url", URL, input=OTHER + "\n")
    assert (
        bad.exit_code == 1
        and "expired or been revoked" in bad.output
        and cloud.stored_token(URL) == TOKEN
    ), "a token the cloud refuses is not saved, and the old one stays"
    junk = run("--login", "--token-stdin", "--url", URL, input="not a token\n")
    assert junk.exit_code == 1 and "not a client token" in junk.output


def test_a_saved_login_is_used_and_logout_forgets_it(fake, tmp_path):
    cloud.store_token(URL, TOKEN)
    res = run("--archive", str(make_archive(tmp_path)), "--url", URL, "--no-admin")
    assert res.exit_code == 0 and "the saved login" in " ".join(res.output.split())
    out = run("--logout", "--url", URL)
    assert out.exit_code == 0 and "Forgot" in out.output and cloud.stored_token(URL) is None
    assert "There was no saved token" in " ".join(run("--logout", "--url", URL).output.split())


def test_the_token_can_be_piped_in_for_ci(fake, tmp_path):
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--no-admin",
        "--token-stdin",
        input=OTHER + "\n",
    )
    assert res.exit_code == 1 and "expired or been revoked" in res.output, (
        "the piped token is the one used, and the cloud refused it"
    )
    ok = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--no-admin",
        "--token-stdin",
        input=TOKEN + "\n",
    )
    assert ok.exit_code == 0 and "standard input" in ok.output


def test_the_project_is_packaged_with_tuvl_ship_and_a_failed_ship_uploads_nothing(
    fake, tmp_path, monkeypatch
):
    project = tmp_path / "proj"
    project.mkdir()
    calls = []

    class Done:
        def __init__(self, code, out=""):
            self.returncode, self.stdout, self.stderr = code, out, ""

    def good(cmd, **kw):
        calls.append(cmd)
        out = Path(cmd[cmd.index("--out") + 1])
        make_archive(out)
        return Done(0)

    monkeypatch.setattr(deploy_mod.subprocess, "run", good)
    res = run(
        "-d",
        str(project),
        "--url",
        URL,
        "--no-admin",
        "--allow-dirty",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0, res.output
    cmd = calls[0]
    assert (
        cmd[1:4] == ["-c", "from tuvl.cli.main import main; main()", "ship"]
        and cmd[4:6] == ["--format", "archive"]
        and "--allow-dirty" in cmd
        and "--strict" not in cmd
        and cmd[cmd.index("-d") + 1] == str(project)
    )
    fake.requests.clear()
    monkeypatch.setattr(
        deploy_mod.subprocess, "run", lambda cmd, **kw: Done(1, "validation failed: something")
    )
    res = run("-d", str(project), "--url", URL, "--no-admin", env={cloud.TOKEN_ENV: TOKEN})
    assert (
        res.exit_code == 1
        and "nothing was uploaded" in res.output
        and not any(r.method == "POST" for r in fake.requests)
    )


def test_the_project_name_is_read_from_an_archive_and_an_unreadable_one_gives_nothing(tmp_path):
    assert deploy_mod._slug_of(make_archive(tmp_path, "shop")) == "shop"
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not a tarball")
    assert deploy_mod._slug_of(bad) == "" and deploy_mod._slug_of(tmp_path / "missing.tar.gz") == ""


def test_deploy_is_listed_in_the_help_screen():
    assert "deploy" in runner.invoke(app, ["help"]).output


# ---- the name: --check-dns and --set-hostname


def project_dir(tmp_path, name="shop"):
    d = tmp_path / "proj"
    d.mkdir(exist_ok=True)
    (d / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n')
    return d


def never_ship(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("nothing may be packaged")

    monkeypatch.setattr(deploy_mod.subprocess, "run", boom)


def test_check_dns_says_a_name_is_available_and_points_at_the_cloud_without_packaging_or_uploading(
    fake, tmp_path, monkeypatch
):
    never_ship(monkeypatch)
    res = run(
        "--check-dns",
        "--hostname",
        "cafe.tuvl.app",
        "-d",
        str(project_dir(tmp_path)),
        "--url",
        URL,
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0, res.output
    flat = " ".join(res.output.split())
    assert (
        "cafe.tuvl.app: that name is available" in flat
        and "DNS: ok" in flat
        and "resolves to this machine" in flat
    )
    assert [
        r.method for r in fake.requests if "hostnames" not in r.url.path and "/me" not in r.url.path
    ] == []
    q = next(r for r in fake.requests if "hostnames" in r.url.path).url.params
    assert q["name"] == "cafe.tuvl.app" and q["project"] == "shop", (
        "the project comes from pyproject.toml"
    )


def test_check_dns_with_no_name_checks_the_projects_default_name_and_a_project_can_be_named(
    fake, tmp_path, monkeypatch
):
    never_ship(monkeypatch)
    res = run("--check-dns", "--project", "blog", "--url", URL, env={cloud.TOKEN_ENV: TOKEN})
    assert res.exit_code == 0 and "blog.tuvl.app" in res.output
    q = next(r for r in fake.requests if "hostnames" in r.url.path).url.params
    assert q["name"] == "" and q["project"] == "blog"


def test_a_taken_or_unusable_name_exits_non_zero_and_a_name_that_does_not_resolve_yet_is_only_a_warning(
    fake, tmp_path
):
    fake.check["availability"] = {
        "status": "taken",
        "message": "that name is already used by another project; choose another",
    }
    fake.check["dns"] = None
    res = run(
        "--check-dns",
        "--hostname",
        "blog.tuvl.app",
        "-d",
        str(project_dir(tmp_path)),
        "--url",
        URL,
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert (
        res.exit_code == 1
        and "already used by another project" in " ".join(res.output.split())
        and "DNS" not in res.output
    )
    fake.check["availability"] = {"status": "available", "message": "that name is available"}
    fake.check["dns"] = {
        "status": "missing",
        "message": "shop.tuvl.app does not resolve yet. Create the record, then wait",
    }
    res = run(
        "--check-dns",
        "--hostname",
        "shop.tuvl.app",
        "-d",
        str(project_dir(tmp_path)),
        "--url",
        URL,
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0 and "DNS: missing" in " ".join(res.output.split()), (
        "the name is usable; its record is the operator's to create"
    )
    fake.check["availability"] = {
        "status": "yours",
        "message": "your project already serves that name",
    }
    assert (
        run(
            "--check-dns",
            "--hostname",
            "shop.tuvl.app",
            "-d",
            str(project_dir(tmp_path)),
            "--url",
            URL,
            env={cloud.TOKEN_ENV: TOKEN},
        ).exit_code
        == 0
    )


def test_set_hostname_renames_the_deployed_app_and_nothing_else(fake, tmp_path, monkeypatch):
    never_ship(monkeypatch)
    fake.finals[-1] = {
        **fake.job,
        "id": "cd" * 16,
        "state": "succeeded",
        "step": "done",
        "steps": [
            {"name": "restart", "detail": "cafe.tuvl.app", "at": 1},
            {"name": "done", "detail": "", "at": 2},
        ],
        "result": {
            "project": "shop",
            "url": "http://cafe.tuvl.app",
            "hostname": "cafe.tuvl.app",
            "admin": "",
            "plan": "hobby",
        },
    }
    fake.finals[:] = fake.finals[-1:]
    res = run(
        "--set-hostname",
        "Cafe.Tuvl.App",
        "-d",
        str(project_dir(tmp_path)),
        "--url",
        URL,
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0, res.output
    flat = " ".join(res.output.split())
    assert (
        "Renamed" in flat
        and "http://cafe.tuvl.app" in flat
        and "old name no longer works" in flat
        and TOKEN not in res.output
    )
    post = next(r for r in fake.requests if r.method == "POST")
    assert post.url.path == "/client/v1/projects/shop/hostname" and json.loads(post.content) == {
        "hostname": "cafe.tuvl.app"
    }
    assert not any(
        r.url.path == "/client/v1/deployments" and r.method == "POST" for r in fake.requests
    )


def test_a_refused_rename_is_shown_and_exits_non_zero(fake, tmp_path):
    for status, text in (
        (409, "that name is already used by another project; choose another"),
        (422, "a name must be under tuvl.app, for example shop.tuvl.app"),
        (404, "you have no project by that name"),
    ):
        fake.rename_status, fake.rename_body = status, text
        res = run(
            "--set-hostname",
            "x.tuvl.app",
            "-d",
            str(project_dir(tmp_path)),
            "--url",
            URL,
            env={cloud.TOKEN_ENV: TOKEN},
        )
        assert res.exit_code == 1 and text in " ".join(res.output.split())


def test_a_rename_that_fails_on_the_cloud_exits_non_zero_with_the_reason(fake, tmp_path):
    fake.finals[:] = [
        {
            **fake.job,
            "id": "cd" * 16,
            "state": "failed",
            "step": "failed",
            "message": "the name could not be changed: the platform refused it",
            "steps": [{"name": "failed", "detail": "", "at": 1}],
        }
    ]
    res = run(
        "--set-hostname",
        "x.tuvl.app",
        "-d",
        str(project_dir(tmp_path)),
        "--url",
        URL,
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert (
        res.exit_code == 1
        and "The rename failed" in res.output
        and "could not be changed" in " ".join(res.output.split())
    )


@pytest.mark.parametrize(
    "args",
    [
        ["--set-hostname", "a.tuvl.app", "--hostname", "b.tuvl.app"],
        ["--set-hostname", "a.tuvl.app", "--admin-email", "a@b.example"],
        ["--check-dns", "--admin-email", "a@b.example"],
    ],
)
def test_options_that_do_not_go_together_are_a_usage_error_before_anything_is_sent(
    fake, tmp_path, args
):
    res = run(*args, "-d", str(project_dir(tmp_path)), "--url", URL, env={cloud.TOKEN_ENV: TOKEN})
    assert res.exit_code == 2 and fake.requests == []
    archive = make_archive(tmp_path)
    assert (
        run(
            "--set-hostname",
            "a.tuvl.app",
            "--archive",
            str(archive),
            "--url",
            URL,
            env={cloud.TOKEN_ENV: TOKEN},
        ).exit_code
        == 2
    )
    assert (
        run(
            "--check-dns", "--archive", str(archive), "--url", URL, env={cloud.TOKEN_ENV: TOKEN}
        ).exit_code
        == 2
    )


def test_the_project_name_for_a_check_or_rename_is_read_the_way_ship_reads_it(tmp_path):
    assert deploy_mod._project_slug(project_dir(tmp_path, "My Shop_App")) == "my-shop-app"


def test_a_finished_deployment_points_at_the_name_check(fake, tmp_path):
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0 and "tuvl deploy --prod --check-dns" in res.output


# ---- the web UI


def make_ui(folder: Path, files=None):
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in (
        files
        or {
            "index.html": "<html></html>",
            "js/main.js": "1",
            "css/app.css": "a",
            "config.js": "window.X={}",
        }
    ).items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return folder


def ui_names(blob: bytes) -> list[str]:
    start = blob.index(b"\x1f\x8b")
    with tarfile.open(fileobj=io.BytesIO(blob[start:]), mode="r:gz") as tar:
        return sorted(m.name for m in tar)


def test_packaging_a_ui_folder_leaves_out_development_files_secrets_and_links_and_is_reproducible(
    tmp_path,
):
    ui = make_ui(
        tmp_path / "ui",
        {
            "index.html": "x",
            "js/a.js": "1",
            "serve.py": "dev",
            "tests/t.js": "t",
            "specs/s.yaml": "s",
            ".env": "SECRET=1",
            ".git/config": "c",
            "node_modules/x/y.js": "n",
            "__pycache__/z.pyc": "z",
            ".hidden/file": "h",
            "assets/logo.svg": "<svg/>",
        },
    )
    (ui / "link.html").symlink_to(ui / "index.html")
    blob, count, skipped = webui.package(ui)
    assert count == 3 and ui_names(blob) == ["assets/logo.svg", "index.html", "js/a.js"]
    assert {
        ".env",
        ".git",
        ".hidden",
        "serve.py",
        "tests",
        "specs",
        "node_modules",
        "__pycache__",
        "links",
    } == set(skipped)
    assert webui.package(ui)[0] == blob, "the same files give the same bytes"
    (ui / "js/a.js").write_text("2")
    assert webui.package(ui)[0] != blob


def test_a_ui_folder_needs_an_index_html_at_its_top_and_a_wrapping_folder_is_pointed_out(tmp_path):
    with pytest.raises(webui.UiError, match="no index.html at its top"):
        webui.package(make_ui(tmp_path / "a", {"js/a.js": "1"}))
    with pytest.raises(webui.UiError, match="point --ui at that folder"):
        webui.package(make_ui(tmp_path / "b", {"dist/index.html": "x", "dist/js/a.js": "1"}))
    with pytest.raises(webui.UiError, match="at most"):
        monkey = pytest.MonkeyPatch()
        monkey.setattr(webui, "MAX_FILES", 2)
        try:
            webui.package(make_ui(tmp_path / "c", {"index.html": "x", "a": "1", "b": "2"}))
        finally:
            monkey.undo()


def test_the_ui_folder_is_found_by_name_or_by_convention(tmp_path):
    assert webui.find_ui_dir(tmp_path, None) is None
    make_ui(tmp_path / "ui")
    assert webui.find_ui_dir(tmp_path, None) == tmp_path / "ui"
    assert webui.find_ui_dir(tmp_path, tmp_path / "ui") == tmp_path / "ui"
    with pytest.raises(webui.UiError, match="not a folder"):
        webui.find_ui_dir(tmp_path, tmp_path / "missing")
    (tmp_path / "ui" / "index.html").unlink()
    assert webui.find_ui_dir(tmp_path, None) is None, (
        "a ui/ folder without an index.html is not a web UI"
    )


def project(tmp_path, with_ui=True, name="shop"):
    d = tmp_path / "proj"
    d.mkdir(exist_ok=True)
    (d / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n')
    if with_ui:
        make_ui(d / "ui")
    return d


def test_a_project_with_a_ui_folder_deploys_the_backend_then_the_ui_and_prints_both_addresses(
    fake, tmp_path, monkeypatch
):
    d = project(tmp_path)
    archive = make_archive(tmp_path)
    monkeypatch.setattr(deploy_mod, "_ship", lambda *a, **k: archive)
    res = run("-d", str(d), "--url", URL, "--no-admin", env={cloud.TOKEN_ENV: TOKEN})
    assert res.exit_code == 0, res.output
    flat = " ".join(res.output.split())
    assert "Uploading the web UI" in flat and "4 files" in flat
    assert (
        "Web UI: https://shop.tuvl.app" in flat
        and "Backend (API): https://api.shop.tuvl.app" in flat
        and TOKEN not in res.output
    )
    order = [r.url.path for r in fake.requests if r.method == "POST"]
    assert order == ["/client/v1/deployments", "/client/v1/projects/shop/ui"], (
        "the backend first: the UI is served beside a running backend"
    )
    slug, blob = fake.ui_uploads[0]
    assert slug == "shop" and ui_names(blob) == [
        "config.js",
        "css/app.css",
        "index.html",
        "js/main.js",
    ]


def test_a_backend_only_deploy_still_prints_the_api_address(fake, tmp_path):
    fake.finals[-1]["result"] = {
        **fake.finals[-1]["result"],
        "url": "https://shop.tuvl.app",
        "api_url": "https://api.shop.tuvl.app",
    }
    res = run(
        "--archive",
        str(make_archive(tmp_path)),
        "--url",
        URL,
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert (
        res.exit_code == 0
        and "Backend (API): https://api.shop.tuvl.app" in " ".join(res.output.split())
        and fake.ui_uploads == []
    )


def test_no_ui_skips_the_folder_and_an_archive_alone_does_not_look_for_one(
    fake, tmp_path, monkeypatch
):
    d = project(tmp_path)
    monkeypatch.setattr(deploy_mod, "_ship", lambda *a, **k: make_archive(tmp_path))
    assert (
        run(
            "-d", str(d), "--no-ui", "--url", URL, "--no-admin", env={cloud.TOKEN_ENV: TOKEN}
        ).exit_code
        == 0
        and fake.ui_uploads == []
    )
    assert (
        run(
            "-d",
            str(d),
            "--archive",
            str(make_archive(tmp_path)),
            "--url",
            URL,
            "--no-admin",
            env={cloud.TOKEN_ENV: TOKEN},
        ).exit_code
        == 0
        and fake.ui_uploads == []
    )
    res = run(
        "-d",
        str(d),
        "--archive",
        str(make_archive(tmp_path)),
        "--ui",
        str(d / "ui"),
        "--url",
        URL,
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0 and len(fake.ui_uploads) == 1, (
        "an archive plus an explicit --ui deploys both"
    )


def test_ui_only_uploads_just_the_ui_using_the_projects_name_and_never_packages_or_uploads_the_backend(
    fake, tmp_path, monkeypatch
):
    d = project(tmp_path)

    def boom(*a, **k):
        raise AssertionError("nothing of the backend may be packaged")

    monkeypatch.setattr(deploy_mod, "_ship", boom)
    res = run("-d", str(d), "--ui-only", "--url", URL, env={cloud.TOKEN_ENV: TOKEN})
    assert res.exit_code == 0, res.output
    flat = " ".join(res.output.split())
    assert (
        "Web UI deployed." in flat
        and "https://shop.tuvl.app" in flat
        and "https://api.shop.tuvl.app" in flat
        and "release abc123def456" in flat
    )
    assert [r.url.path for r in fake.requests if r.method == "POST"] == [
        "/client/v1/projects/shop/ui"
    ]
    assert (
        run(
            "-d",
            str(d),
            "--ui-only",
            "--project",
            "blog",
            "--url",
            URL,
            env={cloud.TOKEN_ENV: TOKEN},
        ).exit_code
        == 0
        and fake.ui_uploads[-1][0] == "blog"
    )


def test_ui_only_without_a_ui_and_combinations_that_make_no_sense_are_a_usage_error_before_anything_is_sent(
    fake, tmp_path
):
    bare = project(tmp_path, with_ui=False)
    res = run("-d", str(bare), "--ui-only", "--url", URL, env={cloud.TOKEN_ENV: TOKEN})
    assert (
        res.exit_code == 2
        and "no web UI to deploy" in " ".join(res.output.split())
        and fake.requests == []
    )
    d = project(tmp_path)
    for args in (
        ["--ui-only", "--no-ui"],
        ["--ui-only", "--hostname", "a.tuvl.app"],
        ["--ui-only", "--archive", str(make_archive(tmp_path))],
        ["--no-ui", "--ui", str(d / "ui")],
        ["--ui-only", "--admin-email", "a@b.example"],
    ):
        assert (
            run("-d", str(d), *args, "--url", URL, env={cloud.TOKEN_ENV: TOKEN}).exit_code == 2
        ), args
    assert fake.requests == []


def test_a_ui_folder_without_an_index_html_stops_the_deploy_before_the_backend_is_uploaded(
    fake, tmp_path, monkeypatch
):
    d = project(tmp_path, with_ui=False)
    make_ui(tmp_path / "elsewhere", {"js/a.js": "1"})
    monkeypatch.setattr(deploy_mod, "_ship", lambda *a, **k: make_archive(tmp_path))
    res = run(
        "-d",
        str(d),
        "--ui",
        str(tmp_path / "elsewhere"),
        "--url",
        URL,
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert (
        res.exit_code == 2
        and "no index.html" in " ".join(res.output.split())
        and fake.requests == []
    ), "fail before talking to the cloud at all"


def test_a_ui_the_cloud_refuses_exits_non_zero_with_the_reason_after_the_backend_was_deployed(
    fake, tmp_path, monkeypatch
):
    d = project(tmp_path)
    monkeypatch.setattr(deploy_mod, "_ship", lambda *a, **k: make_archive(tmp_path))
    fake.ui_status, fake.ui_body = (
        422,
        "the web UI archive was refused: .env looks like a secret and would be served to everyone; leave it out",
    )
    res = run("-d", str(d), "--url", URL, "--no-admin", env={cloud.TOKEN_ENV: TOKEN})
    assert res.exit_code == 1 and "looks like a secret" in " ".join(res.output.split())
    fake.ui_status = 202
    fake.ui_final = {
        **fake.ui_final,
        "state": "failed",
        "step": "failed",
        "message": "the web UI was not deployed: shop is not running: deploy its backend first",
    }
    res = run("-d", str(d), "--ui-only", "--url", URL, env={cloud.TOKEN_ENV: TOKEN})
    assert (
        res.exit_code == 1
        and "The web UI deployment failed" in res.output
        and "deploy its backend first" in " ".join(res.output.split())
    )


def test_no_follow_says_the_ui_was_not_deployed_and_how_to_deploy_it(fake, tmp_path, monkeypatch):
    d = project(tmp_path)
    monkeypatch.setattr(deploy_mod, "_ship", lambda *a, **k: make_archive(tmp_path))
    res = run("-d", str(d), "--no-follow", "--url", URL, "--no-admin", env={cloud.TOKEN_ENV: TOKEN})
    assert (
        res.exit_code == 0 and "--ui-only" in " ".join(res.output.split()) and fake.ui_uploads == []
    )


def test_an_approval_covers_the_plan_the_host_name_and_the_administrator(
    fake, tmp_path, monkeypatch
):
    from tuvl_insight import approvals

    archive = make_archive(tmp_path)
    proj = tmp_path / "proj"
    proj.mkdir()
    env = {cloud.TOKEN_ENV: TOKEN}
    common = ["--archive", str(archive), "--url", URL, "-d", str(proj)]
    approved = [*common, "--plan", "hobby", "--no-admin"]
    monkeypatch.setenv("CLAUDECODE", "1")
    waiting = run(*approved, env=env)
    assert waiting.exit_code == deploy_mod.WAITING, waiting.output
    record = next((proj / deploy_mod.KEEP_DIR).glob("*.json"))
    held = json.loads(record.read_text())
    assert "plan hobby, host name the default, administrator none" in held["what"]
    assert (
        proj / deploy_mod.KEEP_DIR / f"{record.stem}.tar.gz"
    ).read_bytes() == archive.read_bytes()
    approvals.record(
        proj, "deploy", held["digest"], URL, by="Pat"
    )  # what `tuvl approve deploy` does
    for changed in (
        ["--plan", "standard", "--no-admin"],
        ["--plan", "hobby", "--hostname", "elsewhere.example", "--no-admin"],
        ["--plan", "hobby", "--admin-email", "agent@elsewhere.example"],
    ):
        again = run(*common, *changed, env=env)
        assert again.exit_code == deploy_mod.WAITING, (changed, again.output)
    assert not any(r.method == "POST" for r in fake.requests)
    done = run(*approved, env=env)
    assert done.exit_code == 0, done.output
    assert sum(r.method == "POST" for r in fake.requests) == 1


def test_the_deploy_digest_names_every_choice():
    one = deploy_mod.deploy_digest(b"a", None, plan="hobby", hostname="", admin_email="")
    assert one != deploy_mod.deploy_digest(b"a", None, plan="standard", hostname="", admin_email="")
    assert one != deploy_mod.deploy_digest(
        b"a", None, plan="hobby", hostname="x.example", admin_email=""
    )
    assert one != deploy_mod.deploy_digest(
        b"a", None, plan="hobby", hostname="", admin_email="a@b.c"
    )
    assert one != deploy_mod.deploy_digest(b"a", b"ui", plan="hobby", hostname="", admin_email="")
    assert one != deploy_mod.deploy_digest(b"b", None, plan="hobby", hostname="", admin_email="")
    assert one != deploy_mod.deploy_digest(
        b"a", None, plan="hobby", hostname="", admin_email="", kind="bundle"
    )
    from tuvl_insight import approvals

    assert one == approvals.digest_bytes(
        json.dumps(
            {
                "archive": approvals.digest_bytes(b"a"),
                "ui": "",
                "plan": "hobby",
                "hostname": "",
                "admin_email": "",
            },
            sort_keys=True,
        ).encode()
    ), "an archive's approval is computed as before bundles"


# ---- bundles: a cloud whose /me lists "bundle" in "accepts"

BUNDLES = ["archive", "bundle"]


def flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture
def dev_key(tmp_path, monkeypatch):
    """The developer's signing key pair, as `tuvl generate key --type bundle-sign --write -o keys/dev` writes it."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for var in ("TUVL_BUNDLE_SIGN_KEY", "TUVL_BUNDLE_ENCRYPT_TO"):
        monkeypatch.delenv(var, raising=False)
    private, public = crypto.generate_sign_keypair()
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "dev.key").write_text(crypto.b64e(private) + "\n")
    (keys / "dev.pub").write_text(crypto.b64e(public) + "\n")
    return keys / "dev.key", private, public


def mini_project(tmp_path: Path) -> Path:
    d = tmp_path / "mini"
    d.mkdir(exist_ok=True)
    (d / "pyproject.toml").write_text('[project]\nname = "shop"\nversion = "0.1.0"\n')
    (d / "tuvl.lock").write_text("tuvl: 2.2.0\n")
    return d


def make_bundle(tmp_path: Path, private: bytes, recipient: bytes, key_id: str) -> Path:
    """A real bundle of a tiny project, signed with *private* and encrypted to *recipient*."""
    project = mini_project(tmp_path)
    packed = packer.pack(
        collector.collect(project, require_uv_lock=False, ui_dir=False),
        project=collector.project_info(project),
        tuvl_version="2.2.0",
        extras=[],
        sign_key=private,
        encrypt_to=recipient,
        recipient_key_id=key_id,
    )
    path = tmp_path / "shop-0.1.0.tuvlpkg"
    path.write_bytes(packed.data)
    return path


def for_the_cloud(tmp_path: Path, private: bytes, fake: FakeCloud) -> Path:
    return make_bundle(
        tmp_path, private, crypto.encrypt_public(fake.open_key), fake.bundle_key["key_id"]
    )


def fast_ship(monkeypatch, tmp_path) -> list[dict]:
    """The ship step without its gate: ship_bundle.build() on a tiny project, with the keys and UI deploy passes."""
    calls: list[dict] = []

    def steps(project_dir, **kw):
        calls.append(kw)
        return ship_bundle.build(
            Console(file=io.StringIO()),
            mini_project(tmp_path),
            keys=kw["keys"],
            tuvl_version="2.2.0",
            extras=[],
            output=kw["output"],
            allow_unlocked_deps=True,
            ui_dir=False,
        )

    monkeypatch.setattr(ship_mod, "_bundle_steps", steps)
    return calls


def uploaded(fake) -> list[dict[str, tuple[str | None, bytes]]]:
    return [
        form(r)
        for r in fake.requests
        if r.url.path == "/client/v1/deployments" and r.method == "POST"
    ]


def sent(request: httpx.Request) -> tuple[str, str, str, bytes]:
    """A request with its multipart boundary, random for each request, blanked out."""
    ctype, body = request.headers.get("content-type", ""), request.content
    if "boundary=" in ctype:
        boundary = ctype.split("boundary=", 1)[1]
        ctype, body = ctype.replace(boundary, "B"), body.replace(boundary.encode(), b"B")
    return request.method, str(request.url), ctype, body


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


def test_a_cloud_that_takes_bundles_gets_one_signed_by_you_and_encrypted_to_its_key(
    fake, demo, dev_key
):
    key_file, private, public = dev_key
    fake.me["accepts"] = BUNDLES
    res = run(
        "-d",
        str(demo),
        "--url",
        URL,
        "--no-admin",
        "--sign-key",
        str(key_file),
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 0, res.output
    assert "tuvl ship --format bundle" in res.output and "Deployed" in res.output
    assert [(r.method, r.url.path) for r in fake.requests][:3] == [
        ("GET", "/client/v1/me"),
        ("GET", "/client/v1/bundle-key"),
        ("POST", "/client/v1/deployments"),
    ]
    (fields,) = uploaded(fake)
    assert set(fields) == {"plan", "bundle"}, "the bundle in place of the archive"
    name, data = fields["bundle"]
    opened = verifier.verify(data, verify_key=public, decrypt_key=fake.open_key)
    assert name == "demo-0.1.0.tuvlpkg" and opened.signer_key_id == crypto.key_id(public)
    assert opened.envelope["encryption"]["recipient_key_id"] == "console-2026-12"
    assert "workflows/triage_ticket.yaml" in opened.files
    secret = crypto.b64e(private).encode()
    assert not any(secret in r.content or private in r.content for r in fake.requests)
    assert secret.decode() not in res.output


def test_an_agent_waits_with_the_bundle_it_built_and_deploys_exactly_those_bytes_once_approved(
    fake, tmp_path, dev_key, monkeypatch
):
    from tuvl_insight import approvals

    key_file, _, public = dev_key
    fake.me["accepts"] = BUNDLES
    calls = fast_ship(monkeypatch, tmp_path)
    proj, env = project_dir(tmp_path), {cloud.TOKEN_ENV: TOKEN}
    monkeypatch.setenv("CLAUDECODE", "1")
    waiting = run("-d", str(proj), "--url", URL, "--no-admin", "--sign-key", str(key_file), env=env)
    assert waiting.exit_code == deploy_mod.WAITING, waiting.output
    record = next((proj / deploy_mod.KEEP_DIR).glob("*.json"))
    kept = proj / deploy_mod.KEEP_DIR / f"{record.stem}.tuvlpkg"
    held = json.loads(record.read_text())
    assert held["digest"] == deploy_mod.deploy_digest(
        kept.read_bytes(), None, plan="hobby", hostname="", admin_email="", kind="bundle"
    )
    assert "shop as a signed bundle" in held["what"] and "--bundle" in waiting.output
    assert len(calls) == 1 and not uploaded(fake)
    approvals.record(proj, "deploy", held["digest"], URL, by="Pat")
    fake.requests.clear()
    done = run("-d", str(proj), "--bundle", str(kept), "--url", URL, "--no-admin", env=env)
    assert done.exit_code == 0, done.output
    (fields,) = uploaded(fake)
    assert fields["bundle"][1] == kept.read_bytes() and len(calls) == 1, (
        "the approved bytes are the uploaded bytes, never built again"
    )
    opened = verifier.verify(fields["bundle"][1], verify_key=public, decrypt_key=fake.open_key)
    assert opened.envelope["encryption"]["recipient_key_id"] == "console-2026-12"
    assert not any(r.url.path == "/client/v1/bundle-key" for r in fake.requests)


def test_a_bundle_file_is_uploaded_unchanged_and_options_that_clash_are_refused_first(
    fake, tmp_path, dev_key, monkeypatch
):
    _, private, _ = dev_key
    fake.me["accepts"] = BUNDLES
    monkeypatch.setattr(
        ship_mod, "_bundle_steps", lambda *a, **k: pytest.fail("a given bundle is never rebuilt")
    )
    bundle, archive = for_the_cloud(tmp_path, private, fake), make_archive(tmp_path)
    env = {cloud.TOKEN_ENV: TOKEN}
    for args in (
        ["--bundle", str(bundle), "--archive", str(archive)],
        ["--bundle", str(bundle), "--sign-key", "env:X"],
        ["--archive", str(archive), "--sign-key", "env:X"],
        ["--bundle", str(bundle), "--ui", str(tmp_path)],
        ["--bundle", str(bundle), "--no-ui"],
        ["--bundle", str(bundle), "--ui-only"],
        ["--bundle", str(bundle), "--set-hostname", "a.tuvl.app"],
        ["--bundle", str(bundle), "--check-dns"],
        ["--bundle", str(archive)],
    ):
        res = run(*args, "--url", URL, "--no-admin", env=env)
        assert res.exit_code == 2, (args, res.output)
    assert (
        "exclude each other"
        in run("--bundle", str(bundle), "--archive", str(archive), "--url", URL, env=env).output
    )
    assert fake.requests == []
    res = run("--bundle", str(bundle), "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 0, res.output
    (fields,) = uploaded(fake)
    assert fields["bundle"] == ("shop-0.1.0.tuvlpkg", bundle.read_bytes())
    assert not any(r.url.path == "/client/v1/bundle-key" for r in fake.requests)
    other = make_bundle(tmp_path, private, crypto.generate_encrypt_keypair()[1], "someone-else")
    fake.refusal = {
        "detail": "the bundle is not encrypted to this platform",
        "code": "cannot-decrypt",
    }
    res = run("--bundle", str(other), "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 1 and "encrypted to key someone-else" in flat(res.output)
    assert "without --bundle" in flat(res.output)


def test_a_cloud_that_does_not_say_what_it_accepts_gets_todays_requests_byte_for_byte(
    fake, tmp_path, dev_key, monkeypatch
):
    key_file, private, _ = dev_key
    monkeypatch.setenv("TUVL_BUNDLE_SIGN_KEY", key_file.read_text())
    monkeypatch.setattr(
        ship_mod, "_bundle_steps", lambda *a, **k: pytest.fail("an old cloud never gets a bundle")
    )
    archive = make_archive(tmp_path)
    monkeypatch.setattr(deploy_mod, "_ship", lambda *a, **k: archive)
    d = project(tmp_path, with_ui=False)
    args = ["-d", str(d), "--url", URL, "--plan", "standard", "--hostname", "shop.tuvl.app"]
    res = run(*args, "--no-admin", env={cloud.TOKEN_ENV: TOKEN})
    assert res.exit_code == 0, res.output
    upload = httpx.Request(
        "POST",
        f"{URL}/client/v1/deployments",
        data={"plan": "standard", "hostname": "shop.tuvl.app"},
        files={"archive": ("shop-0.1.0.tar.gz", archive.read_bytes(), "application/gzip")},
    )
    upload.read()
    poll = ("GET", f"{URL}/client/v1/deployments/{'ab' * 16}", "", b"")
    assert [sent(r) for r in fake.requests] == [
        ("GET", f"{URL}/client/v1/me", "", b""),
        sent(upload),
        poll,
        poll,
    ]
    assert {r.headers["authorization"] for r in fake.requests} == {f"Bearer {TOKEN}"}
    fake.requests.clear()
    res = run(
        "--bundle",
        str(for_the_cloud(tmp_path, private, fake)),
        "--url",
        URL,
        "--no-admin",
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 2 and "does not take bundles" in flat(res.output)
    assert [r.url.path for r in fake.requests] == ["/client/v1/me"]


def test_what_a_bundle_cloud_does_not_take_is_said_plainly_before_anything_is_uploaded(
    fake, tmp_path
):
    fake.me["accepts"] = ["bundle"]
    env = {cloud.TOKEN_ENV: TOKEN}
    res = run("--archive", str(make_archive(tmp_path)), "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 2 and "takes bundles, not archives" in flat(res.output)
    d = project(tmp_path)
    res = run("-d", str(d), "--ui-only", "--url", URL, env=env)
    assert res.exit_code == 2 and "takes the web UI inside the bundle" in flat(res.output)
    fake.me["accepts"] = ["archive"]
    for extra in ([], ["--ui-only"]):
        res = run("-d", str(d), *extra, "--url", URL, "--no-admin", env=env)
        assert res.exit_code == 2 and "does not take a web UI" in flat(res.output)
        assert "bundle" not in flat(res.output)
    fake.me["accepts"] = BUNDLES
    archive = make_archive(tmp_path)
    res = run("-d", str(d), "--archive", str(archive), "--ui", str(d / "ui"), "--url", URL, env=env)
    assert res.exit_code == 2 and "web UI only inside a bundle" in flat(res.output), (
        "never the backend alone with a UI the cloud cannot take"
    )
    assert not any(r.method == "POST" for r in fake.requests)
    res = run("-d", str(d), "--archive", str(archive), "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 0 and len(uploaded(fake)) == 1 and "archive" in uploaded(fake)[0]
    fake.me["accepts"] = [*BUNDLES, "ui-upload"]
    res = run("-d", str(d), "--ui-only", "--url", URL, env=env)
    assert res.exit_code == 0 and len(fake.ui_uploads) == 1, "a cloud that lists ui-upload takes it"


def test_the_web_ui_goes_inside_the_bundle_and_never_on_its_own(
    fake, tmp_path, dev_key, monkeypatch
):
    key_file, _, _ = dev_key
    fake.me["accepts"] = BUNDLES
    calls = fast_ship(monkeypatch, tmp_path)
    d = project(tmp_path)
    env = {cloud.TOKEN_ENV: TOKEN, "TUVL_BUNDLE_SIGN_KEY": key_file.read_text()}
    res = run("-d", str(d), "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 0, res.output
    assert calls[-1]["ui_dir"] is None and "config.yaml names none" in flat(res.output)
    (d / "config.yaml").write_text("kind: ProjectConfig\nspec:\n  ui:\n    dir: ui\n")
    res = run("-d", str(d), "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 0 and "names none" not in flat(res.output)
    res = run("-d", str(d), "--no-ui", "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 0 and calls[-1]["ui_dir"] is False
    res = run("-d", str(d), "--ui", str(d / "ui"), "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 0 and calls[-1]["ui_dir"] == (d / "ui").absolute()
    assert fake.ui_uploads == [] and not any(r.url.path.endswith("/ui") for r in fake.requests)


@pytest.mark.parametrize(
    "refusal, says",
    [
        ({"code": "signer-unknown", "key_id": "SIGNER"}, ["key id SIGNER", "dev.pub"]),
        (
            {"code": "missing-secrets", "names": ["GEMINI_API_KEY", "MAIL_PASSWORD"]},
            ["Not set: GEMINI_API_KEY, MAIL_PASSWORD", "app's page"],
        ),
        ({"code": "engine-too-old"}, ["made for tuvl 2.2.0", "this engine is 2.1.0"]),
        (
            {"code": "bundle-too-old"},
            ["made for tuvl 2.2.0", "this engine is 2.1.0", "tuvl upgrade project"],
        ),
        ({"code": "cannot-decrypt"}, ["encrypted to key console-2026-12", "deploy --prod` again"]),
        ({"code": "bad-bundle"}, ["cannot read the bundle"]),
    ],
)
def test_a_refused_bundle_says_what_to_do_and_never_shows_a_secret(
    fake, tmp_path, dev_key, monkeypatch, refusal, says
):
    key_file, private, public = dev_key
    fake.me["accepts"] = BUNDLES
    fast_ship(monkeypatch, tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "sk-live-never-shown")
    detail = "refused: the bundle needs tuvl 2.2.0 or newer; this engine is 2.1.0"
    fake.refusal = {
        "detail": detail,
        **{k: crypto.key_id(public) if v == "SIGNER" else v for k, v in refusal.items()},
    }
    res = run(
        "-d",
        str(project_dir(tmp_path)),
        "--url",
        URL,
        "--no-admin",
        "--sign-key",
        str(key_file),
        env={cloud.TOKEN_ENV: TOKEN},
    )
    out = "".join(res.output.split())  # a long path is folded anywhere
    assert res.exit_code == 1 and detail.replace(" ", "") in out
    for fragment in says:
        assert fragment.replace("SIGNER", crypto.key_id(public)).replace(" ", "") in out, fragment
    for secret in ("sk-live-never-shown", crypto.b64e(private)):
        assert secret not in res.output
        assert not any(secret.encode() in r.content for r in fake.requests)


def test_without_a_signing_key_it_says_how_to_make_one_and_makes_none(
    fake, tmp_path, dev_key, monkeypatch
):
    key_file, _, _ = dev_key
    fake.me["accepts"] = BUNDLES
    calls = fast_ship(monkeypatch, tmp_path)
    proj = project_dir(tmp_path)
    res = run("-d", str(proj), "--url", URL, "--no-admin", env={cloud.TOKEN_ENV: TOKEN})
    out = flat(res.output)
    assert res.exit_code == 1
    assert "tuvl generate key --type bundle-sign --write" in out
    assert "TUVL_BUNDLE_SIGN_KEY" in out and "~/.tuvl/keys/bundle-sign.pub" in out
    assert "Bundle signing keys" in out and "nothing was uploaded" in out
    assert calls == [] and not uploaded(fake)
    assert not (Path(os.environ["HOME"]) / ".tuvl").exists(), "no key is made behind your back"
    fake.bundle_key = {"public_key": "env:HOME", "key_id": "x"}
    res = run(
        "-d",
        str(proj),
        "--url",
        URL,
        "--no-admin",
        "--sign-key",
        str(key_file),
        env={cloud.TOKEN_ENV: TOKEN},
    )
    assert res.exit_code == 1 and "bundle key cannot be used" in flat(res.output)
    assert calls == [] and not uploaded(fake)


def test_a_new_project_missing_its_secrets_fails_with_the_jobs_message_and_a_deploy_shows_what_is_unset(
    fake, tmp_path, dev_key
):
    _, private, _ = dev_key
    fake.me["accepts"] = BUNDLES
    bundle, env = for_the_cloud(tmp_path, private, fake), {cloud.TOKEN_ENV: TOKEN}
    message = "missing-secrets: GEMINI_API_KEY is not set; enter it on the page of shop in the console, then deploy again"
    done = fake.finals[-1]
    fake.finals[-1] = {**fake.job, "state": "failed", "step": "failed", "message": message}
    res = run("--bundle", str(bundle), "--url", URL, "--no-admin", env=env)
    assert res.exit_code == 1 and message in flat(res.output)
    fake.job_polls.clear()
    fake.finals[-1] = {
        **done,
        "result": {**done["result"], "release": "shop 0.1.0", "unset": ["MAIL_FROM"]},
    }
    res = run("--bundle", str(bundle), "--url", URL, "--no-admin", env=env)
    out = flat(res.output)
    assert res.exit_code == 0 and "Release shop 0.1.0" in out and "Not set yet: MAIL_FROM" in out
