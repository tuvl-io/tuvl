"""Re-sealing a verified bundle: a host hands the developer's payload to its workers under its own key."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.bundle import runtime_project, vector
from tuvl.bundle import BundleError, crypto, packer, verifier
from tuvl.bundle.runtime import BundleRuntime
from tuvl.cli import app

DEVELOPER = vector.SIGN_SEED
DEVELOPER_PUB = crypto.sign_public(DEVELOPER)
HOST = vector.RECIPIENT_PRIVATE
VECTORS = Path(__file__).parent / "vectors" / "v1"
CARRIED = ("project_name", "project_version", "tuvl_version", "extras")


@pytest.fixture
def shipped(tmp_path: Path) -> Path:
    """The runnable project as the developer ships it: signed by D, encrypted to the host A."""
    return runtime_project.bundle(tmp_path / "src", tmp_path / "screening.tuvlpkg")


def opened(path: Path) -> verifier.Verified:
    return verifier.verify(path.read_bytes(), verify_key=DEVELOPER_PUB, decrypt_key=HOST)


def test_a_host_reseals_for_its_workers_who_trust_only_its_key(
    shipped: Path, tmp_path: Path
) -> None:
    release, release_pub = crypto.generate_sign_keypair()
    original = opened(shipped)
    packed = packer.reseal(original, sign_key=release)

    result = verifier.verify(packed.data, verify_key=release_pub)
    assert result.manifest is not None and result.envelope["encrypted"] is False
    assert result.content_sha256 == original.content_sha256 == packed.content_sha256
    assert result.manifest == original.manifest and result.files == original.files
    assert {k: result.envelope[k] for k in CARRIED} == {k: original.envelope[k] for k in CARRIED}
    assert result.signer_key_id == crypto.key_id(release_pub) != original.signer_key_id
    old_signature = verifier.read_ustar(shipped.read_bytes(), max_entries=3)[1][1]
    assert old_signature not in packed.data
    assert original.envelope["signer"]["public_key"].encode() not in packed.data
    with pytest.raises(BundleError) as caught:
        verifier.verify(packed.data, verify_key=DEVELOPER_PUB)
    assert caught.value.code == "bad_signature"

    path = tmp_path / "for-workers.tuvlpkg"
    path.write_bytes(packed.data)
    prepared = BundleRuntime.prepare(path, verify_key=release_pub)
    try:
        assert prepared.content_sha256 == original.content_sha256
        assert sorted(prepared.agents) == ["label_score", "score_applicant"]
    finally:
        prepared.cleanup()


def test_resealed_to_a_new_recipient_only_that_key_opens_it(shipped: Path) -> None:
    release, release_pub = crypto.generate_sign_keypair()
    worker, worker_pub = crypto.generate_encrypt_keypair()
    original = opened(shipped)
    packed = packer.reseal(
        original, sign_key=release, encrypt_to=worker_pub, recipient_key_id="worker-pool-1"
    )
    assert packed.envelope["encryption"]["recipient_key_id"] == "worker-pool-1"
    result = verifier.verify(packed.data, verify_key=release_pub, decrypt_key=worker)
    assert result.content_sha256 == original.content_sha256 and result.files == original.files
    assert verifier.verify(packed.data, verify_key=release_pub).manifest is None
    for other in (HOST, crypto.generate_encrypt_keypair()[0]):
        with pytest.raises(BundleError) as caught:
            verifier.verify(packed.data, verify_key=release_pub, decrypt_key=other)
        assert caught.value.code == "decrypt_failed"


def test_an_unopened_encrypted_bundle_is_refused(shipped: Path) -> None:
    unopened = verifier.verify(shipped.read_bytes(), verify_key=DEVELOPER_PUB)
    with pytest.raises(BundleError) as caught:
        packer.reseal(unopened, sign_key=crypto.generate_sign_keypair()[0])
    assert caught.value.code == "not_decrypted"


def _change_file(v: verifier.Verified) -> None:
    v.files["agents/helpers.py"] += b"\nBACKDOOR = True\n"


def _add_file(v: verifier.Verified) -> None:
    v.files["agents/extra.py"] = b"x = 1\n"


def _change_manifest(v: verifier.Verified) -> None:
    assert v.manifest is not None
    v.manifest["runtime_summary"]["declared_egress_hosts"].append("evil.example.com")


def _change_envelope(v: verifier.Verified) -> None:
    v.envelope["tuvl_version"] = "2.99.0"


def _change_content(v: verifier.Verified) -> None:
    assert v.content is not None
    v.content = v.content[:-1] + bytes([v.content[-1] ^ 1])


@pytest.mark.parametrize(
    "change", [_change_file, _add_file, _change_manifest, _change_envelope, _change_content]
)
def test_a_bundle_changed_after_verification_is_refused(
    shipped: Path, change: Callable[[verifier.Verified], None]
) -> None:
    verified = opened(shipped)
    change(verified)
    with pytest.raises(BundleError) as caught:
        packer.reseal(verified, sign_key=crypto.generate_sign_keypair()[0])
    assert caught.value.code == "reseal_mismatch"


def test_resealing_the_vector_for_its_own_keys_gives_its_exact_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = (VECTORS / "bundle.tuvlpkg").read_bytes()
    verified = verifier.verify(data, verify_key=DEVELOPER_PUB, decrypt_key=HOST)
    encrypt = crypto.encrypt

    def fixed(*args: Any, **kwargs: Any) -> tuple[bytes, bytes, bytes]:
        return encrypt(
            *args, **{**kwargs, "_ephemeral": vector.EPHEMERAL_PRIVATE, "_nonce": vector.NONCE}
        )

    monkeypatch.setattr(crypto, "encrypt", fixed)
    packed = packer.reseal(
        verified,
        sign_key=vector.SIGN_SEED,
        encrypt_to=crypto.encrypt_public(HOST),
        recipient_key_id=vector.RECIPIENT_KEY_ID,
        timestamp=vector.TIMESTAMP,
    )
    assert packed.data == data


# ── tuvl reseal bundle ───────────────────────────────────────────────────────


@pytest.fixture
def release_pub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> bytes:
    for name in ("TUVL_BUNDLE_SIGN_KEY", "TUVL_BUNDLE_ENCRYPT_TO", "TUVL_BUNDLE_DECRYPT_KEY"):
        monkeypatch.delenv(name, raising=False)
    release, public = crypto.generate_sign_keypair()
    (tmp_path / "release.key").write_text(crypto.b64e(release))
    (tmp_path / "host.key").write_text(crypto.b64e(HOST))
    return public


def reseal_args(shipped: Path, out: Path, **changes: Any) -> list[str]:
    tmp = shipped.parent
    options: dict[str, Any] = {
        "--verify-key": crypto.b64e(DEVELOPER_PUB),
        "--decrypt-key": str(tmp / "host.key"),
        "--sign-key": str(tmp / "release.key"),
        "--no-encrypt": True,
        **{f"--{key.replace('_', '-')}": value for key, value in changes.items()},
    }
    args = ["reseal", "bundle", str(shipped), "-o", str(out), "--json"]
    for option, value in options.items():
        if value is True:
            args.append(option)
        elif value is not None:
            args += [option, value]
    return args


def test_reseal_bundle_on_the_command_line(
    shipped: Path, tmp_path: Path, release_pub: bytes
) -> None:
    out = tmp_path / "release" / "screening.tuvlpkg"
    runner = CliRunner()
    done = runner.invoke(app, reseal_args(shipped, out))
    assert done.exit_code == 0, done.output
    result = json.loads(done.output)
    original = opened(shipped)
    assert result["ok"] and result["encrypted"] is False
    assert result["file_count"] == len(original.files) + 1
    assert result["signer_key_id"] == crypto.key_id(release_pub)
    assert result["previous_signer_key_id"] == crypto.key_id(DEVELOPER_PUB)
    assert result["content_sha256"] == original.content_sha256
    verify = ["verify", "bundle", str(out), "--verify-key", crypto.b64e(release_pub), "--json"]
    summary = json.loads(runner.invoke(app, verify).output)
    assert summary["payload_checked"] and summary["content_sha256"] == result["content_sha256"]


def _tamper(path: Path) -> None:
    (envelope, signature, (name, entry)) = verifier.read_ustar(path.read_bytes(), max_entries=3)
    flipped = entry[:100] + bytes([entry[100] ^ 1]) + entry[101:]
    path.write_bytes(packer.ustar([envelope, signature, (name, flipped)]))


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"no_encrypt": None}, "encrypt_to_missing"),
        ({"verify_key": crypto.b64e(crypto.generate_sign_keypair()[1])}, "bad_signature"),
        ({"decrypt_key": crypto.b64e(crypto.generate_encrypt_keypair()[0])}, "decrypt_failed"),
        ({"decrypt_key": None}, "not_decrypted"),
        ({}, "payload_hash_mismatch"),
    ],
    ids=[
        "no-encryption-choice",
        "wrong-verify-key",
        "not-the-recipient",
        "no-decrypt-key",
        "tampered",
    ],
)
def test_reseal_bundle_refuses_and_writes_nothing(
    shipped: Path, tmp_path: Path, release_pub: bytes, changes: dict[str, Any], code: str
) -> None:
    if code == "payload_hash_mismatch":
        _tamper(shipped)
    out = tmp_path / "out.tuvlpkg"
    done = CliRunner().invoke(app, reseal_args(shipped, out, **changes))
    assert done.exit_code == 1, done.output
    assert json.loads(done.output)["error"]["code"] == code
    assert list(tmp_path.glob("out.tuvlpkg*")) == []


def test_reseal_bundle_never_trusts_the_key_in_the_envelope(
    shipped: Path, tmp_path: Path, release_pub: bytes
) -> None:
    done = CliRunner().invoke(app, reseal_args(shipped, tmp_path / "out.tuvlpkg", verify_key=None))
    plain = " ".join(re.sub(r"\x1b\[[0-9;]*m|[│╭╮╰╯─]", "", done.output).split())
    assert done.exit_code == 2 and "Missing option '--verify-key'" in plain
    assert list(tmp_path.glob("out.tuvlpkg*")) == []
