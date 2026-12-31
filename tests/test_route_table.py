"""The HTTP route table of the app, in dev mode and in production, is pinned.

The thin-core split moves code between packages but must not add, drop or rename a route. Regenerate a
snapshot with `UPDATE_SNAPSHOTS=1 pytest tests/test_route_table.py` and say why in the commit.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SNAPSHOTS = Path(__file__).parent / "snapshots"

PROBE = """
import json
import os
import re
import sys

if os.environ.get("TUVL_TEST_HIDE_INSIGHT"):
    sys.modules["tuvl_insight"] = None  # what an install without tuvl-insight looks like

from starlette.routing import Match

from tuvl.main import app

declared = set()


def walk(routes, prefix=""):
    for route in routes:
        path = prefix + getattr(route, "path", "")
        if getattr(route, "methods", None):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                declared.add((method, path))
        elif getattr(route, "routes", None):
            walk(route.routes, path)


walk(app.routes)
# FastAPI answers a URL with the first route that matches, so also record which handler that is: moving a
# router in the registration order must not let one route shadow another.
table = {}
for method, path in sorted(declared):
    scope = {
        "type": "http", "method": method, "path": re.sub(r"\\{[^}]+\\}", "x", path),
        "root_path": "", "headers": [], "query_string": b"",
    }
    handler = next(
        (getattr(r, "endpoint", r).__name__ for r in app.routes if r.matches(scope)[0] == Match.FULL), None
    )
    table[f"{method} {path}"] = handler
print(json.dumps(table, sort_keys=True))
"""

DEV = {
    "TUVL_ENV": "development",
    "TUVL_DEV_MODE": "true",
    "TUVL_ALLOW_DEV_AUTH": "true",
    "TUVL_DEV_API_KEY": "route-table-key",
}
DEV_WITHOUT_INSIGHT = {**DEV, "TUVL_TEST_HIDE_INSIGHT": "1"}
PRODUCTION = {"TUVL_ENV": "production", "TUVL_SIGNING_KEY": "k" * 40}
PRODUCTION_WITH_IAM = {**PRODUCTION, "TUVL_API_EXPOSE": "auth,iam"}


def _routes(mode: dict[str, str], cwd: Path) -> dict[str, str | None]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("TUVL_")}
    env.update(mode)
    env["TUVL_TOOLCHAIN"] = "1"
    done = subprocess.run(
        [sys.executable, "-c", PROBE], capture_output=True, text=True, env=env, cwd=cwd, check=False
    )
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    ("name", "mode"),
    [
        pytest.param("dev", DEV, marks=pytest.mark.requires_insight),
        ("dev_without_insight", DEV_WITHOUT_INSIGHT),
        ("production", PRODUCTION),
        ("production_iam", PRODUCTION_WITH_IAM),
    ],
)
def test_the_route_table_is_unchanged(name: str, mode: dict[str, str], tmp_path: Path) -> None:
    snapshot = SNAPSHOTS / f"routes_{name}.json"
    current = _routes(mode, tmp_path)
    if os.environ.get("UPDATE_SNAPSHOTS"):
        snapshot.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
    expected = json.loads(snapshot.read_text())
    assert set(current) == set(expected), (
        f"routes added: {sorted(set(current) - set(expected))}; "
        f"routes dropped: {sorted(set(expected) - set(current))}"
    )
    moved = {k: (expected[k], current[k]) for k in expected if expected[k] != current[k]}
    assert not moved, f"a different handler now answers: {moved}"


def test_a_production_server_that_exposes_iam_serves_no_setup_route(tmp_path: Path) -> None:
    current = _routes(PRODUCTION_WITH_IAM, tmp_path)
    assert "GET /auth/admin/users" in current
    assert not [route for route in current if route.endswith("/auth/bootstrap")]
