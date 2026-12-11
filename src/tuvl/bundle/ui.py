"""A project's web UI: which files of its folder travel, and how a bundle describes them.

``tuvl ship --format bundle`` carries the folder ``spec.ui.dir`` in ``config.yaml`` names under ``ui/``, and
``tuvl deploy`` uploads a UI folder; both pick the files with :func:`collect`, so the two cannot drift apart.
Nothing in the folder is built or run.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from tuvl.bundle import BundleError

#: Left out of a web UI at any depth: the dev proxy, tests, specs and caches.
SKIP_NAMES = frozenset({"serve.py", "tests", "specs", "__pycache__", "node_modules", "Thumbs.db"})
#: Where a bundle carries the UI, whatever the project's folder is called.
PREFIX = "ui"
INDEX = "index.html"
#: First path segments of the engine's own routes: no UI file may start with one, and an unknown path under one
#: is the engine's 404, never the page.
RESERVED = frozenset(
    {
        "admin",
        "api",
        "auth",
        "dev",
        "health",
        "insight",
        "mcp",
        "models",
        "oidc",
        "ready",
        "registry",
    }
)
_SNIFF_BYTES = 8192


def collect(root: Path) -> tuple[list[Path], list[str]]:
    """(files to send relative to *root*, names left out)."""
    files: list[Path] = []
    skipped: set[str] = set()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            skipped.add(rel.parts[0] if rel.parts[0].startswith(".") else "hidden files")
            continue
        if any(part in SKIP_NAMES for part in rel.parts):
            skipped.add(next(part for part in rel.parts if part in SKIP_NAMES))
            continue
        if path.is_symlink():
            skipped.add("links")
            continue
        if path.is_file():
            files.append(rel)
    return files, sorted(skipped)


@dataclass(frozen=True)
class Selection:
    """A web UI folder as a bundle carries it."""

    source: Path
    #: POSIX paths relative to *source*, sorted; each goes into the payload as ``ui/<path>``
    files: tuple[str, ...]
    skipped: tuple[str, ...]


def configured(project_dir: Path) -> str | None:
    """``spec.ui.dir`` of the project's ``config.yaml``, or ``None`` when it names no web UI."""
    path = project_dir / "config.yaml"
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise BundleError("bad_yaml", f"config.yaml: {exc}") from exc
    return _setting(data)


def _setting(data: Any) -> str | None:
    if not isinstance(data, dict) or data.get("kind") != "ProjectConfig":
        return None
    spec = data.get("spec")
    if not isinstance(spec, dict) or spec.get("ui") is None:
        return None
    value = spec["ui"].get("dir") if isinstance(spec["ui"], dict) else None
    if not isinstance(value, str) or not value.strip():
        raise BundleError(
            "bad_ui_dir", "spec.ui.dir must name the web UI folder, as in `ui: {dir: ui}`"
        )
    return value.strip()


def config_problems(project_dir: Path, data: Any) -> list[str]:
    """What is wrong with ``spec.ui.dir`` in a parsed ``config.yaml``, for ``tuvl validate``."""
    try:
        value = _setting(data)
        if value is not None:
            folder(project_dir, value)
    except BundleError as exc:
        return [exc.message]
    return []


def folder(project_dir: Path, value: str | Path, *, what: str = "spec.ui.dir") -> Path:
    """The folder *value* names, relative to the project; :class:`BundleError` unless it is a folder inside the
    project, reached without ``..`` or a link."""
    root = project_dir.resolve()
    raw = Path(value)
    if raw.is_absolute():
        for base in (project_dir.absolute(), root):
            if raw.is_relative_to(base):
                raw = raw.relative_to(base)
                break
        else:
            raise BundleError("ui_outside_project", f"{what} {str(value)!r} is outside the project")
    if not raw.parts or ".." in raw.parts:
        raise BundleError(
            "bad_ui_dir", f"{what} {str(value)!r}: name a folder inside the project, without '..'"
        )
    current = root
    for part in raw.parts:
        current = current / part
        if current.is_symlink():
            raise BundleError("symlink", f"{what} {str(value)!r} is reached through a link")
    if not current.is_dir():
        raise BundleError("ui_not_found", f"{what} {str(value)!r}: no such folder in the project")
    return current


def select(project_dir: Path, value: str | Path, *, what: str = "spec.ui.dir") -> Selection:
    """The web UI folder *value* names, as a bundle carries it; :class:`BundleError` when it has no
    ``index.html`` at its top or a file where the engine's own routes are."""
    source = folder(project_dir, value, what=what)
    found, skipped = collect(source)
    files = tuple(sorted(path.as_posix() for path in found))
    if INDEX not in files:
        raise BundleError("ui_no_index", f"{what} {str(value)!r} has no {INDEX} at its top")
    taken = sorted({f.split("/", 1)[0] for f in files if f.split("/", 1)[0].casefold() in RESERVED})
    if taken:
        raise BundleError(
            "ui_reserved_path",
            f"{what} {str(value)!r} holds {', '.join(taken)}: the engine answers "
            f"{', '.join('/' + t for t in taken)} itself; move those files",
        )
    return Selection(source=source, files=files, skipped=tuple(skipped))


def is_text(data: bytes) -> bool:
    """UTF-8 without a NUL byte early on; only text is scanned for credentials."""
    if b"\0" in data[:_SNIFF_BYTES]:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def manifest_entry(hashes: Mapping[str, str]) -> dict[str, Any]:
    """The manifest's ``ui`` entry for the payload files under ``ui/`` (*hashes*: payload path to sha256).

    ``sha256`` is over the lines ``"<path> <sha256>\\n"`` of those files, sorted by path."""
    paths = sorted(p for p in hashes if p.startswith(PREFIX + "/"))
    listing = "".join(f"{p} {hashes[p]}\n" for p in paths)
    return {
        "dir": PREFIX,
        "index": f"{PREFIX}/{INDEX}",
        "files": len(paths),
        "sha256": hashlib.sha256(listing.encode("utf-8")).hexdigest(),
    }


def from_manifest(manifest: Mapping[str, Any]) -> dict[str, str] | None:
    """The web UI files of a verified manifest (path inside ``ui/`` to sha256), or ``None`` without a ``ui`` entry;
    :class:`BundleError` when the entry does not describe the files under ``ui/``."""
    entry = manifest.get("ui")
    if entry is None:
        return None
    hashes = manifest.get("file_hashes")
    if not isinstance(entry, Mapping) or not isinstance(hashes, Mapping):
        raise BundleError("bad_manifest", "the manifest's ui entry is malformed")
    expected = manifest_entry(hashes)
    if expected["index"] not in hashes or any(entry.get(k) != v for k, v in expected.items()):
        raise BundleError(
            "bad_manifest", "the manifest's ui entry does not match the files under ui/"
        )
    return {p[len(PREFIX) + 1 :]: str(h) for p, h in hashes.items() if p.startswith(PREFIX + "/")}
