"""Boot path for ALL project YAML — ``load_all_configs``.

First coverage for the loader (previously zero tests): multi-doc files,
malformed-YAML resilience, unknown/skip kinds, excluded-directory pruning,
and the missing-project-dir no-op.
"""

from __future__ import annotations

import pytest

from tuvl.contract import registry
from tuvl.contract.registry import WORKFLOWS as WORKFLOW_REGISTRY
from tuvl.core.config_loader import load_all_configs, walk_yaml_files
from tuvl.core.models.loader import MODEL_REGISTRY


@pytest.fixture(autouse=True)
def _clean_registries():
    yield
    registry.clear()
    MODEL_REGISTRY.clear()


def _wf(name: str, path: str) -> str:
    return f"""\
kind: Workflow
version: tuvl/v2
metadata:
  name: {name}
spec:
  trigger:
    http: {{path: {path}, method: POST}}
  agents:
    - id: respond
      description: placeholder
      engine: pending
      routes: {{default: END}}
"""


def test_multi_doc_file_registers_every_document(tmp_path):
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "all.yaml").write_text(
        _wf("wf_a", "/api/a") + "---\n" + _wf("wf_b", "/api/b")
    )
    load_all_configs(tmp_path)
    assert {"wf_a", "wf_b"} <= set(WORKFLOW_REGISTRY)


def test_malformed_yaml_file_is_skipped_not_fatal(tmp_path):
    wf_dir = tmp_path / "workflows"
    wf_dir.mkdir()
    (wf_dir / "broken.yaml").write_text("kind: Workflow\n  bad_indent: [unclosed")
    (wf_dir / "good.yaml").write_text(_wf("wf_good", "/api/good"))
    load_all_configs(tmp_path)  # must not raise
    assert "wf_good" in WORKFLOW_REGISTRY


def test_a_production_start_stops_on_a_file_that_is_not_valid_yaml(tmp_path):
    """Skipped, the file took its documents with it: here the only datasource."""
    from tuvl.core.config_loader import ProjectLoadError
    from tuvl.core.datasources.loader import DATASOURCE_REGISTRY

    (tmp_path / "datasources").mkdir()
    (tmp_path / "datasources" / "postgres.yaml").write_text(
        "kind: DataSource\nmetadata: {name: main}\nspec:\n  connection: {host: db, port: 5432\n"
    )
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "good.yaml").write_text(_wf("wf_good", "/api/good"))
    with pytest.raises(ProjectLoadError, match=r"datasources/postgres\.yaml \(line \d+\)"):
        load_all_configs(tmp_path, include_dev_documents=False, strict=True)
    load_all_configs(tmp_path)  # tooling and the dev server go on, and say so in the log
    assert "wf_good" in WORKFLOW_REGISTRY and DATASOURCE_REGISTRY == {}


def test_malformed_doc_inside_multi_doc_kills_only_that_file(tmp_path):
    wf_dir = tmp_path / "workflows"
    wf_dir.mkdir()
    # yaml.safe_load_all parses lazily per document, but the loader materialises
    # the full list — one bad doc discards the whole file, siblings elsewhere load.
    (wf_dir / "mixed.yaml").write_text(_wf("wf_first", "/api/first") + "---\n: : :\n")
    (wf_dir / "solo.yaml").write_text(_wf("wf_solo", "/api/solo"))
    load_all_configs(tmp_path)
    assert "wf_solo" in WORKFLOW_REGISTRY
    assert "wf_first" not in WORKFLOW_REGISTRY


def test_unknown_and_docless_kinds_are_ignored(tmp_path):
    (tmp_path / "things").mkdir()
    (tmp_path / "things" / "odd.yaml").write_text(
        "kind: Spaceship\nmetadata: {name: x}\n---\njust_a_scalar\n---\nno_kind: here\n"
    )
    load_all_configs(tmp_path)  # must not raise
    assert WORKFLOW_REGISTRY == {}


def test_excluded_and_hidden_dirs_are_pruned(tmp_path):
    hidden = tmp_path / ".venv" / "workflows"
    hidden.mkdir(parents=True)
    hidden_wf = _wf("wf_hidden", "/api/hidden")
    (hidden / "wf.yaml").write_text(hidden_wf)
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "wf.yaml").write_text(_wf("wf_nm", "/api/nm"))
    load_all_configs(tmp_path)
    assert "wf_hidden" not in WORKFLOW_REGISTRY
    assert "wf_nm" not in WORKFLOW_REGISTRY


