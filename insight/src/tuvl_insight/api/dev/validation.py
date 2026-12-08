"""Project checks: validate, draft validation, schemas, codegen and tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from tuvl.core.dev.project import project_dir
from tuvl_insight.api.dev.files import _area_path
from tuvl_insight.api.dev.jobs import project_check

router = APIRouter()

# ── checks ───────────────────────────────────────────────────────────────────


@router.post("/validate", summary="Validate the project (tuvl lint project --json)")
async def validate(request: Request) -> dict[str, Any]:
    result: dict[str, Any] = await project_check(request, "validate")
    return result


class DraftRequest(BaseModel):
    area: str = "workflows"
    name: str
    text: str


def _draft_copy(project: Path, target: Path, text: str, into: Path) -> Path:
    import shutil

    copy = into / project.name
    ignore = shutil.ignore_patterns(
        ".git", ".venv", "node_modules", "__pycache__", ".tuvl", "deploy"
    )
    shutil.copytree(project, copy, ignore=ignore)
    (copy / target).parent.mkdir(parents=True, exist_ok=True)
    (copy / target).write_text(text)
    return copy


@router.post(
    "/validate/draft",
    summary="Validate the project as if a file held this text (nothing is written)",
)
async def validate_draft(request: Request, draft: DraftRequest) -> dict[str, Any]:
    import tempfile

    from tuvl_insight.isolated import CheckError, run_check

    project = project_dir()
    target = _area_path(draft.area, draft.name).relative_to(project.resolve())
    with tempfile.TemporaryDirectory(prefix="tuvl-draft-") as tmp:
        copy = await asyncio.to_thread(_draft_copy, project, target, draft.text, Path(tmp))
        try:
            result: dict[str, Any] = await run_check(
                "validate",
                {"project": str(copy), "draft": True},
                is_disconnected=request.is_disconnected,
            )
        except CheckError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    return result


@router.get(
    "/schema/{kind}", summary="JSON Schema of a 2.0 document kind (or 'cli' for --json shapes)"
)
async def schema(kind: str) -> dict[str, Any]:
    from tuvl.contract.schema import DOCUMENT_MODELS, workflow_json_schema

    if kind == "cli":
        from tuvl_insight.cli.json_output import json_schemas

        return json_schemas()
    if kind == "Workflow":
        return workflow_json_schema()
    if kind in DOCUMENT_MODELS:
        return DOCUMENT_MODELS[kind].model_json_schema()
    raise HTTPException(404, f"unknown kind {kind!r}")


class CodegenRequest(BaseModel):
    write: bool = False


@router.post("/codegen", summary="tuvl generate code (dry run unless write)")
async def codegen(request: Request, body: CodegenRequest) -> dict[str, Any]:
    result: dict[str, Any] = await project_check(request, "codegen", write=body.write)
    return result


class TestRequest(BaseModel):
    __test__ = False

    only: str | None = None
    live: bool = False


@router.post("/tests/run", summary="tuvl run tests --json")
async def run_tests(request: Request, body: TestRequest) -> dict[str, Any]:
    result: dict[str, Any] = await project_check(request, "tests", only=body.only, live=body.live)
    return result
