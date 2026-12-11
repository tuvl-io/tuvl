"""A host asks a running bundle whether it may sleep: a cron app is idle between runs until its next fire."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx

from tests.bundle import runtime_project, vector
from tests.bundle.test_bundle_runtime import (  # noqa: F401 - the database fixture
    VERIFY,
    own_database,
    runtime_env,
)
from tuvl.bundle import collector, packer
from tuvl.bundle.runtime import BundleRuntime
from tuvl.core.engine import scheduler

CRON = "30 4 * * *"
NIGHTLY = f"""\
kind: Workflow
version: tuvl/v2
metadata: {{ name: nightly }}
spec:
  trigger:
    schedule: {{ cron: "{CRON}", input: {{ score: 3 }} }}
    input: {{ score: int }}
  agents:
    - id: label
      description: Label the score
      engine: code
      effect: read
      code: {{ run: label_score }}
      inputs: {{ score: int }}
      outputs: {{ label: str }}
      routes: {{ default: END }}
"""


def _cron_bundle(tmp_path: Path) -> Path:
    root = runtime_project.write(tmp_path / "src")
    (root / "workflows" / "nightly.yaml").write_text(NIGHTLY)
    packed = packer.pack(
        collector.collect(root),
        project=collector.project_info(root),
        tuvl_version="2.1.1",
        extras=[],
        sign_key=vector.SIGN_SEED,
        encrypt_to=None,
    )
    out = tmp_path / "nightly.tuvlpkg"
    out.write_bytes(packed.data)
    return out


async def test_a_cron_app_is_idle_between_runs_until_its_next_fire(
    tmp_path: Path,
    own_database: str,  # noqa: F811
) -> None:
    prepared = BundleRuntime.prepare(_cron_bundle(tmp_path), verify_key=VERIFY, decrypt_key=None)
    running = prepared.start(env=runtime_env(own_database, TUVL_SCHEDULER_ENABLED="true"))
    before = datetime.now(UTC)
    try:
        app = running.asgi_app
        async with app.router.lifespan_context(app):
            started = await running.activity()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://bundle") as client:
                answer = await client.post("/api/screen", json={"name": "Ada", "ssn": "x"})
            after_a_run = await running.activity()
    finally:
        await running.close()
    assert answer.status_code == 200, answer.text
    next_fire = scheduler.upcoming(CRON, 1, after=before)[0]
    assert started.busy is False and started.next_wake == next_fire, started
    assert after_a_run.busy is False and after_a_run.next_wake == next_fire, after_a_run
