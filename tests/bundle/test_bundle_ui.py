"""A web UI in a bundle: which files ship under ``ui/``, the manifest entry, and how a bundle app serves them."""

from __future__ import annotations

import hashlib
import json
import os
import tarfile
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
from fastapi import FastAPI
from typer.testing import CliRunner

from tests.bundle import runtime_project, vector
from tests.bundle.test_bundle import signed
from tests.bundle.test_bundle_runtime import (
    DECRYPT,
    VERIFY,
    own_database,  # noqa: F401 - shared fixture
    runtime_env,
)
from tuvl.api.webui import mount_ui
from tuvl.bundle import BundleError, collector, crypto, packer, ui, verifier
from tuvl.bundle.runtime import BundleRuntime
from tuvl.cli import app

PNG = b"\x89PNG\r\n\x1a\n\0\0" + b"AKIAABCDEFGHIJKLMNOP"
UI_FILES: dict[str, bytes] = {
    "index.html": b"<!doctype html><title>app</title>",
    "js/app.js": b"fetch('/api/screen')",
    "assets/logo.png": PNG,
    "serve.py": b"print('dev proxy')",
    "specs/page.yaml": b"kind: UiSpec",
    "tests/app.test.js": b"test()",
    "node_modules/lib/x.js": b"x",
    "__pycache__/serve.cpython-313.pyc": b"\0",
    "Thumbs.db": b"\0",
    ".env": b"TOKEN=x",
    ".cache/f": b"x",
}


def write_ui(folder: Path, files: dict[str, bytes] = UI_FILES) -> Path:
    for rel, data in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(data)
    return folder


def configure(project: Path, folder: str = "ui") -> None:
    (project / "config.yaml").write_text(f"kind: ProjectConfig\nspec:\n  ui:\n    dir: {folder}\n")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = vector.write_project(tmp_path / "refund_flow")
    write_ui(root / "web")
    configure(root, "web")
    return root


def pack(collection: collector.Collection) -> verifier.Verified:
    packed = packer.pack(
        collection,
        project=collector.project_info(collection.root),
        tuvl_version="2.1.1",
        extras=[],
        sign_key=vector.SIGN_SEED,
        encrypt_to=None,
    )
    return verifier.verify(packed.data, verify_key=crypto.sign_public(vector.SIGN_SEED))


def listing_sha256(hashes: dict[str, str]) -> str:
    lines = "".join(f"{p} {hashes[p]}\n" for p in sorted(hashes) if p.startswith("ui/"))
    return hashlib.sha256(lines.encode()).hexdigest()


# ── what ships ───────────────────────────────────────────────────────────────


def test_the_configured_folder_ships_under_ui_and_the_manifest_describes_it(project: Path) -> None:
    collection = collector.collect(project)
    assert collection.ui is not None
    assert [f for f in collection.files if f.startswith("ui/")] == [
        "ui/assets/logo.png",
        "ui/index.html",
        "ui/js/app.js",
    ]
    assert not [f for f in collection.files if f.startswith("web/")]
    assert set(collection.ui.skipped) == {
        ".cache",
        ".env",
        "Thumbs.db",
        "__pycache__",
        "node_modules",
        "serve.py",
        "specs",
        "tests",
    }
    verified = pack(collection)
    assert verified.files["ui/js/app.js"] == UI_FILES["js/app.js"]
    assert verified.files["ui/assets/logo.png"] == PNG
    assert verified.manifest is not None
    assert verified.manifest["manifest_version"] == "1"
    assert verified.manifest["ui"] == {
        "dir": "ui",
        "index": "ui/index.html",
        "files": 3,
        "sha256": listing_sha256(verified.manifest["file_hashes"]),
    }
    assert ui.from_manifest(verified.manifest) == {
        rel: hashlib.sha256(UI_FILES[rel]).hexdigest()
        for rel in ("assets/logo.png", "index.html", "js/app.js")
    }


def test_without_the_setting_or_with_no_ui_nothing_changes(project: Path) -> None:
    left_out = pack(collector.collect(project, ui_dir=False))
    assert left_out.manifest is not None and "ui" not in left_out.manifest
    assert not [f for f in left_out.files if f.startswith(("ui/", "web/"))]
    (project / "config.yaml").write_text("kind: ProjectConfig\nspec: {}\n")
    unset = collector.collect(project)
    assert unset.ui is None and not [f for f in unset.files if f.startswith(("ui/", "web/"))]


