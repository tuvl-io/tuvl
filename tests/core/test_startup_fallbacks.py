"""What a start used to pass over in silence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tuvl.core.config import Settings, settings


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("kind: ProjectConfig\nspec: {artifact_sources: [\n", "cannot be read"),
        ("kind: SomethingElse\n", "is not a ProjectConfig document"),
        ("- a list\n", "is not a ProjectConfig document"),
    ],
)
def test_a_config_yaml_that_cannot_be_used_is_reported(
    tmp_path: Path, text: str, said: str
) -> None:
    """Ignored with a warning, it took artifact_sources, dirs and vector_datasource with it."""
    (tmp_path / "config.yaml").write_text(text)
    assert said in (Settings(tuvl_project_dir=str(tmp_path)).project_config_error() or "")


def test_a_config_yaml_as_written_or_absent_is_fine(tmp_path: Path) -> None:
    assert Settings(tuvl_project_dir=str(tmp_path)).project_config_error() is None
    (tmp_path / "config.yaml").write_text("kind: ProjectConfig\nspec: {}\n")
    assert Settings(tuvl_project_dir=str(tmp_path)).project_config_error() is None


async def test_a_vector_datasource_that_does_not_exist_stops_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The vectors went to the primary database instead."""
    from tuvl.core.datasources import postgres

    async def nothing(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(postgres, "_build_engines", lambda: None)
    monkeypatch.setattr(postgres, "_engines_rw", {"main": object()})
    monkeypatch.setattr(postgres, "_PRIMARY_DS", "main")
    for name in ("check_connection", "ensure_schema", "ensure_iam_indexes", "ensure_indexes"):
        monkeypatch.setattr(postgres, name, nothing)
    monkeypatch.setattr("tuvl.core.models.model_version.apply_db_enabled_overrides", nothing)
    monkeypatch.setattr(postgres, "_tables_for_datasource", lambda ds: [])
    monkeypatch.setattr(type(settings), "vector_datasource", property(lambda self: "vectors"))
    with pytest.raises(postgres.PostgresStartupError, match="vector_datasource names 'vectors'"):
        await postgres.init_db()


@pytest.mark.parametrize(
    ("module", "function", "registry", "documents"),
    [
        (
            "tuvl.core.models.collections_loader",
            "_register_collection_from_dict",
            "COLLECTION_REGISTRY",
            [
                {
                    "kind": "CollectionConfig",
                    "metadata": {"name": "kb"},
                    "spec": {"embedding": "a"},
                },
                {
                    "kind": "CollectionRegistry",
                    "spec": {"collections": [{"name": "kb", "embedding": "b"}]},
                },
            ],
        ),
        (
            "tuvl.core.models.embeddings_loader",
            "_register_embedding_from_dict",
            "EMBEDDING_REGISTRY",
            [
                {
                    "kind": "EmbeddingConfig",
                    "metadata": {"name": "small"},
                    "spec": {"model": "openai/a"},
                },
                {
                    "kind": "EmbeddingRegistry",
                    "spec": {"embeddings": [{"name": "small", "model": "openai/b"}]},
                },
            ],
        ),
    ],
)
def test_a_collection_or_an_embedding_declared_twice_is_refused(
    monkeypatch: pytest.MonkeyPatch, module: str, function: str, registry: str, documents: list
) -> None:
    import importlib

    loaded = importlib.import_module(module)
    monkeypatch.setattr(loaded, registry, {})
    getattr(loaded, function)(documents[0], "first.yaml")
    with pytest.raises(ValueError, match=r"is declared twice \(again in second\.yaml\)"):
        getattr(loaded, function)(documents[1], "second.yaml")


def test_a_store_prefix_without_a_slash_is_pointed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """It is put in front of a key as text: ``uploads`` also reaches ``uploads-private/…``."""
    from structlog.testing import capture_logs

    from tuvl.storage import spec

    monkeypatch.setattr(spec, "STORE_REGISTRY", {})
    with capture_logs() as logs:
        for name, prefix in (("loose", "uploads"), ("tight", "uploads/")):
            document = {
                "kind": "Storage",
                "metadata": {"name": name},
                "spec": {"provider": "local", "prefix": prefix},
            }
            spec.register_store_from_dict(document)
    warned = [
        entry["store"] for entry in logs if entry["event"] == "storage.prefix.no_trailing_slash"
    ]
    assert warned == ["loose"]


async def test_only_the_reloader_of_tuvl_dev_is_stopped_when_the_database_cannot_be_reached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In dev mode the parent got SIGTERM whatever it was: make, a wrapper script, an IDE's runner."""
    import os

    from tuvl.core import app as app_module
    from tuvl.core.datasources.postgres import PostgresStartupError

    killed: list[int] = []

    class ExitError(Exception):
        pass

    def leave(code: int) -> None:
        raise ExitError

    async def nothing() -> None:
        return None

    monkeypatch.setattr(settings, "tuvl_dev_mode", True)
    monkeypatch.setattr(app_module, "close_db", nothing)
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(os, "_exit", leave)

    monkeypatch.delenv("TUVL_DEV_RELOADER", raising=False)
    with pytest.raises(ExitError):
        await app_module._database_unreachable(PostgresStartupError("down"))
    assert killed == []

    monkeypatch.setenv("TUVL_DEV_RELOADER", "1")
    with pytest.raises(ExitError):
        await app_module._database_unreachable(PostgresStartupError("down"))
    assert killed == [os.getppid()]
