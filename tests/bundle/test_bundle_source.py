"""``source`` in the manifest: where a bundle was built from, only when there is something to record."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.bundle import vector
from tuvl.bundle import BundleError, crypto, packer, verifier
from tuvl.cli import app

runner = CliRunner()
VERIFY = crypto.sign_public(vector.SIGN_SEED)
COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return vector.write_project(tmp_path / "refund_flow")


def _read(packed: packer.Packed) -> verifier.Verified:
    return verifier.verify(packed.data, verify_key=VERIFY, decrypt_key=vector.RECIPIENT_PRIVATE)


def test_a_bundle_without_a_source_is_what_the_engine_wrote_before(project: Path) -> None:
    plain = vector.build(project)
    assert "source" not in plain.manifest
    for nothing in (None, {}, {"commit": "", "tag": ""}):
        again = vector.build(project, source=nothing)
        assert again.data == plain.data
        assert again.content_sha256 == plain.content_sha256
    assert "source" not in _read(plain).summary()


def test_the_source_is_recorded_in_the_manifest_with_only_the_keys_that_have_a_value(
    project: Path,
) -> None:
    both = vector.build(project, source={"commit": COMMIT, "tag": "v1.5.0"})
    assert both.manifest["source"] == {"commit": COMMIT, "tag": "v1.5.0"}
    only_tag = vector.build(project, source={"commit": "", "tag": "v1.5.0"})
    assert only_tag.manifest["source"] == {"tag": "v1.5.0"}
    only_commit = vector.build(project, source={"commit": COMMIT, "tag": ""})
    assert only_commit.manifest["source"] == {"commit": COMMIT}
    assert both.content_sha256 != vector.build(project).content_sha256

    opened = _read(both)
    assert opened.manifest is not None and opened.manifest["source"] == both.manifest["source"]
    assert opened.summary()["source"] == {"commit": COMMIT, "tag": "v1.5.0"}


def test_the_writer_refuses_a_source_a_reader_would_refuse(project: Path) -> None:
    with pytest.raises(BundleError) as refused:
        vector.build(project, source={"commit": "abc123"})
    assert refused.value.code == "bad_manifest"
    with pytest.raises(BundleError):
        vector.build(project, source={"tag": "v" * 101})


def _with_source(packed: packer.Packed, source: Any) -> tuple[bytes, dict[str, Any]]:
    opened = _read(packed)
    assert opened.manifest is not None
    manifest = {**opened.manifest, "source": source}
    files = {**opened.files, "bundle-manifest.json": packer.canonical_json(manifest)}
    return packer.payload(files), manifest


@pytest.mark.parametrize(
    "source",
    [
        {"commit": COMMIT, "tag": "v1.0.0"},
        {"commit": "a" * 64},
        {"commit": COMMIT.upper()},
        {"tag": "v" * 100},
        {"tag": ""},
        {},
        {"commit": COMMIT, "repository": "anything", "nested": {"a": 1}},
    ],
)
def test_a_reader_takes_a_source_of_the_right_shape(project: Path, source: dict[str, Any]) -> None:
    payload, manifest = _with_source(vector.build(project), source)
    assert verifier.read_payload(payload)[0]["source"] == source
    verifier.check_source(manifest)


@pytest.mark.parametrize(
    "source",
    [
        "abc",
        ["commit"],
        None,
        {"commit": COMMIT[:39]},
        {"commit": COMMIT + "0"},
        {"commit": "g" * 40},
        {"commit": 12},
        {"commit": None},
        {"commit": ""},
        {"tag": "v" * 101},
        {"tag": 1},
        {"tag": None},
    ],
)
def test_a_reader_refuses_a_source_of_the_wrong_shape(project: Path, source: Any) -> None:
    payload, _ = _with_source(vector.build(project), source)
    with pytest.raises(BundleError) as refused:
        verifier.read_payload(payload)
    assert refused.value.code == "bad_manifest"


def test_verify_bundle_shows_the_source(project: Path, tmp_path: Path) -> None:
    packed = vector.build(project, source={"commit": COMMIT, "tag": "v1.5.0"})
    path = tmp_path / "b.tuvlpkg"
    path.write_bytes(packed.data)
    args = ["verify", "bundle", str(path), "--verify-key", crypto.b64e(VERIFY)]
    args += ["--decrypt-key", crypto.b64e(vector.RECIPIENT_PRIVATE)]
    shown = runner.invoke(app, args)
    assert shown.exit_code == 0, shown.output
    assert f"source: commit {COMMIT} · tag v1.5.0" in shown.output
    as_json = json.loads(runner.invoke(app, [*args, "--json"]).stdout)
    assert as_json["source"] == {"commit": COMMIT, "tag": "v1.5.0"}

    path.write_bytes(vector.build(project).data)
    assert "source" not in runner.invoke(app, args).output
    assert "source" not in json.loads(runner.invoke(app, [*args, "--json"]).stdout)


def test_the_file_hashes_do_not_depend_on_the_source(project: Path) -> None:
    plain, tagged = vector.build(project), vector.build(project, source={"tag": "v1"})
    assert plain.manifest["file_hashes"] == tagged.manifest["file_hashes"]
