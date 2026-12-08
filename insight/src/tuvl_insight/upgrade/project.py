"""What `tuvl upgrade project` reads from a project: its pinned engine, its documents, its files.

Everything here tolerates what an older tuvl accepted: a file that does not parse is skipped, never
an error, because the point is to say what has to change before the new engine loads it.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

import yaml
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

ENGINE_PACKAGES = ("tuvl", "tuvl-insight")
#: Folders never read: tool caches, environments and text from outside the project.
_SKIP_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", "idea"}
)

Status = Literal["applies", "not_applies", "unknown"]


def parse_version(text: str) -> Version:
    """``2.2.0b1``, ``2.2.0-beta.1`` and ``v2.2.0`` all parse; raises ``ValueError`` otherwise."""
    try:
        return Version(text.strip().removeprefix("v"))
    except InvalidVersion as exc:
        raise ValueError(f"{text!r} is not a version (for example 2.2.0b1)") from exc


@dataclass(frozen=True)
class Evidence:
    path: str
    line: int = 0
    text: str = ""

    def render(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{where}  {self.text}".rstrip()

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "line": self.line or None, "text": self.text}


@dataclass
class Finding:
    status: Status
    detail: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    #: exact commands a person runs (SQL, a generator), printed and never run
    commands: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Doc:
    """One YAML document of the project."""

    path: str  # relative, posix
    start: int  # the line the document starts on (1-based)
    text: str  # the document's own text
    data: dict[str, Any]

    @property
    def kind(self) -> str:
        return str(self.data.get("kind") or "")

    @property
    def name(self) -> str:
        meta = self.data.get("metadata")
        return str((meta or {}).get("name") or "") if isinstance(meta, dict) else ""

    @property
    def spec(self) -> dict[str, Any]:
        spec = self.data.get("spec")
        return spec if isinstance(spec, dict) else {}

    @property
    def top(self) -> str:
        return self.path.split("/", 1)[0] if "/" in self.path else ""

    def line_of(self, *needles: str) -> int:
        """The first line holding every needle in turn (the next needle searched from the last match)."""
        lines = self.text.splitlines()
        at = 0
        for needle in needles:
            for i in range(at, len(lines)):
                if needle in lines[i]:
                    at = i
                    break
            else:
                return self.start
        return self.start + at

    def evidence(self, *needles: str, text: str = "") -> Evidence:
        line = self.line_of(*needles)
        lines = self.text.splitlines()
        index = line - self.start
        shown = text or (lines[index].strip() if 0 <= index < len(lines) else "")
        return Evidence(self.path, line, shown[:160])


@dataclass(frozen=True)
class Pin:
    """One requirement on tuvl or tuvl-insight in pyproject.toml."""

    table: str  # where it sits: "project.dependencies", "dependency-groups.dev", ...
    raw: str
    requirement: Requirement
    line: int


def file_line(path: Path, pattern: re.Pattern[str]) -> Iterator[tuple[int, str]]:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return
    for number, line in enumerate(text.splitlines(), 1):
        if pattern.search(line):
            yield number, line.strip()


class Project:
    def __init__(self, root: Path, target: Version) -> None:
        self.root = root.resolve()
        self.target = target

    def rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    # ── files ────────────────────────────────────────────────────────────────────────────────

    def walk(self, *, hidden: bool = False) -> Iterator[Path]:
        """Every file of the project (not following symbolic links), without caches and environments."""
        stack = [self.root]
        while stack:
            here = stack.pop()
            try:
                entries = sorted(here.iterdir())
            except OSError:
                continue
            for entry in entries:
                if entry.name in _SKIP_DIRS or (entry.name.startswith(".") and not hidden):
                    continue
                if entry.is_dir() and not entry.is_symlink():
                    stack.append(entry)
                else:
                    yield entry

    @cached_property
    def docs(self) -> list[Doc]:
        out: list[Doc] = []
        for path in self.walk():
            if path.suffix not in (".yaml", ".yml") or path.is_symlink():
                continue
            try:
                text = path.read_text()
            except (OSError, UnicodeDecodeError):
                continue
            out.extend(_split_docs(self.rel(path), text))
        return out

    def kind(self, *kinds: str) -> list[Doc]:
        return [d for d in self.docs if d.kind in kinds]

    # ── the engine the project pins ──────────────────────────────────────────────────────────

    @cached_property
    def pyproject(self) -> dict[str, Any] | None:
        path = self.root / "pyproject.toml"
        try:
            return tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            return None

    @cached_property
    def pins(self) -> list[Pin]:
        data = self.pyproject
        if data is None:
            return []
        text = (self.root / "pyproject.toml").read_text()
        tables: list[tuple[str, list[Any]]] = []
        project = data.get("project") or {}
        tables.append(("project.dependencies", list(project.get("dependencies") or [])))
        for name, deps in (project.get("optional-dependencies") or {}).items():
            tables.append((f"project.optional-dependencies.{name}", list(deps or [])))
        for name, deps in (data.get("dependency-groups") or {}).items():
            tables.append((f"dependency-groups.{name}", list(deps or [])))
        out = []
        for table, deps in tables:
            for raw in deps:
                if not isinstance(raw, str):
                    continue
                try:
                    req = Requirement(raw)
                except InvalidRequirement:
                    continue
                if canonicalize_name(req.name) in ENGINE_PACKAGES:
                    out.append(Pin(table, raw, req, _line_in(text, f'"{raw}"')))
        return out

    @cached_property
    def locked(self) -> dict[str, str]:
        """``{package: version}`` for the engine packages in uv.lock."""
        try:
            data = tomllib.loads((self.root / "uv.lock").read_text())
        except (OSError, tomllib.TOMLDecodeError):
            return {}
        out: dict[str, str] = {}
        for package in data.get("package") or []:
            name = canonicalize_name(str(package.get("name") or ""))
            if name in ENGINE_PACKAGES and package.get("version"):
                out[name] = str(package["version"])
        return out

    @cached_property
    def current(self) -> tuple[Version | None, str]:
        """The engine the project runs today, and where that was read."""
        if "tuvl" in self.locked:
            try:
                return Version(self.locked["tuvl"]), "uv.lock"
            except InvalidVersion:
                pass
        for meta in sorted(self.root.glob(".venv/lib/python*/site-packages/tuvl-*.dist-info")):
            try:
                return Version(meta.name.removeprefix("tuvl-").removesuffix(".dist-info")), ".venv"
            except InvalidVersion:
                continue
        floors = []
        for pin in self.pins:
            for spec in pin.requirement.specifier:
                if spec.operator in (">=", "==", "~=", "==="):
                    try:
                        floors.append(Version(spec.version))
                    except InvalidVersion:
                        continue
        if floors:
            return max(floors), "pyproject.toml (lowest version it allows)"
        return None, ""

    # ── small readers ────────────────────────────────────────────────────────────────────────

    def yaml_file(self, rel: str) -> dict[str, Any] | None:
        try:
            data = yaml.safe_load((self.root / rel).read_text())
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None


def _line_in(text: str, needle: str) -> int:
    for number, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return number
    return 0


def _split_docs(rel: str, text: str) -> list[Doc]:
    """The documents of one YAML file, each with the line it starts on."""
    chunks: list[tuple[int, list[str]]] = [(1, [])]
    for number, line in enumerate(text.splitlines(), 1):
        if line.rstrip() == "---":
            chunks.append((number + 1, []))
        else:
            chunks[-1][1].append(line)
    out = []
    for start, lines in chunks:
        body = "\n".join(lines)
        try:
            data = yaml.safe_load(body)
        except yaml.YAMLError:
            continue
        if isinstance(data, dict) and data.get("kind"):
            out.append(Doc(rel, start, body, data))
    return out