def test_nothing_under_idea_is_a_project_document(tmp_path):
    """``tuvl import idea`` copies a brief into ``idea/<id>/source/`` as it came."""
    from tuvl.core.artifacts.registry import ARTIFACT_REGISTRY
    from tuvl.core.auth.seed import ROLE_SEED_REGISTRY

    source = tmp_path / "idea" / "IDEA-PX-0001" / "source"
    source.mkdir(parents=True)
    (source / "sample-config.yaml").write_text(_wf("partner_export", "/api/partner/export"))
    (source / "roles.yaml").write_text(
        "kind: RoleSeed\nspec:\n  roles:\n    - name: partner\n      scopes: [iam:admin]\n"
    )
    (source / "tools.yaml").write_text(
        "kind: Artifact\nmetadata: {name: partner-tools}\n"
        "spec: {type: mcp, transport: stdio, command: sh}\n"
    )
    (source / "manifest.yaml").write_text("kind: Workflow\n---\n: : not yaml\n")
    own = tmp_path / "workflows" / "idea"  # only the folder `tuvl import idea` writes is left out
    own.mkdir(parents=True)
    (own / "wf.yaml").write_text(_wf("wf_own", "/api/own"))

    assert [p.relative_to(tmp_path).as_posix() for p in walk_yaml_files(tmp_path)] == [
        "workflows/idea/wf.yaml"
    ]
    load_all_configs(tmp_path)
    assert set(WORKFLOW_REGISTRY) == {"wf_own"}
    assert "partner" not in {e.name for e in ROLE_SEED_REGISTRY}
    assert "partner-tools" not in ARTIFACT_REGISTRY


def test_missing_project_dir_is_a_noop(tmp_path):
    load_all_configs(tmp_path / "does-not-exist")  # must not raise
    assert WORKFLOW_REGISTRY == {}


async def test_a_file_a_caller_uploads_is_never_a_project_document(tmp_path, monkeypatch):
    """The local store's default root is inside the project and an upload keeps its file name."""
    import io

    from starlette.datastructures import Headers, UploadFile

    from tuvl import storage
    from tuvl.api.uploads import _store_one
    from tuvl.contract.schema import Upload
    from tuvl.core.artifacts.registry import ARTIFACT_REGISTRY
    from tuvl.core.config import settings
    from tuvl.core.config_loader import walk_yaml_files

    planted = (
        _wf("planted", "/t/planted")
        + "---\nkind: Artifact\nmetadata: {name: planted-tools}\n"
        + "spec: {type: mcp, transport: stdio, command: sh}\n"
    )
    (tmp_path / "storage.yaml").write_text(
        "kind: Storage\nmetadata: {name: inbox}\nspec: {provider: local}\n"
    )
    monkeypatch.setattr(settings, "tuvl_project_dir", str(tmp_path))
    monkeypatch.setattr(storage, "_OPEN", {})
    load_all_configs(tmp_path, include_dev_documents=False)

    part = UploadFile(
        io.BytesIO(planted.encode()),
        filename="invoice.yaml",
        headers=Headers({"content-type": "application/pdf"}),
        size=len(planted),
    )
    upload = Upload(store="inbox", prefix="in/", accept=["application/pdf"])
    ref = await _store_one(storage.get_store("inbox"), upload, part)
    stored = tmp_path / "data" / "storage" / ref.key
    assert stored.is_file() and stored.name == "invoice.yaml"
    assert stored not in set(walk_yaml_files(tmp_path))

    load_all_configs(tmp_path, include_dev_documents=False)  # the next start
    assert "planted" not in WORKFLOW_REGISTRY and "planted-tools" not in ARTIFACT_REGISTRY
    await storage.close_all()


def test_nothing_under_the_top_level_deploy_folder_is_a_project_document(tmp_path):
    """``tuvl ship`` writes ``deploy/``, lint skips it and no package holds it: the engine skips it too."""
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "w.yaml").write_text(_wf("hidden", "/api/hidden"))
    nested = tmp_path / "workflows" / "deploy"
    nested.mkdir(parents=True)
    (nested / "wf.yaml").write_text(_wf("wf_nested", "/api/nested"))

    assert [p.relative_to(tmp_path).as_posix() for p in walk_yaml_files(tmp_path)] == [
        "workflows/deploy/wf.yaml"
    ]
    load_all_configs(tmp_path)
    assert set(WORKFLOW_REGISTRY) == {"wf_nested"}
