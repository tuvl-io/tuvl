"""A fixed fixture project and a deterministic bundle built from it.

Other implementations test against the files this writes:

    uv run python -m tests.bundle.vector tests/bundle/vectors/v1

``verify_key.b64`` is the signer's Ed25519 public key, ``decrypt_key.b64`` the recipient's
X25519 private key, ``bundle.tuvlpkg`` the encrypted bundle and ``expected.json`` what a
reader must find in it.
"""

from __future__ import annotations

import hashlib
import json
import sys
import textwrap
from pathlib import Path

from tuvl.bundle import collector, crypto, packer

SIGN_SEED = bytes(range(1, 33))
RECIPIENT_PRIVATE = bytes(range(33, 65))
EPHEMERAL_PRIVATE = bytes(range(65, 97))
NONCE = bytes(range(97, 109))
TIMESTAMP = "2026-12-03T14:00:00Z"
RECIPIENT_KEY_ID = "tuvl-test-2026-q4"

FILES: dict[str, str] = {
    "pyproject.toml": """\
        [project]
        name = "refund_flow"
        version = "0.1.0"
        requires-python = ">=3.13"
        dependencies = ["tuvl>=2.1.1", "httpx"]
        """,
    "uv.lock": "version = 1\n",
    "tuvl.lock": "tuvl: 2.1.1\n",
    "config.yaml": "project_name: refund_flow\n",
    "workflows/refund_flow.yaml": """\
        kind: Workflow
        version: tuvl/v2
        metadata:
          name: refund_flow
        spec:
          trigger:
            schedule: { cron: "0 6 * * *", timezone: Europe/Berlin }
          models: [Order, Refund]
          agents:
            - id: notify
              engine: tool
              tool:
                use: http
                method: POST
                url: https://api.stripe.com/v1/refunds
                headers:
                  Authorization: Bearer ${STRIPE_API_KEY}
            - id: score
              engine: code
              code: { run: score_ticket }
          webhooks:
            - name: ops
              url: ${OPS_WEBHOOK_URL}
        """,
    "models/order.yaml": """\
        kind: ModelDefinition
        metadata: { name: Order }
        spec:
          fields:
            id: { type: int, primary_key: true }
        ---
        kind: ModelDefinition
        metadata: { name: Refund }
        spec:
          fields:
            id: { type: int, primary_key: true }
        """,
    "llms/default.yaml": """\
        kind: AgentModel
        metadata: { name: default }
        spec:
          model: openai/gpt-4o
        """,
    "env.yaml": """\
        kind: EnvConfig
        spec:
          variables:
            - name: OPENAI_API_KEY
              secret: true
              required: true
            - name: REFUND_LIMIT
              default: "100"
        """,
    "artifacts/tools/internal.yaml": """\
        kind: Artifact
        metadata: { name: internal, type: mcp }
        spec:
          url: https://mcp.internal.example.com/mcp
        """,
    "artifacts/prompts/triage.md": """\
        ---
        name: triage
        type: prompt
        ---
        Triage the refund.
        """,
    "agents/score_ticket.py": """\
        import decimal

        import httpx

        from tuvl.runtime.code import agent


        @agent("score_ticket")
        async def score_ticket(data, ctx):
            return {"score": decimal.Decimal("1")}
        """,
    "agents/_generated/schemas.py": "SCHEMAS = {}\n",
    ".tuvl/system.yaml": "kind: SystemConfig\n",
}

# Development material and secrets that must never reach a bundle.
DEV_FILES: dict[str, str] = {
    ".env": "OPENAI_API_KEY=not-a-key\n",
    ".env.production": "X=1\n",
    "specs/0001-refunds.md": "# spec\n",
    "tests/test_refund.yaml": "kind: Test\nmetadata: { name: t }\n",
    ".agents/skills/x.md": "skill\n",
    ".claude/settings.json": "{}\n",
    "deploy/Dockerfile": "FROM scratch\n",
    "agents/__pycache__/score_ticket.cpython-313.pyc": "junk",
    "server.pem": "pem\n",
    "README.md": "# readme\n",
    "AGENTS.md": "# agents\n",
    "workflows/refund.tasks.yaml": "kind: TaskPlan\nmetadata: { name: p }\n",
    ".tuvl/project.yaml": "kind: Project\nspec: { email: someone@example.com }\n",
}


def write_project(root: Path, *, dev_files: bool = True) -> Path:
    for rel, text in {**FILES, **(DEV_FILES if dev_files else {})}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        # the same bytes on every platform: the vector's hashes are over them
        path.write_text(textwrap.dedent(text), encoding="utf-8", newline="\n")
    return root


def build(root: Path, *, encrypt: bool = True, **overrides: object) -> packer.Packed:
    collection = collector.collect(root)
    kwargs: dict[str, object] = {
        "project": collector.project_info(root),
        "tuvl_version": "2.1.1",
        "extras": ["mcp"],
        "sign_key": SIGN_SEED,
        "encrypt_to": crypto.encrypt_public(RECIPIENT_PRIVATE) if encrypt else None,
        "recipient_key_id": RECIPIENT_KEY_ID,
        "timestamp": TIMESTAMP,
        "_ephemeral": EPHEMERAL_PRIVATE,
        "_nonce": NONCE,
    }
    kwargs.update(overrides)
    return packer.pack(collection, **kwargs)  # type: ignore[arg-type]


def emit(out_dir: Path, work_dir: Path) -> None:
    packed = build(write_project(work_dir))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "bundle.tuvlpkg").write_bytes(packed.data)
    (out_dir / "verify_key.b64").write_text(crypto.b64e(crypto.sign_public(SIGN_SEED)) + "\n")
    (out_dir / "decrypt_key.b64").write_text(crypto.b64e(RECIPIENT_PRIVATE) + "\n")
    expected = {
        "envelope": packed.envelope,
        "content_sha256": packed.content_sha256,
        "bundle_sha256": hashlib.sha256(packed.data).hexdigest(),
        "manifest": packed.manifest,
    }
    (out_dir / "expected.json").write_text(json.dumps(expected, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    import tempfile

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "tests/bundle/vectors/v1")
    with tempfile.TemporaryDirectory() as tmp:
        emit(target, Path(tmp))
    print(f"wrote {target}")
