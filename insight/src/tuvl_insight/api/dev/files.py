"""Project files as text, project helpers and the project summary."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import PlainTextResponse

from tuvl.core.config import settings
from tuvl.core.dev.project import project_dir

router = APIRouter()

#: Project areas Insight edits as text: area → (directory, allowed suffixes).
TEXT_AREAS: dict[str, tuple[str, tuple[str, ...]]] = {
    "workflows": ("workflows", (".yaml", ".yml")),
    "models": ("models", (".yaml", ".yml")),
    "specs": ("specs", (".md", ".yaml")),
    "tests": ("tests", (".yaml", ".yml", ".json")),
    "artifacts": ("artifacts", (".md", ".yaml", ".yml", ".json")),
    "llms": ("llms", (".yaml", ".yml")),
    "datasources": ("datasources", (".yaml", ".yml")),
    "storage": ("storage", (".yaml", ".yml")),
}


def _area_path(area: str, name: str) -> Path:
    if area not in TEXT_AREAS:
        raise HTTPException(400, f"unknown area {area!r} — one of {sorted(TEXT_AREAS)}")
    directory, suffixes = TEXT_AREAS[area]
    base = (
        settings.dir_for(directory)
        if area != "specs" and area != "tests"
        else project_dir() / directory
    ).resolve()
    target = (base / name).resolve()
    if not target.is_relative_to(base) or name.startswith(".") or "\\" in name:
        raise HTTPException(400, "invalid file name")
    if target.suffix not in suffixes:
        raise HTTPException(400, f"{area} files end with {', '.join(suffixes)}")
    return target


@router.get(
    "/project/summary", summary="What the project holds: workflows, models, specs, tests, lock"
)
async def project_summary() -> dict[str, Any]:
    from tuvl.contract.registry import TESTS, WORKFLOWS
    from tuvl.core.models.loader import MODEL_REGISTRY

    # the registries are read here, on the loop; the files and the per-workflow checks in a thread
    return await asyncio.to_thread(
        _project_summary, project_dir(), dict(WORKFLOWS), sorted(MODEL_REGISTRY), sorted(TESTS)
    )


def _project_summary(
    project: Path, workflows: dict[str, Any], models: list[str], tests: list[str]
) -> dict[str, Any]:
    from tuvl.runtime.host import unavailable_reasons
    from tuvl_insight import lock
    from tuvl_insight.spec import load_specs

    specs = []
    for spec in load_specs(project):
        tasks = project / Path(spec.path).with_suffix("").with_suffix(".tasks.yaml")
        specs.append({"path": spec.path, "name": spec.name, "has_plan": tasks.is_file()})
    return {
        "project": project.name,
        "workflows": [
            {
                "name": name,
                "description": doc.metadata.description,
                "agents": len(doc.spec.agents),
                "pending": sum(1 for a in doc.spec.agents if a.engine == "pending"),
                "unavailable": unavailable_reasons(doc) if doc.enabled else [],
            }
            for name, doc in sorted(workflows.items())
        ],
        "models": models,
        "specs": specs,
        "tests": tests,
        "lock": (project / lock.LOCK_FILE).is_file(),
    }


@router.get("/text/{area}", summary="Files in a project area")
async def list_text(area: str) -> list[str]:
    if area not in TEXT_AREAS:
        raise HTTPException(400, f"unknown area {area!r}")
    base = _area_path(area, "x" + TEXT_AREAS[area][1][0]).parent
    if not base.is_dir():
        return []
    suffixes = TEXT_AREAS[area][1]
    return sorted(
        str(p.relative_to(base))
        for p in base.rglob("*")
        if p.is_file()
        and p.suffix in suffixes
        and not any(part.startswith((".", "_")) for part in p.relative_to(base).parts)
    )


@router.get("/text/{area}/{name:path}", response_class=PlainTextResponse, summary="A file's text")
async def read_text(area: str, name: str) -> str:
    path = _area_path(area, name)
    if not path.is_file():
        raise HTTPException(404, f"{area}/{name} not found")
    return path.read_text()


@router.put(
    "/text/{area}/{name:path}",
    summary="Write a file's text (YAML must parse; a Storage file must be a store the engine can load)",
)
async def write_text(
    area: str, name: str, text: str = Body(..., media_type="text/plain")
) -> dict[str, Any]:
    path = _area_path(area, name)
    if path.suffix in (".yaml", ".yml"):
        try:
            list(yaml.safe_load_all(text))
        except yaml.YAMLError as exc:
            raise HTTPException(422, f"YAML parse error: {exc}") from exc
    if area == "storage":
        _refuse_unloadable_store(text)
    if area == "specs":
        _refuse_new_approval(path, text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return {"saved": str(path.relative_to(project_dir()))}


def _refuse_unloadable_store(text: str) -> None:
    """The engine does not start with a store it cannot load, so the file is refused as a YAML error is."""
    from tuvl.storage import ConfigError, parse_store

    try:
        data = yaml.safe_load(text)
        parse_store(data if isinstance(data, dict) else {})
    except (yaml.YAMLError, ConfigError) as exc:
        raise HTTPException(422, str(exc)) from exc


def _refuse_new_approval(path: Path, text: str) -> None:
    """An approval is written by the approve step only: the text may keep it or drop it, not add or change it."""
    from tuvl_insight.spec import lifecycle

    def approval(source: str) -> dict[str, Any]:
        try:
            front, _ = lifecycle.split_front(source)
        except lifecycle.LifecycleError:
            return {}
        return {k: front[k] for k in lifecycle.APPROVAL_FIELDS if k in front}

    before = approval(path.read_text()) if path.is_file() else {}
    after = approval(text)
    added = after.get("status") == "approved" and before.get("status") != "approved"
    changed = [k for k, v in after.items() if k != "status" and before.get(k) != v]
    if added or changed:
        raise HTTPException(
            422,
            "A spec is approved with Approve (or `tuvl approve spec` in a terminal), not by editing "
            "status, approved_by, approved_at or approved_hash.",
        )


@router.delete("/text/{area}/{name:path}", summary="Delete a file")
async def delete_text(area: str, name: str) -> dict[str, str]:
    path = _area_path(area, name)
    if not path.is_file():
        raise HTTPException(404, f"{area}/{name} not found")
    path.unlink()
    return {"deleted": str(path.relative_to(project_dir()))}
