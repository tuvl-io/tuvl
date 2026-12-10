"""The schedules a bundle lists in its manifest: ``runtime_summary.schedules``."""

from __future__ import annotations

import textwrap
from pathlib import Path
from types import MappingProxyType

import pytest

from tests.bundle import runtime_project, vector
from tuvl.bundle import BundleError, BundleRuntime, collector, crypto, packer
from tuvl.bundle.runtime import PreparedBundle

WORKFLOWS = {
    "a_minutely.yaml": """\
        kind: Workflow
        version: tuvl/v2
        metadata: { name: a_minutely }
        spec:
          trigger: { schedule: "* * * * *", tenants: [acme, globex] }
        """,
    "paused.yaml": """\
        kind: Workflow
        version: tuvl/v2
        metadata: { name: paused }
        spec:
          trigger: { schedule: { cron: "0 * * * *", enabled: false } }
        """,
    "switched_off.yaml": """\
        kind: Workflow
        version: tuvl/v2
        enabled: false
        metadata: { name: switched_off }
        spec:
          trigger: { schedule: "0 * * * *" }
        """,
    "on_request.yaml": """\
        kind: Workflow
        version: tuvl/v2
        metadata: { name: on_request }
        spec:
          trigger: { http: { path: /x } }
        """,
}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = vector.write_project(tmp_path / "refund_flow")
    for name, text in WORKFLOWS.items():
        (root / "workflows" / name).write_text(textwrap.dedent(text))
    return root


def test_every_schedule_that_fires_is_listed_by_workflow(project: Path) -> None:
    expected = [
        {
            "workflow": "a_minutely",
            "cron": "* * * * *",
            "timezone": None,
            "tenants": ["acme", "globex"],
        },
        {
            "workflow": "refund_flow",
            "cron": "0 6 * * *",
            "timezone": "Europe/Berlin",
            "tenants": [],
        },
    ]
    assert collector.collect(project).schedules == expected
    manifest = vector.build(project).manifest
    assert manifest["runtime_summary"]["schedules"] == expected
    assert manifest["manifest_version"] == "1"


def test_an_unknown_zone_stops_the_bundle_and_names_the_workflow(project: Path) -> None:
    path = project / "workflows" / "refund_flow.yaml"
    path.write_text(path.read_text().replace("Europe/Berlin", "Europe/Berln"))
    with pytest.raises(BundleError) as err:
        collector.collect(project)
    assert err.value.code == "bad_schedule"
    assert err.value.message.startswith("workflows/refund_flow.yaml: workflow refund_flow: ")
    assert "unknown time zone 'Europe/Berln'" in err.value.message


def test_a_prepared_bundle_returns_its_schedules(tmp_path: Path) -> None:
    root = runtime_project.write(tmp_path / "src")
    path = root / "workflows" / "screen.yaml"
    text = path.read_text()
    line = "\n    input: { name: str, ssn: str }\n"
    assert text.count(line) == 1
    path.write_text(
        text.replace(
            line,
            line
            + '    schedule: { cron: "0 9 * * *", timezone: Asia/Riyadh, input: { name: n, ssn: s } }\n',
        )
    )
    packed = packer.pack(
        collector.collect(root),
        project=collector.project_info(root),
        tuvl_version="2.1.1",
        extras=[],
        sign_key=vector.SIGN_SEED,
        encrypt_to=None,
    )
    bundle_file = tmp_path / "screening.tuvlpkg"
    bundle_file.write_bytes(packed.data)
    prepared = BundleRuntime.prepare(
        bundle_file, verify_key=crypto.sign_public(vector.SIGN_SEED), decrypt_key=None
    )
    try:
        assert prepared.schedules == [
            {"workflow": "screen", "cron": "0 9 * * *", "timezone": "Asia/Riyadh", "tenants": []}
        ]
    finally:
        prepared.cleanup()


def test_a_bundle_without_the_key_lists_no_schedules() -> None:
    older = PreparedBundle(
        envelope={},
        manifest=MappingProxyType({"manifest_version": "1", "runtime_summary": {"workflows": []}}),
        content_sha256="",
        extract_dir=Path("."),
        documents=(),
        workflows={},
        _registry={},
        _imports=None,
        _owned=False,
    )
    assert older.schedules == []
