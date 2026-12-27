"""Serve a bundle's web UI from the engine, on the API's own origin.

Only the files the verified manifest lists under ``ui/`` are served; nothing else on disk is reachable. The UI is
the router's default, so every engine and workflow route wins, including the 405 of a route that takes another
method and the redirect to a path with or without its trailing slash.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Match
from starlette.types import ASGIApp, Receive, Scope, Send

from tuvl.bundle import ui
from tuvl.core.config import frame_ancestors, settings
from tuvl.core.logger import logger

# Fixed, not the host's mimetypes tables, which differ between machines.
_TYPES = {
    ".html": "text/html",
    ".htm": "text/html",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".map": "application/json",
    ".webmanifest": "application/manifest+json",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".xml": "application/xml",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".wasm": "application/wasm",
    ".pdf": "application/pdf",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}


class WebUI:
    """A UI file, the page for a path a browser opens, or else the engine's own answer."""

    def __init__(self, root: Path, files: Mapping[str, str], fallback: ASGIApp) -> None:
        self.root = root.resolve()
        self.files = {
            rel: sha
            for rel, sha in files.items()
            if not any(p.startswith(".") for p in rel.split("/"))
        }
        self.fallback = fallback
        # Built once from the validated setting; nothing in a request reaches these values.
        parents = frame_ancestors(settings.tuvl_ui_frame_ancestors)
        self.framing = (
            {"Content-Security-Policy": "frame-ancestors " + " ".join(parents)}
            if parents
            else {"Content-Security-Policy": "frame-ancestors 'none'", "X-Frame-Options": "DENY"}
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in ("GET", "HEAD"):
            await self.fallback(scope, receive, send)
            return
        request = Request(scope)
        rel = _route_path(scope).removeprefix("/")
        if rel in self.files:
            response = self.file(rel, request)
        elif rel.split("/", 1)[0] not in ui.RESERVED and _wants_html(
            request.headers.get("accept", "")
        ):
            response = self.file(ui.INDEX, request)
            response.headers["Vary"] = "Accept"
        else:
            await self.fallback(scope, receive, send)
            return
        await response(scope, receive, send)

    def page(self, request: Request) -> Response:
        return self.file(ui.INDEX, request)

    def file(self, rel: str, request: Request) -> Response:
        etag = f'"{self.files[rel]}"'
        headers = {
            "ETag": etag,
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
            **self.framing,
        }
        if _not_modified(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)
        path = (self.root / rel).resolve()
        if not path.is_relative_to(self.root):
            raise HTTPException(status_code=404)
        media = _TYPES.get(PurePosixPath(rel).suffix.lower(), "application/octet-stream")
        return FileResponse(path, headers=headers, media_type=media)


def mount_ui(app: FastAPI) -> WebUI | None:
    """Serve the bundle's web UI after every route, unless ``TUVL_SERVE_UI`` is off. Call it once every route is
    mounted: it warns about each UI file a route answers instead."""
    bundle = getattr(app.state, "bundle", None)
    if bundle is None or not settings.tuvl_serve_ui:
        return None
    existing: WebUI | None = getattr(app.state, "web_ui", None)
    if existing is not None:
        return existing
    root = bundle.ui_dir
    files = ui.from_manifest(bundle.manifest)
    if root is None or files is None:
        return None
    web_ui = WebUI(root, files, app.router.default)
    for rel in sorted(web_ui.files):
        if rel != ui.INDEX and _routed(app, "/" + rel):
            logger.warning(
                "ui.file.shadowed",
                file=f"{ui.PREFIX}/{rel}",
                hint="an engine or workflow route answers this path, so the file is never served",
            )
    app.router.default = web_ui
    app.state.web_ui = web_ui
    logger.info("ui.serving", files=len(web_ui.files))
    return web_ui


def _routed(app: FastAPI, path: str) -> bool:
    for candidate in (path, path + "/"):
        scope = {"type": "http", "method": "GET", "path": candidate, "root_path": "", "headers": []}
        if any(route.matches(scope)[0] is not Match.NONE for route in app.router.routes):
            return True
    return False


def _route_path(scope: Scope) -> str:
    path: str = scope["path"]
    root: str = scope.get("root_path", "")
    if root and path.startswith(root) and (len(path) == len(root) or path[len(root)] == "/"):
        return path[len(root) :]
    return path


def _wants_html(accept: str) -> bool:
    """Whether the request names ``text/html`` (a page a browser opens); ``*/*`` alone is not enough."""
    for item in accept.split(","):
        media, *params = (part.strip().lower() for part in item.split(";"))
        if media != "text/html":
            continue
        for param in params:
            name, _, value = param.partition("=")
            if name.strip() == "q":
                try:
                    return float(value) > 0
                except ValueError:
                    return False
        return True
    return False


def _not_modified(header: str | None, etag: str) -> bool:
    if not header:
        return False
    tags = [tag.strip() for tag in header.split(",")]
    return "*" in tags or etag in (tag.removeprefix("W/") for tag in tags)
