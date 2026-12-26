"""Read ``.tuvlpkg`` bundles: verify the signature and payload hash before decrypting or unpacking.

Both tar layers are parsed by hand as strict USTAR: regular files only, checksummed headers,
safe relative names and hard limits on sizes and counts. Nothing touches the disk until
:func:`extract` is called on a fully verified bundle.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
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

_BLOCK = 512
_GCM_TAG = 16
_COMMIT = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")
MAX_TAG_CHARS = 100
MAX_PAYLOAD_BYTES = MAX_UNCOMPRESSED_BYTES + _GCM_TAG
MAX_BUNDLE_BYTES = MAX_ENVELOPE_BYTES + MAX_PAYLOAD_BYTES + 64 * _BLOCK


@dataclass
class Verified:
    envelope: dict[str, Any]
    envelope_bytes: bytes
    signer_key_id: str
    decrypted: bool = False
    content_sha256: str | None = None
    manifest: dict[str, Any] | None = None
    files: dict[str, bytes] = field(default_factory=dict)
    content: bytes | None = field(default=None, repr=False)

    def summary(self) -> dict[str, Any]:
        """The stable fields ``tuvl verify bundle --json`` reports."""
        env = self.envelope
        checked = self.manifest is not None
        source = self.manifest.get("source") if self.manifest else None
        return {
            "format": env["format"],
            "project_name": env.get("project_name"),
            "project_version": env.get("project_version"),
            "tuvl_version": env.get("tuvl_version"),
            "encrypted": env["encrypted"],
            "signer_key_id": self.signer_key_id,
            "recipient_key_id": (env.get("encryption") or {}).get("recipient_key_id"),
            "payload_sha256": env["payload_sha256"],
            "payload_checked": checked,
            "content_sha256": self.content_sha256,
            "file_count": len(self.files) + 1 if checked else None,
            # like the manifest's: only when the bundle records one
            **({"source": source} if source is not None else {}),
        }


def _octal(field_bytes: bytes, what: str) -> int:
    text = field_bytes.rstrip(b"\0 ").lstrip(b" ")
    if not text:
        return 0
    if not all(48 <= c <= 55 for c in text):
        raise BundleError("bad_tar", f"tar header: {what} is not an octal number")
    return int(text, 8)


def safe_name(name: str) -> str:
    """*name* when it is a safe relative POSIX path; :class:`BundleError` otherwise."""
    if not name or len(name) > 255 or "\0" in name or "\\" in name:
        raise BundleError("unsafe_path", f"unsafe path in bundle: {name!r}")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise BundleError("unsafe_path", f"absolute path in bundle: {name!r}")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise BundleError("unsafe_path", f"unsafe path in bundle: {name!r}")
    return name


def read_ustar(data: bytes, *, max_entries: int) -> list[tuple[str, bytes]]:
    """The regular-file entries of an uncompressed USTAR tar, in order."""
    entries: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    parents: set[str] = set()
    offset = 0
    while True:
        if offset + _BLOCK > len(data):
            raise BundleError("bad_tar", "tar archive is truncated")
        header = data[offset : offset + _BLOCK]
        if header == b"\0" * _BLOCK:
            if any(data[offset:]):
                raise BundleError("bad_tar", "data after the end of the tar archive")
            return entries
        if header[257:263] != b"ustar\0" or header[263:265] != b"00":
            raise BundleError("bad_tar", "not a POSIX USTAR tar entry")
        stored = _octal(header[148:156], "checksum")
        if stored != sum(header[:148]) + 8 * 32 + sum(header[156:]):
            raise BundleError("bad_tar", "tar header checksum mismatch")
        typeflag = header[156:157]
        raw_name = header[0:100].split(b"\0", 1)[0]
        prefix = header[345:500].split(b"\0", 1)[0]
        try:
            name = ((prefix + b"/" + raw_name) if prefix else raw_name).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BundleError("unsafe_path", "tar entry name is not UTF-8") from exc
        if typeflag not in (b"0", b"\0"):
            kind = {b"1": "hard link", b"2": "symlink", b"5": "directory"}.get(
                typeflag, f"special entry (type {typeflag!r})"
            )
            raise BundleError("unsafe_entry", f"{name!r}: {kind} entries are not allowed")
        safe_name(name)
        folded = name.casefold()
        if folded in seen:
            raise BundleError("duplicate_entry", f"{name!r} appears more than once")
        dirs = {folded.rsplit("/", i)[0] for i in range(1, folded.count("/") + 1)}
        if folded in parents or dirs & seen:
            raise BundleError("path_conflict", f"{name!r} is both a file and a directory")
        seen.add(folded)
        parents.update(dirs)
        if len(entries) >= max_entries:
            raise BundleError("too_many_files", f"more than {max_entries} entries")
        size = _octal(header[124:136], "size")
        start = offset + _BLOCK
        end = start + size
        if end > len(data):
            raise BundleError("bad_tar", f"{name!r} is truncated")
        entries.append((name, data[start:end]))
        offset = start + ((size + _BLOCK - 1) // _BLOCK) * _BLOCK


def _gunzip(data: bytes) -> bytes:
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = inflater.decompress(data, MAX_UNCOMPRESSED_BYTES + 1)
    except zlib.error as exc:
        raise BundleError("bad_payload", f"payload is not valid gzip: {exc}") from exc
    if len(out) > MAX_UNCOMPRESSED_BYTES or inflater.unconsumed_tail:
        raise BundleError(
            "payload_too_large", f"payload expands beyond {MAX_UNCOMPRESSED_BYTES} bytes"
        )
    if not inflater.eof or inflater.unused_data:
        raise BundleError("bad_payload", "payload gzip stream is truncated or has trailing data")
    return out


def _envelope(raw: bytes) -> dict[str, Any]:
    try:
        env = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError("bad_envelope", f"envelope.json is not JSON: {exc}") from exc
    if not isinstance(env, dict) or env.get("format") != FORMAT:
        raise BundleError("bad_envelope", f"envelope format is not {FORMAT}")
    return env


def _str(obj: Any, key: str) -> str:
    value = obj.get(key) if isinstance(obj, dict) else None
    if not isinstance(value, str):
        raise BundleError("bad_envelope", f"envelope field {key} is missing or not a string")
    return value


def verify(data: bytes, *, verify_key: bytes, decrypt_key: bytes | None = None) -> Verified:
    """Verify *data* (a whole ``.tuvlpkg``) against the trusted Ed25519 *verify_key*.

    Order: outer structure, signature over the raw envelope bytes, envelope fields,
    payload hash and size; only then decrypt (when encrypted and a key is given),
    gunzip under a size cap, parse the inner tar and check every file hash.
    """
    if len(data) > MAX_BUNDLE_BYTES:
        raise BundleError("bundle_too_large", "bundle exceeds the size limit")
    entries = read_ustar(data, max_entries=3)
    names = [name for name, _ in entries]
    if len(entries) != 3 or names[:2] != [ENVELOPE_NAME, SIGNATURE_NAME]:
        raise BundleError(
            "bad_layout",
            f"expected {ENVELOPE_NAME}, {SIGNATURE_NAME} and the payload, found {names}",
        )
    (_, envelope_bytes), (_, signature), (payload_name, entry) = entries
    if len(envelope_bytes) > MAX_ENVELOPE_BYTES:
        raise BundleError("envelope_too_large", "envelope.json exceeds 64 KiB")
    if len(signature) != 64:
        raise BundleError("bad_signature", "envelope.sig must be exactly 64 bytes")
    if len(entry) > MAX_PAYLOAD_BYTES:
        raise BundleError("payload_too_large", "payload exceeds the size limit")

    crypto.verify(verify_key, signature, envelope_bytes)
    env = _envelope(envelope_bytes)
    signer = env.get("signer")
    signer_id = crypto.key_id(verify_key)
    if (
        _str(signer, "alg") != SIGN_ALG
        or _str(signer, "public_key") != crypto.b64e(verify_key)
        or _str(signer, "key_id") != signer_id
    ):
        raise BundleError("signer_mismatch", "envelope signer does not match the verify key")
    encrypted = env.get("encrypted")
    if encrypted is not True and encrypted is not False:
        raise BundleError("bad_envelope", "envelope field encrypted must be true or false")
    expected = PAYLOAD_ENC if encrypted else PAYLOAD_PLAIN
    if payload_name != expected or _str(env, "payload_name") != expected:
        raise BundleError("bad_layout", f"payload entry must be {expected}")
    if _str(env, "payload_sha256") != hashlib.sha256(entry).hexdigest():
        raise BundleError("payload_hash_mismatch", "payload does not match payload_sha256")
    if env.get("payload_size_bytes") != len(entry):
        raise BundleError("payload_hash_mismatch", "payload does not match payload_size_bytes")

    result = Verified(envelope=env, envelope_bytes=envelope_bytes, signer_key_id=signer_id)
    if encrypted:
        enc = env.get("encryption")
        if _str(enc, "alg") != ENC_ALG:
            raise BundleError("bad_envelope", f"encryption alg must be {ENC_ALG}")
        ephemeral = crypto.b64d(_str(enc, "ephemeral_pub"), size=32, what="ephemeral_pub")
        nonce = crypto.b64d(_str(enc, "nonce"), size=12, what="nonce")
        recipient_id = _str(enc, "recipient_key_id")
        if decrypt_key is None:
            return result
        inner = crypto.decrypt(
            entry,
            recipient_priv=decrypt_key,
            ephemeral_pub=ephemeral,
            nonce=nonce,
            recipient_key_id=recipient_id,
            signer_key_id=signer_id,
        )
    else:
        if env.get("encryption") is not None:
            raise BundleError("bad_envelope", "encryption must be null when encrypted is false")
        inner = entry

    result.content_sha256 = hashlib.sha256(inner).hexdigest()
    result.manifest, result.files = read_payload(inner)
    result.decrypted = bool(encrypted)
    result.content = inner
    return result


def read_payload(content: bytes) -> tuple[dict[str, Any], dict[str, bytes]]:
    """``(manifest, files)`` of a decrypted ``payload.tar.gz``, every file hash checked."""
    files = dict(read_ustar(_gunzip(content), max_entries=MAX_FILES))
    raw_manifest = files.pop(MANIFEST_NAME, None)
    if raw_manifest is None:
        raise BundleError("bad_manifest", f"{MANIFEST_NAME} is missing")
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError("bad_manifest", f"{MANIFEST_NAME} is not JSON: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("manifest_version") != MANIFEST_VERSION:
        raise BundleError("bad_manifest", f"{MANIFEST_NAME} version is not {MANIFEST_VERSION}")
    hashes = manifest.get("file_hashes")
    if not isinstance(hashes, dict) or set(hashes) != set(files):
        raise BundleError(
            "file_hash_mismatch", "file_hashes does not list exactly the payload files"
        )
    for name, data in files.items():
        if hashes[name] != hashlib.sha256(data).hexdigest():
            raise BundleError("file_hash_mismatch", f"{name} does not match its file hash")
    check_source(manifest)
    ui.from_manifest(manifest)
    return manifest, files


def check_source(manifest: dict[str, Any]) -> None:
    """The manifest's ``source``, when present, is an object with a hex ``commit`` and a short ``tag``; other keys are ignored."""
    if "source" not in manifest:
        return
    source = manifest["source"]
    if not isinstance(source, dict):
        raise BundleError("bad_manifest", f"{MANIFEST_NAME}: source must be an object")
    commit, tag = source.get("commit"), source.get("tag")
    if "commit" in source and not (isinstance(commit, str) and _COMMIT.fullmatch(commit)):
        raise BundleError(
            "bad_manifest", f"{MANIFEST_NAME}: source.commit must be 40 or 64 hex characters"
        )
    if "tag" in source and not (isinstance(tag, str) and len(tag) <= MAX_TAG_CHARS):
        raise BundleError(
            "bad_manifest",
            f"{MANIFEST_NAME}: source.tag must be a string of at most {MAX_TAG_CHARS} characters",
        )


def read_bundle(path: Path) -> bytes:
    with open(path, "rb") as handle:
        data = handle.read(MAX_BUNDLE_BYTES + 1)
    if len(data) > MAX_BUNDLE_BYTES:
        raise BundleError("bundle_too_large", "bundle exceeds the size limit")
    return data


def extract(verified: Verified, dest: Path) -> list[str]:
    """Write a verified bundle's files under *dest*, which must be missing or empty."""
    if verified.manifest is None:
        raise BundleError("not_decrypted", "only a fully verified payload can be extracted")
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise BundleError("dest_not_empty", f"{dest} is not empty")
    root = dest.resolve()
    written = []
    for name in sorted(verified.files):
        target = root.joinpath(*PurePosixPath(safe_name(name)).parts)
        if not target.resolve().is_relative_to(root):
            raise BundleError("unsafe_path", f"{name!r} escapes the destination")
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o644)
        with os.fdopen(fd, "wb") as handle:
            handle.write(verified.files[name])
        written.append(name)
    return written
