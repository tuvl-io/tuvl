"""Bundle cryptography: Ed25519 signatures, X25519 + HKDF-SHA256 + AES-256-GCM encryption.

Every key is its raw 32 bytes, written as standard RFC 4648 base64.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from tuvl.bundle import FORMAT, BundleError

KEY_BYTES = 32
NONCE_BYTES = 12
HKDF_INFO = b"tuvl.bundle/v1:enc"


def b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def b64d(text: str, *, size: int | None = None, what: str = "value") -> bytes:
    try:
        raw = base64.b64decode(text.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise BundleError("bad_base64", f"{what} is not valid base64") from exc
    if size is not None and len(raw) != size:
        raise BundleError("bad_key_length", f"{what} must be {size} bytes, got {len(raw)}")
    return raw


def key_id(public_raw: bytes) -> str:
    """First 16 hex characters of sha256 over the raw public key."""
    return hashlib.sha256(public_raw).hexdigest()[:16]


def _raw_private(key: Ed25519PrivateKey | X25519PrivateKey) -> bytes:
    return key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())


def _raw_public(key: Ed25519PublicKey | X25519PublicKey) -> bytes:
    return key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def generate_sign_keypair() -> tuple[bytes, bytes]:
    """``(private, public)`` raw Ed25519 keys."""
    key = Ed25519PrivateKey.generate()
    return _raw_private(key), _raw_public(key.public_key())


def generate_encrypt_keypair() -> tuple[bytes, bytes]:
    """``(private, public)`` raw X25519 keys."""
    key = X25519PrivateKey.generate()
    return _raw_private(key), _raw_public(key.public_key())


def sign_public(private_raw: bytes) -> bytes:
    return _raw_public(Ed25519PrivateKey.from_private_bytes(private_raw).public_key())


def encrypt_public(private_raw: bytes) -> bytes:
    return _raw_public(X25519PrivateKey.from_private_bytes(private_raw).public_key())


def resolve_key(spec: str, *, what: str) -> bytes:
    """Raw 32-byte key from ``env:NAME``, a file holding base64, or a base64 literal."""
    value = spec.strip()
    if value.startswith("env:"):
        name = value[4:]
        value = os.environ.get(name, "").strip()
        if not value:
            raise BundleError("key_missing", f"{what}: environment variable {name} is not set")
    path = Path(value).expanduser()
    if len(value) < 4096 and path.is_file():
        try:
            value = path.read_text().strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise BundleError("key_unreadable", f"{what}: cannot read {path}: {exc}") from exc
    return b64d(value, size=KEY_BYTES, what=what)


def sign(private_raw: bytes, data: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(private_raw).sign(data)


def verify(public_raw: bytes, signature: bytes, data: bytes) -> None:
    try:
        Ed25519PublicKey.from_public_bytes(public_raw).verify(signature, data)
    except InvalidSignature as exc:
        raise BundleError(
            "bad_signature", "envelope.sig does not verify with the given key"
        ) from exc


def build_aad(
    recipient_key_id: str, signer_key_id: str, ephemeral_pub: bytes, recipient_pub: bytes
) -> bytes:
    return (
        FORMAT.encode("ascii")
        + b"|"
        + recipient_key_id.encode("utf-8")
        + b"|"
        + signer_key_id.encode("utf-8")
        + b"|"
        + ephemeral_pub
        + recipient_pub
    )


def _aes_key(shared: bytes, ephemeral_pub: bytes, recipient_pub: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=ephemeral_pub + recipient_pub,
        info=HKDF_INFO,
    ).derive(shared)


def encrypt(
    plaintext: bytes,
    *,
    recipient_pub: bytes,
    recipient_key_id: str,
    signer_key_id: str,
    _ephemeral: bytes | None = None,
    _nonce: bytes | None = None,
) -> tuple[bytes, bytes, bytes]:
    """``(ciphertext_with_tag, ephemeral_pub, nonce)``.

    ``_ephemeral`` and ``_nonce`` exist only to produce fixed test vectors.
    """
    ephemeral = (
        X25519PrivateKey.from_private_bytes(_ephemeral)
        if _ephemeral is not None
        else X25519PrivateKey.generate()
    )
    ephemeral_pub = _raw_public(ephemeral.public_key())
    try:
        shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient_pub))
    except ValueError as exc:
        raise BundleError("bad_recipient_key", "the recipient public key is not usable") from exc
    nonce = _nonce if _nonce is not None else os.urandom(NONCE_BYTES)
    aad = build_aad(recipient_key_id, signer_key_id, ephemeral_pub, recipient_pub)
    ciphertext = AESGCM(_aes_key(shared, ephemeral_pub, recipient_pub)).encrypt(
        nonce, plaintext, aad
    )
    return ciphertext, ephemeral_pub, nonce


def decrypt(
    ciphertext: bytes,
    *,
    recipient_priv: bytes,
    ephemeral_pub: bytes,
    nonce: bytes,
    recipient_key_id: str,
    signer_key_id: str,
) -> bytes:
    key = X25519PrivateKey.from_private_bytes(recipient_priv)
    recipient_pub = _raw_public(key.public_key())
    try:
        shared = key.exchange(X25519PublicKey.from_public_bytes(ephemeral_pub))
    except ValueError as exc:
        raise BundleError("decrypt_failed", "the ephemeral public key is not usable") from exc
    aad = build_aad(recipient_key_id, signer_key_id, ephemeral_pub, recipient_pub)
    try:
        return AESGCM(_aes_key(shared, ephemeral_pub, recipient_pub)).decrypt(
            nonce, ciphertext, aad
        )
    except InvalidTag as exc:
        raise BundleError(
            "decrypt_failed",
            "the payload does not decrypt: wrong key, or the ciphertext, recipient or signer "
            "does not match the envelope",
        ) from exc