def test_a_folder_given_explicitly_wins_over_the_setting(project: Path) -> None:
    write_ui(project / "site", {"index.html": b"<p>site</p>"})
    collection = collector.collect(project, ui_dir=Path("site"))
    assert [f for f in collection.files if f.startswith("ui/")] == ["ui/index.html"]
    assert collection.read("ui/index.html") == b"<p>site</p>"
    absolute = collector.collect(project, ui_dir=project / "site")
    assert absolute.ui is not None and absolute.ui.source == (project / "site").resolve()


def test_a_ui_needs_an_index_at_its_top(project: Path) -> None:
    (project / "web" / "index.html").rename(project / "web" / "js" / "index.html")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "ui_no_index"


@pytest.mark.parametrize(
    "rel", ["api/x.js", "auth/callback.html", "Health", "models/m.js", "admin/index.html"]
)
def test_a_ui_file_where_the_engine_answers_is_refused(project: Path, rel: str) -> None:
    write_ui(project / "web", {rel: b"x"})
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "ui_reserved_path"
    assert rel.split("/")[0] in caught.value.message


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("../outside", "bad_ui_dir"),
        (".", "bad_ui_dir"),
        ("/somewhere/else", "ui_outside_project"),
        ("missing", "ui_not_found"),
        ("pyproject.toml", "ui_not_found"),
    ],
)
def test_the_ui_folder_is_a_folder_inside_the_project(project: Path, value: str, code: str) -> None:
    configure(project, value)
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == code


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_ui_folder_reached_through_a_link_is_refused(project: Path) -> None:
    (project / "linked").symlink_to(project / "web")
    configure(project, "linked")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "symlink"


def test_the_ui_cannot_overlap_the_files_the_bundle_carries(project: Path) -> None:
    (project / "agents" / "index.html").write_text("<p>agents</p>")
    configure(project, "agents")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "ui_path_conflict" and "agents/" in caught.value.message
    configure(project, "web")
    (project / "UI").mkdir()
    (project / "UI" / "system.yaml").write_text("kind: SystemConfig\nspec: {}\n")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "ui_path_conflict" and "UI/system.yaml" in caught.value.message


def test_ui_text_is_scanned_for_credentials_but_binary_files_are_not(project: Path) -> None:
    assert collector.collect(project).ui is not None, "the PNG holds an AKIA… string and passes"
    write_ui(project / "web", {"js/config.js": b"const key = 'AKIAABCDEFGHIJKLMNOP';\n"})
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "secret_found" and "web/js/config.js:1" in caught.value.message
    (project / "web" / "js" / "config.js").unlink()
    write_ui(project / "web", {"certs/server.pem": b"x"})
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "denied_file"


def _resigned(verified: verifier.Verified, change: dict[str, Any]) -> bytes:
    """A correctly signed, unencrypted bundle whose manifest differs from the payload by *change*."""
    assert verified.manifest is not None
    manifest = {**verified.manifest, **change}
    files = {**verified.files, "bundle-manifest.json": packer.canonical_json(manifest)}
    return signed(packer.payload(files))


def test_a_ui_entry_that_does_not_match_the_payload_is_refused(
    project: Path, tmp_path: Path
) -> None:
    verified = pack(collector.collect(project))
    assert verified.manifest is not None
    key = crypto.sign_public(vector.SIGN_SEED)
    entry = verified.manifest["ui"]

    untouched = _resigned(verified, {})
    assert verifier.verify(untouched, verify_key=key).manifest is not None
    for wrong in ({"sha256": "0" * 64}, {"files": 99}, {"index": "ui/js/app.js"}):
        with pytest.raises(BundleError) as caught:
            verifier.verify(_resigned(verified, {"ui": {**entry, **wrong}}), verify_key=key)
        assert caught.value.code == "bad_manifest"
    with pytest.raises(BundleError) as caught:
        verifier.verify(_resigned(verified, {"ui": "ui"}), verify_key=key)
    assert caught.value.code == "bad_manifest"

    path = tmp_path / "tampered.tuvlpkg"
    path.write_bytes(_resigned(verified, {"ui": {**entry, "sha256": "0" * 64}}))
    args = ["verify", "bundle", str(path), "--verify-key", crypto.b64e(key), "--json"]
    done = CliRunner().invoke(app, args)
    assert done.exit_code == 1 and json.loads(done.output)["error"]["code"] == "bad_manifest"
    path.write_bytes(untouched)
    assert CliRunner().invoke(app, args).exit_code == 0


