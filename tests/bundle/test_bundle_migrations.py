"""``migrations/*.sql`` in a bundle: collected like any shipped file, listed with checksums in apply order."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.bundle import runtime_project, vector
from tuvl.bundle import BundleError, collector, crypto, verifier
from tuvl.bundle.collector import sha256_hex
from tuvl.bundle.runtime import BundleRuntime

VERIFY = crypto.sign_public(vector.SIGN_SEED)


def _project(tmp_path: Path, files: dict[str, bytes]) -> Path:
    root = runtime_project.write(tmp_path / "screening")
    (root / "migrations").mkdir()
    for name, data in files.items():
        (root / "migrations" / name).write_bytes(data)
    return root


def test_migrations_ship_checksummed_in_apply_order(tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        {"2026-12-10_b.sql": b"SELECT 2;", "0.5.2_a.sql": b"SELECT 1;", "README.md": b"notes"},
    )
    (root / "migrations" / "old").mkdir()
    (root / "migrations" / "old" / "0000.sql").write_text("SELECT 0;")
    collection = collector.collect(root)
    assert collection.migrations == ["migrations/0.5.2_a.sql", "migrations/2026-12-10_b.sql"]
    assert "migrations/old/" in collection.skipped
    assert "migrations/README.md" not in collection.files

    path = runtime_project.bundle(root, tmp_path / "screening.tuvlpkg")
    result = verifier.verify(
        verifier.read_bundle(path), verify_key=VERIFY, decrypt_key=vector.RECIPIENT_PRIVATE
    )
    assert result.manifest is not None
    listed = [
        {"name": "0.5.2_a.sql", "sha256": sha256_hex(b"SELECT 1;")},
        {"name": "2026-12-10_b.sql", "sha256": sha256_hex(b"SELECT 2;")},
    ]
    assert result.manifest["migrations"] == listed
    assert result.manifest["manifest_version"] == "1"
    assert result.files["migrations/0.5.2_a.sql"] == b"SELECT 1;"

    prepared = BundleRuntime.prepare(
        path, verify_key=VERIFY, decrypt_key=vector.RECIPIENT_PRIVATE, preimport_agents=False
    )
    try:
        assert prepared.migrations == listed
        assert (prepared.extract_dir / "migrations" / "0.5.2_a.sql").read_bytes() == b"SELECT 1;"
    finally:
        prepared.cleanup()


def test_a_bundle_without_migrations_has_no_migrations_key(tmp_path: Path) -> None:
    packed = vector.build(vector.write_project(tmp_path / "refund_flow"))
    assert "migrations" not in packed.manifest


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("0001 add.sql", b"SELECT 1;", "bad_migration_name"),
        ("0001_latin1.sql", "SELECT 'é';".encode("latin-1"), "bad_migration"),
        ("0001_key.sql", b"INSERT INTO k VALUES ('sk-" + b"a" * 24 + b"');", "secret_found"),
    ],
)
def test_a_migration_that_cannot_ship_stops_the_ship(
    tmp_path: Path, name: str, data: bytes, code: str
) -> None:
    root = _project(tmp_path, {name: data})
    with pytest.raises(BundleError) as refused:
        collector.collect(root)
    assert refused.value.code == code


def test_a_symlinked_migration_stops_the_ship(tmp_path: Path) -> None:
    root = _project(tmp_path, {})
    (tmp_path / "elsewhere.sql").write_text("SELECT 1;")
    (root / "migrations" / "0001_link.sql").symlink_to(tmp_path / "elsewhere.sql")
    with pytest.raises(BundleError) as refused:
        collector.collect(root)
    assert refused.value.code == "symlink"
