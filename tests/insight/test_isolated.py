"""Project checks of the dev API run in a process of their own: the dev server's loop and registries stay free."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any

import pytest

from tuvl.core.config import use_project
from tuvl_insight import isolated
from tuvl_insight.isolated import CheckError, run_check


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("isolated")
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("TUVL_", "GEMINI_", "POSTGRES_"))
    }
    made = subprocess.run(  # noqa: S603 - this interpreter
        [sys.executable, "-c", "from tuvl.cli import app; app()", "init", "demo", "--sample", "--preset", "ollama", "-y"],
        cwd=root, env=env, capture_output=True, text=True, timeout=180, check=False,
    )  # fmt: skip
    assert made.returncode == 0, made.stdout + made.stderr
    return root / "demo"


@pytest.fixture
def loaded(project: Path) -> Path:
    from tuvl.core.config import settings
    from tuvl.core.config_loader import load_all_configs
    from tuvl.runtime.code import load_agents

    use_project(project)
    load_all_configs(project)
    load_agents(settings.dir_for("agents"))
    return project


@pytest.fixture(autouse=True)
def fresh_state() -> None:
    isolated._STATES.clear()


class Spawns:
    """Counts the child processes; with *script*, runs that Python code instead of the real check."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, script: str | None = None) -> None:
        self.procs: list[subprocess.Popen[bytes]] = []
        real = isolated._spawn

        def spawn(
            op: str, args: dict[str, Any], result_file: Path, log: IO[bytes]
        ) -> subprocess.Popen[bytes]:
            if script is None:
                proc = real(op, args, result_file, log)
            else:
                proc = subprocess.Popen(  # noqa: S603 - this interpreter
                    [sys.executable, "-c", script, str(result_file)], stdout=log, stderr=log,
                    **isolated._detach(),
                )  # fmt: skip
            self.procs.append(proc)
            return proc

        monkeypatch.setattr(isolated, "_spawn", spawn)


SLOW = "import time; time.sleep(60)"
HALF_SECOND = "import json, sys, time; time.sleep(0.5); open(sys.argv[1], 'w').write(json.dumps({'result': 7}))"


async def test_the_loop_stays_free_and_the_live_registries_untouched(loaded: Path) -> None:
    from tuvl.contract.registry import TESTS, WORKFLOWS
    from tuvl.runtime import decision

    workflows, tests, providers = dict(WORKFLOWS), dict(TESTS), dict(decision.PROVIDERS)
    longest = 0.0
    running = True

    async def tick() -> None:
        nonlocal longest
        while running:
            start = time.monotonic()
            await asyncio.sleep(0.01)
            longest = max(longest, time.monotonic() - start)

    ticker = asyncio.create_task(tick())
    try:
        status = await run_check("status", {"project": str(loaded), "run_tests": True})
        verify = await run_check("verify", {"project": str(loaded), "run_tests": True})
        valid = await run_check("validate", {"project": str(loaded)})
    finally:
        running = False
        await ticker
    assert status["done"] is True and verify["ok"] is True and valid["valid"] is True
    assert longest < 0.5, f"the loop was blocked for {longest:.2f} s"
    # the same objects: nothing was reloaded or swapped in the server's process
    assert all(WORKFLOWS[n] is d for n, d in workflows.items()) and dict(WORKFLOWS) == workflows
    assert all(TESTS[n] is d for n, d in tests.items())
    assert providers == decision.PROVIDERS


async def test_identical_checks_share_one_run_and_reuse_it_until_a_file_changes(
    loaded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = Spawns(monkeypatch)
    args = {"project": str(loaded), "run_tests": False}
    first, second = await asyncio.gather(run_check("status", args), run_check("status", args))
    assert first == second and len(spawns.procs) == 1
    assert await run_check("status", args) == first and len(spawns.procs) == 1
    workflow = loaded / "workflows" / "triage_ticket.yaml"
    workflow.write_text(workflow.read_text() + "\n")
    await run_check("status", args)
    assert len(spawns.procs) == 2


async def test_a_check_whose_callers_all_left_is_stopped(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = Spawns(monkeypatch, SLOW)
    gone = False

    async def disconnected() -> bool:
        return gone

    async def leave() -> None:
        nonlocal gone
        await asyncio.sleep(0.3)
        gone = True

    leaving = asyncio.create_task(leave())
    with pytest.raises(CheckError) as left:
        await run_check(
            "validate",
            {"project": str(project), "draft": True},
            is_disconnected=disconnected,
            poll_s=0.05,
        )
    await leaving
    assert left.value.status == 499
    proc = spawns.procs[0]
    for _ in range(100):
        if proc.poll() is not None:
            break
        await asyncio.sleep(0.05)
    assert proc.poll() is not None, "the child outlived every caller"


async def test_one_caller_leaving_does_not_stop_a_check_another_waits_for(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = Spawns(monkeypatch, HALF_SECOND)

    async def gone() -> bool:
        return True

    args = {"project": str(project), "draft": True}
    staying = asyncio.create_task(run_check("validate", args))
    await asyncio.sleep(0.05)
    with pytest.raises(CheckError):
        await run_check("validate", args, is_disconnected=gone, poll_s=0.05)
    assert await staying == 7 and len(spawns.procs) == 1


async def test_a_check_past_its_timeout_is_stopped(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawns = Spawns(monkeypatch, SLOW)
    monkeypatch.setattr(isolated, "_DEFAULT_TIMEOUT_S", 0.3)
    with pytest.raises(CheckError) as late:
        await run_check("validate", {"project": str(project), "draft": True})
    assert late.value.status == 504
    assert spawns.procs[0].poll() is not None


async def test_a_problem_in_the_child_is_an_http_answer(project: Path, tmp_path: Path) -> None:
    with pytest.raises(CheckError) as unknown:
        await run_check("nonsense", {"project": str(project)})
    assert unknown.value.status == 400
    broken = tmp_path / "broken"
    (broken / "specs").mkdir(parents=True)
    (broken / "specs" / "a.md").write_text("# A\n")
    (broken / "specs" / "a.tasks.yaml").write_text(json.dumps({"kind": "TaskPlan", "spec": 3}))
    with pytest.raises(CheckError) as bad:
        await run_check("status", {"project": str(broken), "run_tests": False})
    assert bad.value.status == 422 and "not a valid task list" in bad.value.detail
