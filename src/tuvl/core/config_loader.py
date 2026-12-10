"""Central configuration loader.

Scans the project directory tree recursively for ``*.yaml`` files and
dispatches each file to the correct registry based on its ``kind`` field.

No directory-to-kind mapping is required — every resource file declares its
own ``kind``.  This removes the dependency on ``config.yaml``'s ``dirs:``
section for startup registration.

Supported kinds
---------------
- ``Artifact``             → :mod:`tuvl.core.artifacts.loader`
- ``ModelDefinition``      → :mod:`tuvl.core.models.loader`
- ``EmbeddingRegistry``    → :mod:`tuvl.core.models.embeddings_loader`
- ``EmbeddingConfig``      → :mod:`tuvl.core.models.embeddings_loader`
- ``CollectionRegistry``   → :mod:`tuvl.core.models.collections_loader`
- ``CollectionConfig``     → :mod:`tuvl.core.models.collections_loader`
- ``DataSource``           → :mod:`tuvl.core.datasources.loader`
- ``RedisConfig``          → :mod:`tuvl.core.datasources.loader`
- ``FederationProvider``   → :mod:`tuvl.core.auth.federation_loader`
- ``OIDCClient``           → :mod:`tuvl.core.oidc.clients`
- ``RoleSeed``             → :mod:`tuvl.core.auth.seed` (first-boot roles, applied once)
- ``EnvConfig``            → :mod:`tuvl.core.envconfig` (the project's environment variables)
- ``AgentModel``           → :mod:`tuvl.core.models.agent_models`
- ``Workflow``             → :mod:`tuvl.contract.registry` when it declares
  ``version: tuvl/v2``, else the 1.x :mod:`tuvl.core.api.manager`
- ``Test`` / ``TaskPlan``  → :mod:`tuvl.contract.registry` (2.0 only)

Skipped kinds (handled elsewhere)
----------------------------------
- ``ProjectConfig``   — read by :class:`tuvl.core.config.Settings`
- ``TelemetryConfig`` — read by the telemetry init logic
- ``test``            — LLM-as-a-Judge test cases, read by ``tuvl run tests``
"""

from __future__ import annotations

import copy
import os
import pathlib
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

import yaml

from tuvl.core.logger import logger

