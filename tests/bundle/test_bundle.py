"""``.tuvlpkg`` bundles: wire format, determinism, tamper rejection, the allowlist and tar safety."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.bundle import vector
from tuvl.bundle import BundleError, collector, crypto, packer, verifier
from tuvl.cli import app

VERIFY_KEY = crypto.sign_public(vector.SIGN_SEED)
VECTORS = Path(__file__).parent / "vectors" / "v1"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return vector.write_project(tmp_path / "refund_flow")


def entries(data: bytes) -> list[tuple[str, bytes]]:
    return verifier.read_ustar(data, max_entries=10)


def signed(
    inner: bytes, *, sign_key: bytes = vector.SIGN_SEED, raw_tar: bytes | None = None
) -> bytes:
    """An unencrypted bundle around *inner* (already gzip'd), correctly signed."""
    public = crypto.sign_public(sign_key)
    envelope = {
        "created_at": vector.TIMESTAMP,
        "encrypted": False,
        "encryption": None,
        "extras": [],
        "format": "tuvl.bundle/v1",
        "payload_name": "payload.tar.gz",
        "payload_sha256": hashlib.sha256(inner).hexdigest(),
        "payload_size_bytes": len(inner),
        "project_name": "x",
        "project_version": "0",
        "signer": {
            "alg": "Ed25519",
            "key_id": crypto.key_id(public),
            "public_key": crypto.b64e(public),
        },
        "tuvl_version": "2.1.1",
    }
    raw = packer.canonical_json(envelope)
    return packer.ustar(
        [
            ("envelope.json", raw),
            ("envelope.sig", crypto.sign(sign_key, raw)),
            ("payload.tar.gz", inner),
        ]
    )


def gz(raw: bytes) -> bytes:
    return gzip.compress(raw, mtime=0)


# ── round trip ───────────────────────────────────────────────────────────────


def test_a_signed_encrypted_bundle_round_trips(project: Path) -> None:
    packed = vector.build(project)
    assert [n for n, _ in entries(packed.data)] == [
        "envelope.json",
        "envelope.sig",
        "payload.tar.gz.enc",
    ]
    result = verifier.verify(
        packed.data, verify_key=VERIFY_KEY, decrypt_key=vector.RECIPIENT_PRIVATE
    )
    assert result.decrypted and result.content_sha256 == packed.content_sha256
    collected = collector.collect(project).files
    assert sorted(result.files) == collected
    for rel, content in result.files.items():
        assert content == (project / rel).read_bytes()
        assert result.manifest is not None
        assert result.manifest["file_hashes"][rel] == hashlib.sha256(content).hexdigest()
    summary = result.manifest["runtime_summary"]
    assert summary["workflows"] == ["refund_flow"] and summary["models"] == ["Order", "Refund"]
    assert {"name": "OPENAI_API_KEY", "secret": True, "required": True} in summary[
        "declared_env_vars"
    ]
    assert {"api.stripe.com", "mcp.internal.example.com"} <= set(summary["declared_egress_hosts"])
    assert summary["code_agents"][0] == {
        "agent_id": "score_ticket",
        "module": "agents.score_ticket",
        "function": "score_ticket",
        "file": "agents/score_ticket.py",
        "is_async": True,
        "imports": ["decimal", "httpx", "tuvl"],
    }


def test_the_envelope_is_canonical_and_reveals_no_file_names(project: Path) -> None:
    packed = vector.build(project)
    raw = entries(packed.data)[0][1]
    assert raw == json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")).encode()
    assert b"workflows/" not in raw and b"score_ticket" not in raw
    env = json.loads(raw)
    assert env["encryption"]["recipient_key_id"] == vector.RECIPIENT_KEY_ID
    assert env["signer"]["key_id"] == hashlib.sha256(VERIFY_KEY).hexdigest()[:16]


def test_verify_bundle_on_the_command_line(project: Path, tmp_path: Path) -> None:
    path = tmp_path / "b.tuvlpkg"
    path.write_bytes(vector.build(project).data)
    (tmp_path / "enc.key").write_text(crypto.b64e(vector.RECIPIENT_PRIVATE))
    runner = CliRunner()
    args = ["verify", "bundle", str(path), "--verify-key", crypto.b64e(VERIFY_KEY), "--json"]
    done = runner.invoke(app, [*args, "--decrypt-key", str(tmp_path / "enc.key")])
    assert done.exit_code == 0, done.output
    out = json.loads(done.output)
    assert out["ok"] and out["payload_checked"] and out["file_count"] == 14
    outer_only = json.loads(runner.invoke(app, args).output)
    assert outer_only["ok"] and not outer_only["payload_checked"]
    wrong = runner.invoke(
        app, [*args[:4], crypto.b64e(crypto.generate_sign_keypair()[1]), "--json"]
    )
    assert wrong.exit_code == 1 and json.loads(wrong.output)["error"]["code"] == "bad_signature"


def test_extract_writes_only_after_verification(project: Path, tmp_path: Path) -> None:
    result = verifier.verify(
        vector.build(project).data, verify_key=VERIFY_KEY, decrypt_key=vector.RECIPIENT_PRIVATE
    )
    dest = tmp_path / "out"
    written = verifier.extract(result, dest)
    assert sorted(written) == sorted(result.files)
    assert (dest / "agents" / "score_ticket.py").read_bytes() == result.files[
        "agents/score_ticket.py"
    ]
    with pytest.raises(BundleError, match="not empty"):
        verifier.extract(result, dest)


def test_extract_works_without_o_nofollow(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = verifier.verify(
        vector.build(project).data, verify_key=VERIFY_KEY, decrypt_key=vector.RECIPIENT_PRIVATE
    )
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    dest = tmp_path / "out"
    assert sorted(verifier.extract(result, dest)) == sorted(result.files)
    assert (dest / "agents" / "score_ticket.py").read_bytes() == result.files[
        "agents/score_ticket.py"
    ]


# ── determinism ──────────────────────────────────────────────────────────────


def test_packing_twice_gives_the_same_payload(project: Path) -> None:
    first = vector.build(project, encrypt=False, timestamp=None)
    second = vector.build(project, encrypt=False, timestamp=None)
    assert first.content_sha256 == second.content_sha256
    assert entries(first.data)[2] == entries(second.data)[2]
    with tarfile.open(fileobj=io.BytesIO(entries(first.data)[2][1])) as tar:
        members = tar.getmembers()
    assert [m.name for m in members] == sorted(m.name for m in members)
    assert {(m.uid, m.gid, m.uname, m.gname, m.mtime, m.mode) for m in members} == {
        (0, 0, "", "", 0, 0o644)
    }


# ── tampering ────────────────────────────────────────────────────────────────


def _flip(data: bytes, index: int) -> bytes:
    return data[:index] + bytes([data[index] ^ 0x01]) + data[index + 1 :]


def _rewrite(data: bytes, name: str, content: bytes) -> bytes:
    return packer.ustar([(n, content if n == name else c) for n, c in entries(data)])


def test_a_changed_envelope_fails_the_signature(project: Path) -> None:
    data = vector.build(project).data
    envelope = entries(data)[0][1]
    tampered = _rewrite(data, "envelope.json", _flip(envelope, envelope.index(b"0.1.0")))
    with pytest.raises(BundleError) as caught:
        verifier.verify(tampered, verify_key=VERIFY_KEY, decrypt_key=vector.RECIPIENT_PRIVATE)
    assert caught.value.code == "bad_signature"


def test_a_changed_ciphertext_fails_the_payload_hash(project: Path) -> None:
    data = vector.build(project).data
    payload = entries(data)[2][1]
    tampered = _rewrite(data, "payload.tar.gz.enc", _flip(payload, 100))
    with pytest.raises(BundleError) as caught:
        verifier.verify(tampered, verify_key=VERIFY_KEY, decrypt_key=vector.RECIPIENT_PRIVATE)
    assert caught.value.code == "payload_hash_mismatch"


def test_resigning_someone_elses_ciphertext_fails_decryption(project: Path) -> None:
    data = vector.build(project).data
    envelope = json.loads(entries(data)[0][1])
    attacker, attacker_pub = crypto.generate_sign_keypair()
    envelope["signer"] = {
        "alg": "Ed25519",
        "key_id": crypto.key_id(attacker_pub),
        "public_key": crypto.b64e(attacker_pub),
    }
    raw = packer.canonical_json(envelope)
    forged = packer.ustar(
        [("envelope.json", raw), ("envelope.sig", crypto.sign(attacker, raw)), entries(data)[2]]
    )
    with pytest.raises(BundleError) as caught:
        verifier.verify(forged, verify_key=attacker_pub, decrypt_key=vector.RECIPIENT_PRIVATE)
    assert caught.value.code == "decrypt_failed"
    assert isinstance(caught.value.__cause__, crypto.InvalidTag)


def test_the_wrong_decryption_key_fails_cleanly(project: Path) -> None:
    data = vector.build(project).data
    with pytest.raises(BundleError) as caught:
        verifier.verify(
            data, verify_key=VERIFY_KEY, decrypt_key=crypto.generate_encrypt_keypair()[0]
        )
    assert caught.value.code == "decrypt_failed"


def test_an_envelope_signed_by_another_key_is_refused(project: Path) -> None:
    data = vector.build(project).data
    with pytest.raises(BundleError) as caught:
        verifier.verify(data, verify_key=crypto.generate_sign_keypair()[1])
    assert caught.value.code == "bad_signature"


# ── allowlist, denylist and the secret gate ──────────────────────────────────


def test_development_files_and_secrets_never_enter_a_bundle(project: Path) -> None:
    files = collector.collect(project).files
    for rel in vector.DEV_FILES:
        assert rel not in files
    assert not [
        f
        for f in files
        if f.startswith(("specs/", "tests/", ".agents/", "deploy/", ".claude/"))
        or "__pycache__" in f
        or f.endswith((".pem", ".pyc"))
        or f.startswith(".env")
    ]


@pytest.mark.parametrize(
    "field",
    ["access_key", "secret_key", "session_token", "account_key", "sas_token", "credentials"],
)
def test_a_literal_storage_secret_fails_the_build(project: Path, field: str) -> None:
    store = project / "storage" / "blobs.yaml"
    store.parent.mkdir(exist_ok=True)
    spec = f"kind: Storage\nmetadata: {{ name: blobs }}\nspec:\n  provider: s3\n  bucket: b\n  {field}: "
    store.write_text(spec + "written-out-value\n")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "secret_found"
    assert "storage/blobs.yaml" in caught.value.message and f"spec.{field}" in caught.value.message
    assert "written-out-value" not in caught.value.message
    store.write_text(spec + '"${BLOB_SECRET}"\n')
    collector.collect(project)


def test_a_hardcoded_key_in_yaml_fails_the_build(project: Path) -> None:
    (project / "llms" / "leaky.yaml").write_text(
        "kind: AgentModel\nmetadata: { name: leaky }\nspec:\n  model: openai/gpt-4o\n"
        "  api_key: sk-proj-abcdefghijklmnopqrstuvwx123456\n"
    )
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "secret_found"
    assert "llms/leaky.yaml:5" in caught.value.message
    assert "abcdefghij" not in caught.value.message


def _write_resources(project: Path) -> None:
    (project / "agents" / "_fonts").mkdir()
    (project / "agents" / "_fonts" / "a.ttf").write_bytes(b"\x00\x01\x00\x00\xff\xfe font")
    (project / "agents" / "_templates").mkdir()
    (project / "agents" / "_templates" / "t.json").write_text('{"title": "PO"}\n')
    (project / "agents" / "notes.txt").write_text("plain notes\n")


def test_files_next_to_agent_code_are_bundled_and_hashed(project: Path) -> None:
    _write_resources(project)
    collection = collector.collect(project)
    wanted = {"agents/_fonts/a.ttf", "agents/_templates/t.json", "agents/notes.txt"}
    assert wanted <= set(collection.files)
    packed = packer.pack(
        collection,
        project=collector.project_info(project),
        tuvl_version="2.1.1",
        extras=[],
        sign_key=vector.SIGN_SEED,
        encrypt_to=None,
    )
    verified = verifier.verify(packed.data, verify_key=VERIFY_KEY)
    manifest = verified.manifest
    assert wanted <= set(manifest["file_hashes"])
    assert (
        manifest["file_hashes"]["agents/_fonts/a.ttf"]
        == hashlib.sha256((project / "agents" / "_fonts" / "a.ttf").read_bytes()).hexdigest()
    )


def test_development_files_hidden_files_and_caches_under_agents_stay_out(project: Path) -> None:
    (project / "agents" / ".hidden").write_text("x")
    (project / "agents" / "README.md").write_text("# notes\n")
    (project / "agents" / "__pycache__").mkdir(exist_ok=True)
    (project / "agents" / "__pycache__" / "x.pyc").write_bytes(b"\x00pyc")
    found = collector.collect(project)
    assert not [
        f for f in found.files if f.startswith("agents/") and f.endswith((".hidden", ".md", ".pyc"))
    ]
    assert "agents/README.md" in found.skipped


def test_a_secret_named_resource_fails(project: Path) -> None:
    (project / "agents" / "key.pem").write_text("x")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "denied_file"


def test_a_credential_in_a_text_resource_fails_but_not_in_a_binary_one(project: Path) -> None:
    key = b"AKIAABCDEFGHIJKLMNOP"
    (project / "agents" / "blob.bin").write_bytes(b"\x00\x01" + key)
    (project / "agents" / "latin.dat").write_bytes(b"\xff\xfe" + key)
    assert {"agents/blob.bin", "agents/latin.dat"} <= set(collector.collect(project).files)
    (project / "agents" / "notes.txt").write_bytes(b"token " + key + b"\n")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "secret_found"
    assert "agents/notes.txt:1" in caught.value.message
    assert "agents/blob.bin" not in caught.value.message


def test_a_resource_over_the_file_limit_fails_with_its_name(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collector, "MAX_RESOURCE_BYTES", 100)
    (project / "agents" / "dataset.csv").write_bytes(b"x" * 101)
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "resource_too_large"
    assert "agents/dataset.csv" in caught.value.message


@pytest.mark.parametrize("rel", ["agents/signing_key.py", "agents/id_ed25519_helper.py"])
def test_secret_named_files_among_collected_ones_fail(project: Path, rel: str) -> None:
    (project / rel).write_text("X = 1\n")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "denied_file"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlink_is_refused(project: Path) -> None:
    (project / "workflows" / "linked.yaml").symlink_to(project / "workflows" / "refund_flow.yaml")
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "symlink"


def test_missing_locks_fail_closed(project: Path) -> None:
    (project / "uv.lock").unlink()
    with pytest.raises(BundleError, match="uv.lock"):
        collector.collect(project)
    assert "uv.lock" not in collector.collect(project, require_uv_lock=False).files
    (project / "tuvl.lock").unlink()
    with pytest.raises(BundleError, match="tuvl.lock"):
        collector.collect(project, require_uv_lock=False)


def test_local_helper_modules_imported_by_agents_are_included(project: Path) -> None:
    (project / "pricing").mkdir()
    (project / "pricing" / "__init__.py").write_text("from pricing.rates import RATE\n")
    (project / "pricing" / "rates.py").write_text("RATE = 1\n")
    (project / "agents" / "price.py").write_text("from pricing import RATE\n")
    files = collector.collect(project).files
    assert {"pricing/__init__.py", "pricing/rates.py"} <= set(files)


def test_an_imported_idea_never_enters_a_bundle(project: Path) -> None:
    source = project / "idea" / "IDEA-PX-0001" / "source"
    source.mkdir(parents=True)
    brief = (project / "workflows" / "refund_flow.yaml").read_text()
    (source / "sample-config.yaml").write_text(brief.replace("refund_flow", "partner_export"))
    (source / "roles.yaml").write_text(
        "kind: RoleSeed\nspec:\n  roles:\n    - name: partner\n      scopes: [iam:admin]\n"
    )
    (source / "manifest.yaml").write_text("kind: Workflow\n---\n: : not yaml\n")
    found = collector.collect(project)
    assert not [f for f in found.files if f.startswith("idea/")]
    assert "partner_export" not in found.workflows and found.skipped == []


def test_a_nested_development_directory_with_runtime_files_is_reported(project: Path) -> None:
    layout = {
        "workflows/build/nightly.yaml": "kind: Workflow\n",
        "agents/tests/test_score.py": "X = 1\n",
        "pricing/env/rates.py": "RATE = 1\n",
        "pricing/__init__.py": "",
        "models/env/notes.txt": "nothing the walk collects\n",
        "agents/node_modules/pkg/index.py": "X = 1\n",
        "agents/.cache/x.py": "X = 1\n",
        "dist/old.yaml": "kind: Workflow\n",
    }
    for rel, text in layout.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text)
    (project / "agents" / "price.py").write_text("import pricing\n")
    found = collector.collect(project)
    assert found.skipped == ["workflows/build/", "agents/tests/", "pricing/env/"]
    assert not [f for f in found.files if "/build/" in f or "/tests/" in f or "/env/" in f]


# ── AST only: agent code is never executed ───────────────────────────────────


def test_agent_modules_are_parsed_not_imported(project: Path) -> None:
    (project / "agents" / "bad.py").write_text(
        'raise RuntimeError("executed!")\n\n'
        "from tuvl.runtime.code import agent\n\n\n"
        '@agent("bad")\ndef bad(data, ctx):\n    return data\n'
    )
    packed = vector.build(project)
    agents = packed.manifest["runtime_summary"]["code_agents"]
    assert {k: v for k, v in agents[0].items() if k in ("agent_id", "is_async")} == {
        "agent_id": "bad",
        "is_async": False,
    }


def test_an_agent_name_that_is_not_a_literal_fails(project: Path) -> None:
    (project / "agents" / "dyn.py").write_text(
        "from tuvl.runtime.code import agent\nNAME = 'x'\n\n@agent(NAME)\nasync def f(d, c):\n    pass\n"
    )
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "agent_name_not_literal"


# ── tar safety ───────────────────────────────────────────────────────────────


def _tar(*members: tarfile.TarInfo, data: bytes = b"x") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for info in members:
            if info.isreg():
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                tar.addfile(info)
    return buf.getvalue()


def _member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    return info


@pytest.mark.parametrize(
    ("inner", "code"),
    [
        (_tar(_member("../escape.py")), "unsafe_path"),
        (_tar(_member("/etc/evil.py")), "unsafe_path"),
        (_tar(_member("agents/./x.py")), "unsafe_path"),
        (_tar(_member("link.py", tarfile.SYMTYPE, "/etc/passwd")), "unsafe_entry"),
        (_tar(_member("hard.py", tarfile.LNKTYPE, "x")), "unsafe_entry"),
        (_tar(_member("fifo", tarfile.FIFOTYPE)), "unsafe_entry"),
        (_tar(_member("dev", tarfile.CHRTYPE)), "unsafe_entry"),
        (_tar(_member("a.py"), _member("A.py")), "duplicate_entry"),
        (_tar(_member("agents"), _member("agents/x.py")), "path_conflict"),
        (_tar(_member("Agents/x.py"), _member("agents")), "path_conflict"),
    ],
    # named: the default id is the payload's bytes, longer than Windows allows in PYTEST_CURRENT_TEST
    ids=[
        "parent-path",
        "absolute-path",
        "dot-segment",
        "symlink",
        "hard-link",
        "fifo",
        "device",
        "same-name-other-case",
        "file-then-directory",
        "directory-then-file",
    ],
)
def test_malicious_payloads_are_refused_before_anything_is_written(
    inner: bytes, code: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(BundleError) as caught:
        verifier.verify(signed(gz(inner)), verify_key=VERIFY_KEY)
    assert caught.value.code == code
    assert list(tmp_path.iterdir()) == []


def test_a_gzip_bomb_is_refused() -> None:
    bomb = gz(b"\0" * (verifier.MAX_UNCOMPRESSED_BYTES + 1024))
    with pytest.raises(BundleError) as caught:
        verifier.verify(signed(bomb), verify_key=VERIFY_KEY)
    assert caught.value.code == "payload_too_large"


def test_too_many_files_are_refused() -> None:
    inner = packer.payload({f"f{i}.py": b"" for i in range(verifier.MAX_FILES + 1)})
    with pytest.raises(BundleError) as caught:
        verifier.verify(signed(inner), verify_key=VERIFY_KEY)
    assert caught.value.code == "too_many_files"


def test_a_payload_without_a_matching_manifest_is_refused() -> None:
    inner = packer.payload(
        {
            "a.py": b"1",
            "bundle-manifest.json": json.dumps(
                {"manifest_version": "1", "file_hashes": {"a.py": "0" * 64}}
            ).encode(),
        }
    )
    with pytest.raises(BundleError) as caught:
        verifier.verify(signed(inner), verify_key=VERIFY_KEY)
    assert caught.value.code == "file_hash_mismatch"


@pytest.mark.parametrize(
    "outer",
    [
        pytest.param(lambda d: gzip.compress(d), id="gzip-wrapped"),
        pytest.param(lambda d: d[:1000], id="truncated"),
        pytest.param(lambda d: packer.ustar(entries(d)[:2]), id="two-entries"),
        pytest.param(lambda d: packer.ustar([*entries(d), ("extra", b"")]), id="four-entries"),
        pytest.param(lambda d: packer.ustar(list(reversed(entries(d)))), id="wrong-order"),
        pytest.param(
            lambda d: _tar(_member("envelope.json", tarfile.SYMTYPE, "/etc/passwd")), id="symlink"
        ),
    ],
)
def test_malformed_outer_archives_are_refused(project: Path, outer) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(BundleError):
        verifier.verify(outer(vector.build(project).data), verify_key=VERIFY_KEY)


# ── keys ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["bundle-sign", "bundle-encrypt"])
def test_generate_bundle_keys_writes_owner_only_private_keys(kind: str, tmp_path: Path) -> None:
    stem = tmp_path / "keys" / kind
    done = CliRunner().invoke(
        app, ["generate", "key", "--type", kind, "--write", "-o", str(stem), "--json"]
    )
    assert done.exit_code == 0, done.output
    out = json.loads(done.output)
    private = crypto.resolve_key(str(stem.with_suffix(".key")), what="key")
    public = crypto.resolve_key(str(stem.with_suffix(".pub")), what="key")
    derive = crypto.sign_public if kind == "bundle-sign" else crypto.encrypt_public
    assert derive(private) == public and out["key_id"] == crypto.key_id(public)
    if os.name != "nt":
        assert stem.with_suffix(".key").stat().st_mode & 0o777 == 0o600


def test_keys_resolve_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_KEY", crypto.b64e(vector.SIGN_SEED))
    assert crypto.resolve_key("env:SOME_KEY", what="k") == vector.SIGN_SEED
    with pytest.raises(BundleError, match="MISSING_KEY"):
        crypto.resolve_key("env:MISSING_KEY", what="k")
    with pytest.raises(BundleError, match="32 bytes"):
        crypto.resolve_key(crypto.b64e(b"short"), what="k")


# ── the interoperability vector ──────────────────────────────────────────────


def test_the_committed_vector_verifies_and_decrypts() -> None:
    expected = json.loads((VECTORS / "expected.json").read_text())
    data = (VECTORS / "bundle.tuvlpkg").read_bytes()
    assert hashlib.sha256(data).hexdigest() == expected["bundle_sha256"]
    result = verifier.verify(
        data,
        verify_key=crypto.resolve_key(str(VECTORS / "verify_key.b64"), what="v"),
        decrypt_key=crypto.resolve_key(str(VECTORS / "decrypt_key.b64"), what="d"),
    )
    assert result.envelope == expected["envelope"]
    assert result.content_sha256 == expected["content_sha256"]
    assert result.manifest == expected["manifest"]


def test_the_vector_matches_what_the_packer_writes_today(tmp_path: Path) -> None:
    expected = json.loads((VECTORS / "expected.json").read_text())
    packed = vector.build(vector.write_project(tmp_path))
    assert packed.manifest == expected["manifest"]
    env = dict(packed.envelope)
    for volatile in ("payload_sha256", "payload_size_bytes"):  # gzip output depends on zlib
        env.pop(volatile)
        expected["envelope"].pop(volatile)
    assert env == expected["envelope"]


def test_a_disabled_document_declares_no_variables_or_hosts(project: Path) -> None:
    (project / "datasources").mkdir()
    (project / "datasources" / "spare.yaml").write_text(
        "kind: DataSource\nenabled: false\nmetadata: { name: spare }\nspec:\n  type: postgresql\n"
        "  connection: { host: '${SPARE_HOST}', url: 'https://spare.example.com' }\n"
    )
    collection = collector.collect(project)
    assert "datasources/spare.yaml" in collection.files
    assert "SPARE_HOST" not in {v["name"] for v in collection.env_vars}
    assert "spare.example.com" not in collection.egress_hosts


def _app_with(tmp_path: Path, workflow_with: str, config: str | None = None) -> Path:
    root = tmp_path / "app"
    (root / "workflows").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "app"\nversion = "1"\n')
    (root / "tuvl.lock").write_text("tuvl: 2.1.1\n")
    (root / "uv.lock").write_text("version = 1\n")
    (root / "workflows" / "w.yaml").write_text(
        "kind: Workflow\nmetadata: { name: w }\nspec:\n  steps:\n    - id: s\n      use: http\n"
        f"      with:\n{workflow_with}"
    )
    if config is not None:
        (root / "config.yaml").write_text(config)
    return root


def test_the_default_of_a_url_variable_is_a_declared_host(tmp_path: Path) -> None:
    root = _app_with(
        tmp_path,
        "        url: ${A_URL:https://a.example/x}\n"
        "        api_base: ${A_BASE:https://b.example}\n"
        "        token_url: ${A_TOKEN_URL:https://c.example/token}\n"
        "        relay_url: ${NO_DEFAULT}\n"
        "        mail_url: ${EMPTY_DEFAULT:}\n"
        "        scope: ${A_SCOPE:https://scope.example/read}\n"
        "        other_url: ${OTHER:ftp://ftp.example}\n"
        "        late_url: https://{{ host }}/x\n",
    )
    collection = collector.collect(root)
    assert collection.egress_hosts == ["a.example", "b.example", "c.example"]
    assert collection.egress_vars == [
        {"var": "A_BASE", "default_host": "b.example"},
        {"var": "A_TOKEN_URL", "default_host": "c.example"},
        {"var": "A_URL", "default_host": "a.example"},
        {"var": "EMPTY_DEFAULT", "default_host": None},
        {"var": "NO_DEFAULT", "default_host": None},
        {"var": "OTHER", "default_host": None},
    ]


def test_the_manifest_lists_the_url_variables(tmp_path: Path) -> None:
    packed = vector.build(_app_with(tmp_path, "        url: ${A_URL:https://a.example}\n"))
    summary = packed.manifest["runtime_summary"]
    assert packed.manifest["manifest_version"] == "1"
    assert summary["egress_vars"] == [{"var": "A_URL", "default_host": "a.example"}]
    assert summary["declared_egress_hosts"] == ["a.example"]


def test_spec_egress_is_merged_into_the_declared_hosts(tmp_path: Path) -> None:
    root = _app_with(
        tmp_path,
        "        url: https://a.example\n",
        "kind: ProjectConfig\nspec:\n  egress: [api.b.example, '*.c.example', a.example]\n",
    )
    assert collector.collect(root).egress_hosts == ["*.c.example", "a.example", "api.b.example"]


@pytest.mark.parametrize(
    "entry", ["https://x.example", "x.example:443", "X.example", "x", "a/b.example", "*.com"]
)
def test_a_bad_spec_egress_entry_is_refused_by_name(tmp_path: Path, entry: str) -> None:
    root = _app_with(
        tmp_path,
        "        url: https://a.example\n",
        f"kind: ProjectConfig\nspec:\n  egress: ['{entry}']\n",
    )
    with pytest.raises(BundleError, match="spec.egress entry") as caught:
        collector.collect(root)
    assert repr(entry) in str(caught.value)


def test_spec_egress_must_be_a_list(tmp_path: Path) -> None:
    root = _app_with(
        tmp_path,
        "        url: https://a.example\n",
        "kind: ProjectConfig\nspec:\n  egress: x.example\n",
    )
    with pytest.raises(BundleError, match="must be a list"):
        collector.collect(root)


def test_key_files_default_outside_the_project_and_replace_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # the home directory on Windows
    monkeypatch.chdir(tmp_path)
    args = ["generate", "key", "--type", "bundle-sign", "--write", "--json"]
    done = CliRunner().invoke(app, args)
    assert done.exit_code == 0, done.output
    keys = tmp_path / "home" / ".tuvl" / "keys"
    assert (keys / "bundle-sign.key").is_file() and not list(tmp_path.glob("bundle-sign.*"))
    assert CliRunner().invoke(app, args).exit_code == 1  # exists: --force needed
    if os.name == "nt":
        return
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep me\n")
    (keys / "bundle-sign.key").unlink()
    (keys / "bundle-sign.key").symlink_to(target)
    assert CliRunner().invoke(app, [*args, "--force"]).exit_code == 0
    assert target.read_text() == "keep me\n" and not (keys / "bundle-sign.key").is_symlink()
    assert (keys / "bundle-sign.key").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "line",
    [
        # built at runtime so secret scanners do not report the fake values
        "# " + "sk_" + "live_0123456789abcdefABCDEF\n",
        "# " + "AI" + "zaSyA0123456789abcdefghijklmnopqrstuv\n",
    ],
)
def test_more_credential_formats_stop_the_bundle(project: Path, line: str) -> None:
    target = next(project.glob("agents/*.py"))
    target.write_text(target.read_text() + line)
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert caught.value.code == "secret_found" and line.strip("# \n") not in caught.value.message


def test_a_password_written_into_configuration_stops_the_bundle(project: Path) -> None:
    (project / "datasources").mkdir(exist_ok=True)
    (project / "datasources" / "extra.yaml").write_text(
        "kind: DataSource\nversion: v1\nmetadata: { name: extra }\n"
        "spec: { type: postgresql, connection: { host: db, password: hunter2-long } }\n"
    )
    with pytest.raises(BundleError) as caught:
        collector.collect(project)
    assert "spec.connection.password" in caught.value.message
    assert "hunter2" not in caught.value.message


def test_typed_names_in_a_workflow_are_not_secrets() -> None:
    doc = {
        "kind": "Workflow",
        "spec": {
            "trigger": {"input": {"token": "str"}},
            "agents": [{"inputs": {"password": "str"}, "code": {"with": {"token": "${T}"}}}],
        },
    }
    assert collector._secret_spots(doc) == []
    doc["spec"]["agents"][0]["code"]["with"]["token"] = "abc123"
    assert collector._secret_spots(doc) == ["spec.agents.0.code.with.token"]
