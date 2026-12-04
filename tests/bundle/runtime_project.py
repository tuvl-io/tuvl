"""A small runnable project for the bundle runtime tests: two code agents in a row."""

from __future__ import annotations

import textwrap
from pathlib import Path

from tests.bundle import vector
from tuvl.bundle import collector, crypto, packer

FILES: dict[str, str] = {
    "pyproject.toml": """\
        [project]
        name = "screening"
        version = "0.1.0"
        requires-python = ">=3.13"
        dependencies = ["tuvl"]
        """,
    "uv.lock": "version = 1\n",
    "tuvl.lock": "tuvl: 2.1.1\n",
    "models/applicant.yaml": """\
        kind: ModelDefinition
        version: v1
        metadata: { name: Applicant, schema_version: v1 }
        spec:
          tablename: bundle_applicants
          fields:
            - { name: id, type: uuid, primary_key: true, input: false }
            - { name: name, type: string, required: true }
            - { name: ssn, type: string, secure: true }
        """,
    "datasources/postgres.yaml": """\
        kind: DataSource
        version: v1
        metadata: { name: main, primary: true }
        spec:
          type: postgresql
          driver: asyncpg
          connection:
            host: ${POSTGRES_HOST}
            port: ${POSTGRES_PORT}
            database: ${POSTGRES_DB}
            username: ${POSTGRES_USER}
            password: ${POSTGRES_PASSWORD}
          pooling: { min_size: 1, max_size: 2 }
        """,
    "datasources/redis.yaml": """\
        kind: RedisConfig
        version: v1
        enabled: false
        metadata: { name: cache }
        spec:
          type: redis
          connection: { url: "${REDIS_URL:redis://localhost:6379/0}" }
        """,
    "env.yaml": """\
        kind: EnvConfig
        spec:
          variables:
            - { name: APP_TOKEN, secret: true, required: true }
        """,
    "workflows/screen.yaml": """\
        kind: Workflow
        version: tuvl/v2
        metadata: { name: screen }
        spec:
          models: [Applicant]
          trigger:
            http: { path: /api/screen, method: POST, public: true }
            input: { name: str, ssn: str }
          agents:
            - id: score
              description: Score the applicant
              engine: code
              effect: read
              code: { run: score_applicant, with: { token: "${APP_TOKEN}" } }
              inputs: { name: str, ssn: str }
              outputs: { score: int }
              routes: { default: label, error: END.failed }
            - id: label
              description: Label the score
              engine: code
              effect: read
              code: { run: label_score }
              inputs: { score: int }
              outputs: { label: str }
              routes: { default: END, error: END.failed }
          outputs:
            default: { status: 200, body: { label: "{{ label }}", score: "{{ score }}" } }
            failed: { status: 422, body: { error: failed } }
        """,
    "agents/score_applicant.py": """\
        from tuvl import agent


        @agent("score_applicant")
        async def score_applicant(inp, ctx):
            return {"score": len(inp.name) + (1 if ctx.params.get("token") else 0)}
        """,
    "agents/label_score.py": """\
        from agents.helpers import label_for
        from tuvl import agent


        @agent("label_score")
        async def label_score(inp, ctx):
            return {"label": label_for(inp.score)}
        """,
    "agents/helpers.py": """\
        def label_for(score):
            return "high" if score > 5 else "low"
        """,
}


def write(root: Path) -> Path:
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
    return root


def bundle(root: Path, out: Path, *, tuvl_version: str = "2.1.1", encrypt: bool = True) -> Path:
    collection = collector.collect(write(root))
    packed = packer.pack(
        collection,
        project=collector.project_info(root),
        tuvl_version=tuvl_version,
        extras=[],
        sign_key=vector.SIGN_SEED,
        encrypt_to=crypto.encrypt_public(vector.RECIPIENT_PRIVATE) if encrypt else None,
    )
    out.write_bytes(packed.data)
    return out