def test_a_bundle_without_a_ui_entry_still_verifies(tmp_path: Path) -> None:
    project = vector.write_project(tmp_path / "refund_flow")
    verified = pack(collector.collect(project))
    assert verified.manifest is not None and "ui" not in verified.manifest


def test_the_ui_entry_must_match_the_files_under_ui() -> None:
    hashes = {"ui/index.html": "a" * 64, "ui/app.js": "b" * 64, "agents/x.py": "c" * 64}
    entry = ui.manifest_entry(hashes)
    assert ui.from_manifest({"file_hashes": hashes}) is None
    assert ui.from_manifest({"file_hashes": hashes, "ui": entry}) == {
        "index.html": "a" * 64,
        "app.js": "b" * 64,
    }
    for wrong in ({"files": 3}, {"sha256": "0" * 64}, {"dir": "agents"}, {"index": "ui/app.js"}):
        with pytest.raises(BundleError):
            ui.from_manifest({"file_hashes": hashes, "ui": {**entry, **wrong}})
    without_index = {"ui/app.js": "b" * 64}
    with pytest.raises(BundleError):
        ui.from_manifest({"file_hashes": without_index, "ui": ui.manifest_entry(without_index)})


def test_a_bundle_over_the_limits_is_refused_when_packing(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for sizes in ([0], [1, 511, 512, 513], [10_000] * 7, [3] * 40):
        files = {f"f{i}": b"x" * size for i, size in enumerate(sizes)}
        expected = len(packer.ustar(sorted(files.items())))
        monkeypatch.setattr(packer, "MAX_UNCOMPRESSED_BYTES", expected)
        packer.check_limits(files)
        monkeypatch.setattr(packer, "MAX_UNCOMPRESSED_BYTES", expected - 1)
        with pytest.raises(BundleError) as caught:
            packer.check_limits(files)
        assert caught.value.code == "payload_too_large"
    monkeypatch.undo()
    collection = collector.collect(project)
    monkeypatch.setattr(packer, "MAX_FILES", len(collection.files))
    with pytest.raises(BundleError) as caught:
        pack(collection)
    assert caught.value.code == "too_many_files"


def test_tarfile_block_sizes_are_the_ones_the_limit_counts() -> None:
    assert (tarfile.BLOCKSIZE, tarfile.RECORDSIZE) == (512, 10240)


# ── serving ──────────────────────────────────────────────────────────────────


class _Bundle:
    def __init__(self, root: Path, manifest: dict[str, Any]) -> None:
        self.ui_dir = root
        self.manifest = manifest


def _served_app(tmp_path: Path, files: dict[str, bytes]) -> FastAPI:
    root = write_ui(tmp_path / "extract" / "ui", files)
    (tmp_path / "extract" / "agents").mkdir()
    (tmp_path / "extract" / "agents" / "secret.py").write_text("KEY = 1\n")
    hashes = {f"ui/{rel}": hashlib.sha256(data).hexdigest() for rel, data in files.items()}
    app = FastAPI()

    @app.get("/settings")
    async def settings_route() -> dict[str, str]:
        return {"from": "route"}

    @app.post("/orders")
    async def orders() -> dict[str, str]:
        return {"from": "route"}

    @app.get("/api/known")
    async def known() -> dict[str, str]:
        return {"from": "route"}

    app.state.bundle = _Bundle(root, {"file_hashes": hashes, "ui": ui.manifest_entry(hashes)})
    return app


async def _get(app: FastAPI, path: str, **headers: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bundle") as client:
        return await client.get(path, headers=headers)


SERVED = {
    "index.html": b"<!doctype html><p>index</p>",
    "assets/app.css": b"body{}",
    "js/app.js": b"export {}",
    "data/blob.bin": b"\0\1",
    "settings": b"shadowed by the route",
    ".hidden": b"never",
}


async def test_files_the_page_and_the_engine_answer_each_their_own_paths(tmp_path: Path) -> None:
    app = _served_app(tmp_path, SERVED)
    with structlog.testing.capture_logs() as logs:
        assert mount_ui(app) is not None
    shadowed = [e["file"] for e in logs if e["event"] == "ui.file.shadowed"]
    assert shadowed == ["ui/settings"]

    css = await _get(app, "/assets/app.css")
    assert css.status_code == 200 and css.content == b"body{}"
    assert css.headers["content-type"] == "text/css; charset=utf-8"
    assert css.headers["cache-control"] == "no-cache"
    assert css.headers["x-content-type-options"] == "nosniff"
    assert css.headers["etag"] == f'"{hashlib.sha256(b"body{}").hexdigest()}"'
    js = await _get(app, "/js/app.js")
    assert js.headers["content-type"] == "text/javascript; charset=utf-8"
    blob = await _get(app, "/data/blob.bin")
    assert blob.headers["content-type"] == "application/octet-stream"

    same = await _get(app, "/assets/app.css", **{"If-None-Match": css.headers["etag"]})
    assert same.status_code == 304 and not same.content

    page = await _get(app, "/orders/42/edit", accept="text/html,application/xhtml+xml,*/*;q=0.8")
    assert page.status_code == 200 and page.content == SERVED["index.html"]
    assert page.headers["vary"] == "Accept" and page.headers["cache-control"] == "no-cache"
    assert (await _get(app, "/", accept="text/html")).content == SERVED["index.html"]

    for path, accept in (
        ("/js/missing.js", "*/*"),
        ("/orders/42/edit", "application/json"),
        ("/orders/42/edit", "text/html;q=0"),
        ("/api/unknown", "text/html"),
        ("/models/thing/1", "text/html"),
        ("/admin/unknown", "text/html"),
        ("/.hidden", "*/*"),
        ("/agents/secret.py", "*/*"),
        ("/../agents/secret.py", "*/*"),
        ("/ui/index.html", "*/*"),
    ):
        missing = await _get(app, path, accept=accept)
        assert missing.status_code == 404, path
        assert missing.json() == {"detail": "Not Found"}, path

    assert (await _get(app, "/settings")).json() == {"from": "route"}
    assert (await _get(app, "/api/known")).json() == {"from": "route"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bundle") as client:
        assert (await client.get("/orders", headers={"accept": "text/html"})).status_code == 405
        assert (await client.post("/assets/app.css")).status_code == 404
        head = await client.head("/assets/app.css")
        assert head.status_code == 200 and not head.content
        assert head.headers["content-length"] == str(len(b"body{}"))


async def _raw_get(app: FastAPI, path: str) -> list[dict[str, Any]]:
    """The ASGI messages for a GET of *path* exactly as written: no client normalizes it first."""
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"accept", b"*/*")],
        "server": ("bundle", 80),
    }
    await app(scope, receive, send)
    return sent


