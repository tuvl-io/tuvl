"""Signed and encrypted plugin bundles (``.tuvlpkg``, format ``tuvl.bundle/v1``).

A bundle is an uncompressed USTAR tar with exactly three entries, in this order:

1. ``envelope.json`` — canonical JSON metadata, signed as raw bytes
2. ``envelope.sig`` — the 64-byte Ed25519 signature over ``envelope.json``
3. ``payload.tar.gz.enc`` (encrypted) or ``payload.tar.gz`` (not encrypted)

The payload is a deterministic gzip'd tar of the project's runtime files plus
``bundle-manifest.json``. See ``docs/bundles.md`` for the full wire format.
"""

from __future__ import annotations

FORMAT = "tuvl.bundle/v1"
ENC_ALG = "X25519-HKDF-SHA256-AES256GCM"
SIGN_ALG = "Ed25519"

ENVELOPE_NAME = "envelope.json"
SIGNATURE_NAME = "envelope.sig"
PAYLOAD_PLAIN = "payload.tar.gz"
PAYLOAD_ENC = "payload.tar.gz.enc"
MANIFEST_NAME = "bundle-manifest.json"
MANIFEST_VERSION = "1"

MAX_ENVELOPE_BYTES = 64 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_FILES = 2000


class BundleError(Exception):
    """A bundle could not be built or verified; ``code`` is stable for machine output."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


_RUNTIME_NAMES = frozenset(
    {
        "BundleRuntime",
        "PreparedBundle",
        "RunningBundle",
        "RuntimeContext",
        "MissingRuntimeEnvError",
        "BundleVersionError",
        "BundleRuntimeError",
    }
)


def __getattr__(name: str) -> object:
    # The runtime imports the engine; the packer and verifier must not.
    if name in _RUNTIME_NAMES:
        from tuvl.bundle import runtime

        return getattr(runtime, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