# Directories to skip when walking the project tree
_SCAN_EXCLUDE: frozenset[str] = frozenset(
    {
        ".tuvl",
        ".git",
        ".svn",
        "__pycache__",
        "node_modules",
        "site-packages",
        ".venv",
        "venv",
        "env",
        ".env",
        "dist",
        "build",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)

# Top-level folders that hold text from outside the project: `tuvl import idea` copies a brief into
# idea/ as it came. Nothing under them is a project document, whatever its `kind` says.
OUTSIDE_TEXT_DIRS: frozenset[str] = frozenset({"idea"})

# Top-level folders `tuvl ship` writes (the Dockerfile and the Helm chart, whose templates are not YAML).
# No image, archive or bundle holds them, and lint does not read them: neither does the engine.
SHIP_OUTPUT_DIRS: frozenset[str] = frozenset({"deploy"})

# Development-only kinds a production server never loads.
_DEV_KINDS: frozenset[str] = frozenset({"Test", "TaskPlan"})

# Kinds that are intentionally NOT handled by the central loader
SKIP_KINDS: frozenset[str] = frozenset(
    {"ProjectConfig", "TelemetryConfig", "SystemConfig", "test", "Idea", "IdeaIndex"}
)

# Processing order — earlier kinds must be registered before later ones
# (e.g. collections reference embeddings, workflows reference collections)
PROCESS_ORDER: list[str] = [
    "Artifact",
    "AgentModel",
    "ModelDefinition",
    "EmbeddingRegistry",
    "EmbeddingConfig",
    "CollectionRegistry",
    "CollectionConfig",
    "DataSource",
    "RedisConfig",
    "FederationProvider",
    "OIDCClient",
    "RoleSeed",
    "EnvConfig",
    "Storage",
    "Workflow",
    "Test",
    "TaskPlan",
]


#: The project's data directory: local stores live under it (``./data/storage`` unless a store's ``root``
#: says otherwise). Callers write there and an upload keeps its file name, so nothing under it is a
#: project document, whatever it is called.
DATA_DIR = "data"

#: The kinds an embedding host can override, by the group of ``bundle-manifest.json`` data points they are in.
OVERRIDE_GROUPS: dict[str, str] = {
    "DataSource": "datasources",
    "RedisConfig": "datasources",
    "Storage": "stores",
    "AgentModel": "models",
    "EmbeddingConfig": "models",
    "EmbeddingRegistry": "models",
}

# group -> metadata.name (an EmbeddingRegistry entry's name) -> spec keys that replace the document's own
_overrides: dict[str, dict[str, dict[str, Any]]] = {}


def install_overrides(resources: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> None:
    """Spec keys a host supplies at start, applied at every load until :func:`clear_overrides`.
    The caller has checked them (``PreparedBundle.start``)."""
    global _overrides
    _overrides = {
        group: {name: copy.deepcopy(dict(keys)) for name, keys in points.items()}
        for group, points in resources.items()
    }


def clear_overrides() -> None:
    global _overrides
    _overrides = {}


def _with(node: dict[str, Any], keys: dict[str, Any] | None) -> dict[str, Any]:
    return node if keys is None else {**node, **copy.deepcopy(keys)}


def overridden(
    kind: str,
    data: dict[str, Any],
    overrides: Mapping[str, Mapping[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """*data* with the keys of *overrides* (the installed ones by default) in place of its spec's own;
    a block is replaced whole."""
    points = (_overrides if overrides is None else overrides).get(OVERRIDE_GROUPS.get(kind, ""))
    spec = data.get("spec")
    if not points or not isinstance(spec, dict):
        return data
    if kind == "EmbeddingRegistry":
        entries = spec.get("embeddings")
        if not isinstance(entries, list):
            return data
        replaced = [
            _with(e, points.get(str(e.get("name") or ""))) if isinstance(e, dict) else e
            for e in entries
        ]
        return {**data, "spec": {**spec, "embeddings": replaced}}
    metadata = data.get("metadata")
    keys = points.get(str(metadata.get("name") or "")) if isinstance(metadata, dict) else None
    return data if keys is None else {**data, "spec": _with(spec, keys)}


def is_scanned(root: pathlib.Path, path: pathlib.Path) -> bool:
    """Whether :func:`walk_yaml_files` reads documents from the directory *path*."""
    try:
        parts = path.resolve().relative_to(root.resolve()).parts
    except ValueError:
        return False
    if parts[:1] == (DATA_DIR,):
        return False
    return not any(part in _SCAN_EXCLUDE or part.startswith(".") for part in parts)


def walk_yaml_files(root: pathlib.Path) -> Iterator[pathlib.Path]:
    """Yield every ``*.yaml`` path under *root*, skipping excluded dirs."""
    data_dir = pathlib.Path(root, DATA_DIR)
    for dirpath, dirnames, filenames in os.walk(root):
        # Prune excluded dirs in-place so os.walk does not descend into them
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _SCAN_EXCLUDE
            and not d.startswith(".")
            and pathlib.Path(dirpath, d) != data_dir
        )
        if pathlib.Path(dirpath) == pathlib.Path(root):
            dirnames[:] = [
                d for d in dirnames if d not in OUTSIDE_TEXT_DIRS and d not in SHIP_OUTPUT_DIRS
            ]
        for fname in sorted(filenames):
            if fname.endswith(".yaml") or fname.endswith(".yml"):
                yield pathlib.Path(dirpath) / fname


def _forget_model_tables(classes: Iterable[type]) -> None:
    """Drop previously loaded model tables and classes from SQLModel's metadata
    and class registry, so loading the project again in the same process
    (tests, ``tuvl init --sample`` then another command) redefines them cleanly."""
    from sqlalchemy import Table
    from sqlmodel import SQLModel

    registry = SQLModel._sa_registry
    for cls in list(classes):
        table = getattr(cls, "__table__", None)
        if isinstance(table, Table) and SQLModel.metadata.tables.get(table.key) is table:
            SQLModel.metadata.remove(table)
        registry._dispose_cls(cls)


class ProjectLoadError(RuntimeError):
    """A project file could not be read as YAML, and the caller asked not to go on without it."""


def load_all_configs(
    project_dir: pathlib.Path | str | None = None,
    *,
    include_dev_documents: bool = True,
    strict: bool = False,
) -> None:
    """Scan *project_dir* recursively and populate all registries by kind.

    Parameters
    ----------
    project_dir:
        Root directory to scan.  Defaults to ``settings.project_dir`` when
        ``None``.
    include_dev_documents:
        ``False`` skips ``Test`` and ``TaskPlan`` documents — a production
        server never needs them, even if one reaches the image.
    strict:
        A file that does not parse is logged and left out; with ``strict`` the load then raises
        :class:`ProjectLoadError` naming every such file. A production server asks for it: without the
        datasource, a model or a role seed it would come up as something else than what was deployed.
    """
    if project_dir is None:
        from tuvl.core.config import settings

        project_dir = settings.project_dir

    root = pathlib.Path(project_dir)
    if not root.exists():
        logger.warning("config.project_dir.missing", project_dir=str(root.resolve()))
        return

    # ── 1. Clear all registries ────────────────────────────────────────────
    from tuvl.core.artifacts.registry import ARTIFACT_REGISTRY
    from tuvl.core.auth.federation_loader import (
        FEDERATION_FAILED,
        FEDERATION_REGISTRY,
        FEDERATION_SOURCES,
    )
    from tuvl.core.auth.seed import ROLE_SEED_REGISTRY
    from tuvl.core.datasources.loader import (
        DATASOURCE_REGISTRY,
        _reset_primary_state,
    )
    from tuvl.core.envconfig import MANIFEST as ENV_MANIFEST
    from tuvl.core.models.agent_models import AGENT_MODEL_REGISTRY
    from tuvl.core.models.collections_loader import COLLECTION_REGISTRY
    from tuvl.core.models.embeddings_loader import EMBEDDING_REGISTRY
    from tuvl.core.models.loader import (
        MODEL_DATASOURCE_MAP,
        MODEL_REGISTRY,
        MODEL_RELATIONS,
        MODEL_VERSION_REGISTRY,
        SECURE_BY_MODEL,
        SECURE_FIELDS,
    )
    from tuvl.core.models.schemas import SCHEMA_REGISTRY
    from tuvl.core.oidc.clients import CLIENT_REGISTRY
    from tuvl.storage.spec import STORE_REGISTRY

    ARTIFACT_REGISTRY.clear()
    from tuvl.core.artifacts.db import forget_tenants

    forget_tenants()
    STORE_REGISTRY.clear()
    AGENT_MODEL_REGISTRY.clear()
    _forget_model_tables(MODEL_REGISTRY.values())
    MODEL_REGISTRY.clear()
    MODEL_VERSION_REGISTRY.clear()
    MODEL_DATASOURCE_MAP.clear()
    MODEL_RELATIONS.clear()
    SECURE_FIELDS.clear()
    SECURE_BY_MODEL.clear()
    SCHEMA_REGISTRY.clear()
    EMBEDDING_REGISTRY.clear()
    COLLECTION_REGISTRY.clear()
    DATASOURCE_REGISTRY.clear()
    _reset_primary_state()
    FEDERATION_REGISTRY.clear()
    FEDERATION_SOURCES.clear()
    FEDERATION_FAILED.clear()
    CLIENT_REGISTRY.clear()
    ROLE_SEED_REGISTRY.clear()
    ENV_MANIFEST.clear()

    from tuvl.contract import registry as contract_registry

    contract_registry.clear()

    # Prose artifacts (front-matter .md under artifacts/) load alongside the
    # YAML walk; structured artifacts dispatch by kind like every other doc.
    from tuvl.core.artifacts.loader import load_file_artifacts

    load_file_artifacts(root)

    # ── 2. Walk tree and parse all YAML files ──────────────────────────────
    by_kind: dict[str, list[tuple[dict[str, Any], str]]] = defaultdict(list)
    unknown_kinds: set[str] = set()
    unreadable: list[str] = []

    for yaml_path in walk_yaml_files(root):
        try:
            with open(yaml_path) as f:
                docs = [d for d in yaml.safe_load_all(f) if d is not None]
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            location = f" (line {mark.line + 1})" if mark else ""
            from tuvl.contract.registry import yaml_error_hint

            logger.error(
                "config.yaml.parse_error",
                file=yaml_path.name,
                location=location.strip(" ()") or None,
                error=str(exc),
                hint=yaml_error_hint(exc),
            )
            unreadable.append(f"{yaml_path.relative_to(root)}{location}")
            continue
        except OSError as exc:
            logger.error("config.yaml.read_error", file=str(yaml_path), error=str(exc))
            unreadable.append(str(yaml_path.relative_to(root)))
            continue

        for data in docs:
            if not isinstance(data, dict) or "kind" not in data:
                continue

            kind = data["kind"]
            if kind in SKIP_KINDS:
                continue

            if kind not in PROCESS_ORDER:
                unknown_kinds.add(kind)
                continue

            by_kind[kind].append((overridden(kind, data), yaml_path.name))

    if unknown_kinds:
        logger.debug("config.yaml.unhandled_kinds", kinds=sorted(unknown_kinds))
    if unreadable and strict:
        raise ProjectLoadError(
            "refusing to start — project file(s) that are not valid YAML: " + ", ".join(unreadable)
        )

    # ── 3. Dispatch in dependency order ───────────────────────────────────
    from tuvl.core.artifacts.loader import _register_artifact_from_dict
    from tuvl.core.auth.federation_loader import _register_federation_from_dict
    from tuvl.core.auth.seed import register_role_seed_from_dict
    from tuvl.core.datasources.loader import (
        _finalize_primary_ds,
        _register_datasource_from_dict,
    )
    from tuvl.core.envconfig import register_env_config_from_dict
    from tuvl.core.models.agent_models import _register_agent_model_from_dict
    from tuvl.core.models.collections_loader import _register_collection_from_dict
    from tuvl.core.models.embeddings_loader import _register_embedding_from_dict
    from tuvl.core.models.loader import _register_model_from_dict
    from tuvl.core.oidc.clients import register_client_from_dict
    from tuvl.storage.spec import register_store_from_dict

    _handlers: dict[str, Any] = {
        "Artifact": _register_artifact_from_dict,
        "AgentModel": _register_agent_model_from_dict,
        "ModelDefinition": _register_model_from_dict,
        "EmbeddingRegistry": _register_embedding_from_dict,
        "EmbeddingConfig": _register_embedding_from_dict,
        "CollectionRegistry": _register_collection_from_dict,
        "CollectionConfig": _register_collection_from_dict,
        "DataSource": _register_datasource_from_dict,
        "RedisConfig": _register_datasource_from_dict,
        "FederationProvider": _register_federation_from_dict,
        "OIDCClient": register_client_from_dict,
        "RoleSeed": register_role_seed_from_dict,
        "EnvConfig": register_env_config_from_dict,
        "Storage": register_store_from_dict,
        "Workflow": _register_workflow,
        "Test": contract_registry.register_document,
        # The task list is the coding agent's, checked by `tuvl lint spec` (P001–P005).
        "TaskPlan": lambda data, filename="<unknown>": None,
    }

    for kind in PROCESS_ORDER:
        entries = by_kind.get(kind, [])
        if not entries:
            continue
        if not include_dev_documents and kind in _DEV_KINDS:
            logger.info("config.dev_documents.skipped", kind=kind, count=len(entries))
            continue
        handler = _handlers[kind]
        for data, filename in entries:
            try:
                handler(data, filename)
            except Exception as exc:
                logger.error("config.register.failed", kind=kind, file=filename, error=str(exc))
                raise

    # Resolve PRIMARY_DS after all DataSource entries have been registered.
    _finalize_primary_ds()

    logger.info(
        "config.loaded",
        artifacts=len(ARTIFACT_REGISTRY),
        agent_models=len(AGENT_MODEL_REGISTRY),
        models=len(MODEL_REGISTRY),
        embeddings=len(EMBEDDING_REGISTRY),
        collections=len(COLLECTION_REGISTRY),
        datasources=len(DATASOURCE_REGISTRY),
        federation=len(FEDERATION_REGISTRY),
        role_seeds=len(ROLE_SEED_REGISTRY),
        env_variables=len(ENV_MANIFEST),
        storage=len(STORE_REGISTRY),
        workflows=len(contract_registry.WORKFLOWS),
        v2_tests=len(contract_registry.TESTS),
    )


def _register_workflow(data: dict[str, Any], filename: str) -> None:
    """Register a 2.0 ``Workflow``; a 1.x workflow is a load error with the
    migration hint."""
    from tuvl.contract import registry as contract_registry

    if contract_registry.is_v2(data):
        contract_registry.register_document(data, filename)
    else:
        contract_registry.reject_v1_workflow(data, filename)