async def test_a_raw_path_outside_the_ui_is_never_read(tmp_path: Path) -> None:
    app = _served_app(tmp_path, SERVED)
    mount_ui(app)
    for raw in (
        "/../agents/secret.py",
        "/%2e%2e/agents/secret.py",
        "//index.html",
        "/js/../../agents/secret.py",
        "/js/..%2f..%2fagents/secret.py",
    ):
        sent = await _raw_get(app, raw)
        assert sent[0]["status"] == 404, raw
        assert b"KEY" not in b"".join(m.get("body", b"") for m in sent)


def test_mount_ui_is_off_without_a_bundle_ui_or_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl.core.config import settings

    assert mount_ui(FastAPI()) is None
    app = _served_app(tmp_path, SERVED)
    monkeypatch.setattr(settings, "tuvl_serve_ui", False)
    assert mount_ui(app) is None and not hasattr(app.state, "web_ui")
    monkeypatch.undo()
    first = mount_ui(app)
    assert first is not None and mount_ui(app) is first


# ── a bundle app ─────────────────────────────────────────────────────────────

_PAGE_WORKFLOW = """\
    kind: Workflow
    version: tuvl/v2
    metadata: {{ name: {name} }}
    spec:
      trigger:
        http: {{ path: {path}, method: GET, public: true }}
        input: {{ page: str }}
      agents:
        - id: echo
          description: Echo the page
          engine: code
          effect: read
          code: {{ run: echo_page }}
          inputs: {{ page: str }}
          outputs: {{ page: str }}
          routes: {{ default: END, error: END.failed }}
      outputs:
        default: {{ status: 200, body: {{ page: "{{{{ page }}}}" }} }}
        failed: {{ status: 422, body: {{ error: failed }} }}
    """
