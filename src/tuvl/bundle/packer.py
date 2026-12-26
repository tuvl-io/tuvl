"""Write ``.tuvlpkg`` bundles: a deterministic payload, then a signed (and optionally encrypted) envelope."""

from __future__ import annotations

import gzip
import io
import json
import os
import tarfile
import time
from dataclasses import dataclass
from typing import Any

from tuvl.bundle import (
    ENC_ALG,
    ENVELOPE_NAME,
    FORMAT,
    MANIFEST_NAME,
    MANIFEST_VERSION,
    MAX_ENVELOPE_BYTES,
    MAX_FILES,
    MAX_UNCOMPRESSED_BYTES,
    PAYLOAD_ENC,
    PAYLOAD_PLAIN,
    SIGN_ALG,
    SIGNATURE_NAME,
    BundleError,
    crypto,
    ui,
)
from tuvl.bundle.collector import Collection, sha256_hex
from tuvl.bundle.verifier import Verified, check_source, read_payload


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _tarinfo(name: str, size: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.size = size
    info.type = tarfile.REGTYPE
    info.mode = 0o644
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = 0
    return info


def ustar(entries: list[tuple[str, bytes]]) -> bytes:
    """An uncompressed USTAR tar of *entries*, in the order given, with normalized headers."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT, encoding="utf-8") as tar:
        for name, data in entries:
            try:
                tar.addfile(_tarinfo(name, len(data)), io.BytesIO(data))
            except ValueError as exc:
                raise BundleError("bad_path", f"{name}: {exc}") from exc
    return buf.getvalue()


def check_limits(files: dict[str, bytes]) -> None:
    """Refuse at ship what a reader refuses: more files, or a larger unpacked payload, than a bundle may hold."""
    if len(files) > MAX_FILES:
        raise BundleError(
            "too_many_files", f"{len(files)} files: a bundle holds at most {MAX_FILES}"
        )
    blocks = sum(1 + -(-len(data) // tarfile.BLOCKSIZE) for data in files.values()) + 2
    size = -(-blocks * tarfile.BLOCKSIZE // tarfile.RECORDSIZE) * tarfile.RECORDSIZE
    if size > MAX_UNCOMPRESSED_BYTES:
        raise BundleError(
            "payload_too_large",
            f"the payload unpacks to {size} bytes: a bundle holds at most {MAX_UNCOMPRESSED_BYTES}",
        )


def payload(files: dict[str, bytes]) -> bytes:
    """The deterministic ``payload.tar.gz``: sorted members, zeroed metadata, gzip mtime 0."""
    raw = ustar(sorted(files.items()))
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0, compresslevel=9) as gz:
        gz.write(raw)
    return buf.getvalue()


def manifest(
    collection: Collection,
    contents: dict[str, bytes],
    *,
    project: dict[str, str],
    tuvl_version: str,
    extras: list[str],
    source: dict[str, str] | None = None,
) -> dict[str, Any]:
    def lock_hash(rel: str) -> str:
        return sha256_hex(contents[rel]) if rel in contents else ""

    migrations = [
        {"name": rel.rsplit("/", 1)[-1], "sha256": sha256_hex(contents[rel])}
        for rel in collection.migrations
    ]
    recorded = {k: v for k, v in (source or {}).items() if v}
    body: dict[str, Any] = {
        "manifest_version": MANIFEST_VERSION,
        "project": {
            "name": project["name"],
            "version": project["version"],
            "python_requires": project.get("python_requires", ""),
            "tuvl_version": tuvl_version,
            "extras": sorted(extras),
        },
        "locks": {
            "tuvl_lock_sha256": lock_hash("tuvl.lock"),
            "uv_lock_sha256": lock_hash("uv.lock"),
            "pyproject_sha256": lock_hash("pyproject.toml"),
        },
        # only when there are some: a bundle without them stays what older engines wrote, byte for byte
        **({"migrations": migrations} if migrations else {}),
        # the same: only the keys that have a value, and no key when there is none
        **({"source": recorded} if recorded else {}),
        "runtime_summary": {
            "has_code_agents": bool(collection.code_agents),
            "code_agents": collection.code_agents,
            "workflows": collection.workflows,
            "schedules": collection.schedules,
            "models": collection.models,
            "declared_env_vars": collection.env_vars,
            "declared_egress_hosts": collection.egress_hosts,
            "data_points": collection.data_points,
            "egress_vars": collection.egress_vars,
        },
        "file_hashes": {rel: sha256_hex(data) for rel, data in sorted(contents.items())},
    }
    if collection.ui is not None:
        body["ui"] = ui.manifest_entry(body["file_hashes"])
    check_source(body)
    return body


@dataclass(frozen=True)
class Packed:
    data: bytes
    envelope: dict[str, Any]
    manifest: dict[str, Any]
    content_sha256: str
    file_count: int

    @property
    def payload_sha256(self) -> str:
        return str(self.envelope["payload_sha256"])


def created_at() -> str:
    """Now in UTC, or ``SOURCE_DATE_EPOCH`` when set (reproducible builds)."""
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    seconds = int(epoch) if epoch.isdigit() else int(time.time())
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def pack(
    collection: Collection,
    *,
    project: dict[str, str],
    tuvl_version: str,
    extras: list[str],
    sign_key: bytes,
    encrypt_to: bytes | None,
    recipient_key_id: str | None = None,
    timestamp: str | None = None,
    source: dict[str, str] | None = None,
    _ephemeral: bytes | None = None,
    _nonce: bytes | None = None,
) -> Packed:
    """Build the bundle bytes. ``encrypt_to`` is the recipient's raw X25519 public key, or ``None``.

    ``source`` (``commit``, ``tag``) is recorded in the manifest when it has a value.
    """
    contents = {rel: collection.read(rel) for rel in collection.files}
    if MANIFEST_NAME in contents:
        raise BundleError("bad_path", f"{MANIFEST_NAME} is reserved for the bundle manifest")
    body = manifest(
        collection,
        contents,
        project=project,
        tuvl_version=tuvl_version,
        extras=extras,
        source=source,
    )
    check_limits({**contents, MANIFEST_NAME: canonical_json(body)})
    inner = payload({**contents, MANIFEST_NAME: canonical_json(body)})
    data, envelope = _seal(
        inner,
        project_name=project["name"],
        project_version=project["version"],
        tuvl_version=tuvl_version,
        extras=extras,
        sign_key=sign_key,
        encrypt_to=encrypt_to,
        recipient_key_id=recipient_key_id,
        timestamp=timestamp,
        _ephemeral=_ephemeral,
        _nonce=_nonce,
    )
    return Packed(
        data=data,
        envelope=envelope,
        manifest=body,
        content_sha256=sha256_hex(inner),
        file_count=len(contents) + 1,
    )


def reseal(
    verified: Verified,
    *,
    sign_key: bytes,
    encrypt_to: bytes | None = None,
    recipient_key_id: str | None = None,
    timestamp: str | None = None,
) -> Packed:
    """The verified payload, byte for byte, under a new envelope signed by *sign_key*.

    *verified* is what :func:`tuvl.bundle.verifier.verify` returned with the payload checked
    (decrypted when it was encrypted). ``encrypt_to`` is the new recipient's raw X25519 public key,
    or ``None`` for no encryption. Project name, version, ``tuvl_version`` and extras stay the
    original's; the old signature is not kept.
    """
    inner = verified.content
    if verified.manifest is None or inner is None:
        raise BundleError(
            "not_decrypted",
            "the payload was not decrypted and checked: verify the bundle with its decrypt key first",
        )
    # Kept, not rebuilt: another zlib (zlib-ng) compresses the same files to other bytes.
    content_sha256 = sha256_hex(inner)
    if (
        content_sha256 != verified.content_sha256
        or read_payload(inner) != (verified.manifest, verified.files)
        or json.loads(verified.envelope_bytes) != verified.envelope
    ):
        raise BundleError(
            "reseal_mismatch",
            "the bundle changed after it was verified (a changed bundle is a new ship)",
        )
    old = verified.envelope
    project_name, project_version = old.get("project_name"), old.get("project_version")
    tuvl_version, extras = old.get("tuvl_version"), old.get("extras")
    if not (
        isinstance(project_name, str)
        and isinstance(project_version, str)
        and isinstance(tuvl_version, str)
        and isinstance(extras, list)
        and all(isinstance(extra, str) for extra in extras)
    ):
        raise BundleError(
            "bad_envelope", "project_name, project_version, tuvl_version or extras is malformed"
        )
    data, envelope = _seal(
        inner,
        project_name=project_name,
        project_version=project_version,
        tuvl_version=tuvl_version,
        extras=extras,
        sign_key=sign_key,
        encrypt_to=encrypt_to,
        recipient_key_id=recipient_key_id,
        timestamp=timestamp,
    )
    return Packed(
        data=data,
        envelope=envelope,
        manifest=verified.manifest,
        content_sha256=content_sha256,
        file_count=len(verified.files) + 1,
    )


def _seal(
    inner: bytes,
    *,
    project_name: str,
    project_version: str,
    tuvl_version: str,
    extras: list[str],
    sign_key: bytes,
    encrypt_to: bytes | None,
    recipient_key_id: str | None,
    timestamp: str | None,
    _ephemeral: bytes | None = None,
    _nonce: bytes | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """The outer tar around the payload *inner*: ``(bundle bytes, envelope)``."""
    signer_pub = crypto.sign_public(sign_key)
    signer_id = crypto.key_id(signer_pub)
    encryption: dict[str, str] | None = None
    if encrypt_to is not None:
        recipient_id = recipient_key_id or crypto.key_id(encrypt_to)
        entry, ephemeral_pub, nonce = crypto.encrypt(
            inner,
            recipient_pub=encrypt_to,
            recipient_key_id=recipient_id,
            signer_key_id=signer_id,
            _ephemeral=_ephemeral,
            _nonce=_nonce,
        )
        encryption = {
            "alg": ENC_ALG,
            "ephemeral_pub": crypto.b64e(ephemeral_pub),
            "nonce": crypto.b64e(nonce),
            "recipient_key_id": recipient_id,
        }
        payload_name = PAYLOAD_ENC
    else:
        entry, payload_name = inner, PAYLOAD_PLAIN

    envelope = {
        "created_at": timestamp or created_at(),
        "encrypted": encryption is not None,
        "encryption": encryption,
        "extras": sorted(extras),
        "format": FORMAT,
        "payload_name": payload_name,
        "payload_sha256": sha256_hex(entry),
        "payload_size_bytes": len(entry),
        "project_name": project_name,
        "project_version": project_version,
        "signer": {"alg": SIGN_ALG, "key_id": signer_id, "public_key": crypto.b64e(signer_pub)},
        "tuvl_version": tuvl_version,
    }
    envelope_bytes = canonical_json(envelope)
    if len(envelope_bytes) > MAX_ENVELOPE_BYTES:
        raise BundleError("envelope_too_large", "envelope.json exceeds 64 KiB")
    signature = crypto.sign(sign_key, envelope_bytes)
    data = ustar(
        [(ENVELOPE_NAME, envelope_bytes), (SIGNATURE_NAME, signature), (payload_name, entry)]
    )
    return data, envelope
