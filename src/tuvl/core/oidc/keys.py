"""The RSA key that signs RS256 ID tokens (``TUVL_OIDC_RSA_KEY``, a PEM private key).

Ed25519 (the engine's ``TUVL_SIGNING_KEY``) signs everything else and EdDSA ID tokens. Most OpenID client
libraries only take RS256, so a provider signs ID tokens with RSA unless a client asks for EdDSA. Without
the variable the development server makes a key for this process; production refuses to start the
provider.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tuvl.core import env as runtime_env
from tuvl.core.logger import logger

ENV_VAR = "TUVL_OIDC_RSA_KEY"
_MIN_BITS = 2048


def _b64url_int(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def generate_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _load(pem: str) -> rsa.RSAPrivateKey:
    text = pem.strip().replace("\\n", "\n")
    try:
        key = serialization.load_pem_private_key(text.encode(), password=None)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"{ENV_VAR} is not a PEM private key without a passphrase") from exc
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < _MIN_BITS:
        raise RuntimeError(f"{ENV_VAR} must be an RSA key of at least {_MIN_BITS} bits")
    return key


class RSAKey:
    def __init__(self, private: rsa.RSAPrivateKey, *, ephemeral: bool) -> None:
        self.private_key = private
        self.ephemeral = ephemeral
        numbers = private.public_key().public_numbers()
        der = private.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.kid = "rsa-" + base64.urlsafe_b64encode(hashlib.sha256(der).digest()[:12]).decode()
        self.jwk = {
            "kty": "RSA",
            "n": _b64url_int(numbers.n),
            "e": _b64url_int(numbers.e),
            "kid": self.kid,
            "alg": "RS256",
            "use": "sig",
        }


_key: RSAKey | None = None


def get_rsa_key() -> RSAKey:
    """The process's RSA signing key; ``RuntimeError`` in production without ``TUVL_OIDC_RSA_KEY``."""
    global _key
    if _key is None:
        pem = runtime_env.get(ENV_VAR, "").strip()
        if pem:
            _key = RSAKey(_load(pem), ephemeral=False)
        else:
            from tuvl.core.config import settings

            if not settings.tuvl_dev_mode:
                raise RuntimeError(
                    f"{ENV_VAR} must be set for the OpenID provider in production "
                    "(tuvl generate key --type oidc-rsa)"
                )
            _key = RSAKey(
                rsa.generate_private_key(public_exponent=65537, key_size=_MIN_BITS),
                ephemeral=True,
            )
            logger.warning(
                "oidc.key.ephemeral",
                env_var=ENV_VAR,
                reason="RS256 ID tokens are signed with a key made for this process",
            )
    return _key


def reset() -> None:
    global _key
    _key = None


def swap_rsa_key(key: RSAKey | None) -> RSAKey | None:
    """Put *key* in place (``None``: read the variable again on next use); returns the old one."""
    global _key
    previous, _key = _key, key
    return previous