APP_UI = {
    "index.html": b"<!doctype html><p>screening</p>",
    "assets/app.css": b"p{}",
    "config.js": b'window.APP = { apiBase: "" };',
    "serve.py": b"print('dev proxy')",
}


def _ui_bundle(tmp_path: Path) -> Path:
    root = runtime_project.write(tmp_path / "src")
    for name, path in (("settings_api", "/settings"), ("assets_api", "/assets")):
        (root / "workflows" / f"{name}.yaml").write_text(
            textwrap.dedent(_PAGE_WORKFLOW.format(name=name, path=path))
        )
    (root / "agents" / "echo_page.py").write_text(
        'from tuvl import agent\n\n\n@agent("echo_page")\nasync def echo_page(inp, ctx):\n'
        '    return {"page": inp.page}\n'
    )
    write_ui(root / "ui", APP_UI)
    configure(root)
    packed = packer.pack(
        collector.collect(root),
        project=collector.project_info(root),
        tuvl_version="2.1.1",
        extras=[],
        sign_key=vector.SIGN_SEED,
        encrypt_to=crypto.encrypt_public(vector.RECIPIENT_PRIVATE),
    )
    out = tmp_path / "screening.tuvlpkg"
    out.write_bytes(packed.data)
    return out


@pytest.fixture
def ui_prepared(tmp_path: Path) -> Iterator[Any]:
    bundle = BundleRuntime.prepare(_ui_bundle(tmp_path), verify_key=VERIFY, decrypt_key=DECRYPT)
    yield bundle
    bundle.cleanup()


def test_a_prepared_bundle_names_its_ui_folder(ui_prepared: Any, tmp_path: Path) -> None:
    assert ui_prepared.ui_dir == ui_prepared.extract_dir / "ui"
    assert (ui_prepared.ui_dir / "index.html").read_bytes() == APP_UI["index.html"]
    assert not (ui_prepared.ui_dir / "serve.py").exists()
    plain = runtime_project.bundle(tmp_path / "plain", tmp_path / "plain.tuvlpkg")
    other = BundleRuntime.prepare(plain, verify_key=VERIFY, decrypt_key=DECRYPT)
    try:
        assert other.ui_dir is None
    finally:
        other.cleanup()


async def _requests(app: FastAPI, *calls: tuple[str, str, dict[str, str]]) -> list[httpx.Response]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://bundle") as client:
            return [await client.request(m, p, headers=h) for m, p, h in calls]


async def test_a_bundle_app_serves_its_ui_after_the_engine_and_workflow_routes(
    ui_prepared: Any,
    own_database: str,  # noqa: F811
) -> None:
    running = ui_prepared.start(env=runtime_env(own_database))
    try:
        html = {"accept": "text/html"}
        (
            root,
            css,
            config,
            settings_api,
            assets_api,
            page,
            unknown,
            posted,
            health,
        ) = await _requests(
            running.asgi_app,
            ("GET", "/", {}),
            ("GET", "/assets/app.css", {}),
            ("GET", "/config.js", {}),
            ("GET", "/settings?page=settings", {}),
            ("GET", "/assets?page=assets", {}),
            ("GET", "/screening/42", html),
            ("GET", "/api/unknown", html),
            ("POST", "/", {}),
            ("GET", "/health", {}),
        )
    finally:
        await running.close()
    assert root.status_code == 200 and root.content == APP_UI["index.html"]
    assert root.headers["content-type"].startswith("text/html")
    assert root.headers["cache-control"] == "no-cache"
    assert css.content == APP_UI["assets/app.css"] and config.content == APP_UI["config.js"]
    assert settings_api.status_code == 200 and settings_api.json() == {"page": "settings"}
    assert assets_api.status_code == 200 and assets_api.json() == {"page": "assets"}
    assert page.content == APP_UI["index.html"]
    assert unknown.status_code == 404 and unknown.json() == {"detail": "Not Found"}
    assert posted.status_code == 405
    assert health.json()["status"] == "healthy"


async def test_with_serve_ui_off_the_bundle_app_serves_no_files(
    ui_prepared: Any,
    own_database: str,  # noqa: F811
) -> None:
    running = ui_prepared.start(env=runtime_env(own_database, TUVL_SERVE_UI="false"))
    try:
        root, index = await _requests(
            running.asgi_app, ("GET", "/", {}), ("GET", "/index.html", {"accept": "text/html"})
        )
    finally:
        await running.close()
    assert root.json()["status"] == "ok"
    assert index.status_code == 404
