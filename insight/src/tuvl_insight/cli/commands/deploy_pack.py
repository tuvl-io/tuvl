"""Pack a project folder for ``tuvl deploy`` to a development sandbox (TUVL-FR-0001).

The folder goes up as it is, without ``tuvl ship``'s checks, as a reproducible ``tar.gz``: regular files only, sorted,
fixed times and owners, so the same folder gives the same bytes. What never goes up, whatever the options: files git
ignores, caches and environments, version-control folders, environment files and key files, symbolic links. A file with
a secret name that nothing ignores stops the command and is named, so nobody believes it was sent. The platform's
limits are checked here, before anything is uploaded.
"""

from __future__ import annotations

import fnmatch
import gzip
import hashlib
import io
import os
import re
import stat
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tuvl_insight import gitutil

EPOCH = 315532800  # 1980-01-01, as `tuvl ship --format archive` uses
MAX_DEPTH = 20
LIST_LIMIT = 10

# Ceilings for what a platform may ask of this machine: the archive is built in memory.
_CEILINGS = {
    "max_archive_bytes": 256 * 1024 * 1024,
    "max_unpacked_bytes": 2 * 1024 * 1024 * 1024,
    "max_files": 100_000,
    "max_path_bytes": 4096,
}

EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".cache",
        ".tuvl",
        "dist",
        "build",
    }
)
EXCLUDED_FILES = ("*.pyc",)
SECRET_NAMES = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*signing_key*",
    "id_ed25519*",
    "id_rsa*",
    "id_ecdsa*",
    "id_dsa*",
)
# Committed on purpose, and `tuvl init` writes one: left out like any environment file, but not a reason to stop.
ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template", ".env.dist"})


class PackError(Exception):
    """The folder cannot be sent. ``str()`` is the whole message, fit to print (already escaped)."""


@dataclass(frozen=True)
class Limits:
    max_archive_bytes: int
    max_unpacked_bytes: int
    max_files: int
    max_path_bytes: int

    @classmethod
    def from_platform(cls, answer: Any) -> Limits | None:
        """The limits the platform stated, or ``None`` when it did not state all four as positive whole numbers."""
        if not isinstance(answer, dict):
            return None
        values: dict[str, int] = {}
        for name, ceiling in _CEILINGS.items():
            value = answer.get(name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return None
            values[name] = min(value, ceiling)
        return cls(**values)


@dataclass(frozen=True)
class Packed:
    data: bytes
    sha256: str
    files: int
    unpacked_bytes: int
    links: tuple[str, ...] = ()
    left_out: int = 0
    not_regular: tuple[str, ...] = field(default=())


def show(text: object, limit: int = 255) -> str:
    """*text* made safe to print: control and format characters, and anything a terminal could act on, as escapes.

    Names that come back from the platform, and names of files in the folder, go through this."""
    out: list[str] = []
    for ch in str(text):
        if ch == "\\":
            out.append("\\\\")
        elif ch.isprintable():
            out.append(ch)
        elif ord(ch) < 0x100:
            out.append(f"\\x{ord(ch):02x}")
        elif ord(ch) < 0x10000:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(f"\\U{ord(ch):08x}")
        if len(out) > limit:
            return "".join(out[:limit]) + "..."
    return "".join(out)


def _listed(names: list[str]) -> str:
    shown = ", ".join(show(n) for n in names[:LIST_LIMIT])
    more = len(names) - LIST_LIMIT
    return shown + (f" and {more} more" if more > 0 else "")


def is_secret_name(name: str) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, pattern) for pattern in SECRET_NAMES)


# ---- .gitignore, for a folder git cannot answer for


@dataclass(frozen=True)
class _Rule:
    regex: re.Pattern[str]
    negate: bool
    dir_only: bool


def _translate(pattern: str) -> str:
    out: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i : i + 2] == "**":
                whole = i == 0 or pattern[i - 1] == "/"
                end = i + 2
                if whole and end < n and pattern[end] == "/":
                    out.append("(?:.*/)?")
                    i = end + 1
                    continue
                if whole and end == n:
                    out.append(".*")
                    i = end
                    continue
                out.append("[^/]*")
                i = end
                continue
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(r"\[")
                i += 1
                continue
            body = pattern[i + 1 : j]
            if body[:1] in ("!", "^"):
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            i = j + 1
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 2
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def _parse_ignore(text: str) -> list[_Rule]:
    rules: list[_Rule] = []
    for raw in text.splitlines():
        line = re.sub(r"(?<!\\)[ \t]+$", "", raw)
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        if negate:
            line = line[1:]
        dir_only = line.endswith("/")
        line = line.rstrip("/")
        if not line:
            continue
        anchored = "/" in line
        line = line.lstrip("/")
        body = _translate(line)
        try:
            regex = re.compile(f"^{body}$" if anchored else f"^(?:.*/)?{body}$")
        except re.error:
            continue
        rules.append(_Rule(regex, negate, dir_only))
    return rules


def _ignored(rel: str, is_dir: bool, layers: list[tuple[str, list[_Rule]]]) -> bool:
    """Whether the .gitignore files above *rel* ignore it: the last matching rule of the deepest file wins."""
    verdict = False
    for base, rules in layers:
        if base and not rel.startswith(base + "/"):
            continue
        inside = rel[len(base) + 1 :] if base else rel
        for rule in rules:
            if rule.dir_only and not is_dir:
                continue
            if rule.regex.match(inside):
                verdict = not rule.negate
    return verdict


def _walk(root: Path) -> Iterator[str]:
    """Every entry below *root* that is not pruned or ignored, as relative POSIX names; links are listed, never entered."""

    def visit(rel: str, layers: list[tuple[str, list[_Rule]]]) -> Iterator[str]:
        here = root / rel if rel else root
        mine = layers
        ignore_file = here / ".gitignore"
        try:
            if ignore_file.is_file() and not ignore_file.is_symlink():
                mine = [*layers, (rel, _parse_ignore(ignore_file.read_text(errors="replace")))]
            entries = sorted(os.scandir(here), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            name = f"{rel}/{entry.name}" if rel else entry.name
            is_link = entry.is_symlink()
            is_dir = not is_link and entry.is_dir(follow_symlinks=False)
            if (is_dir or is_link) and entry.name in EXCLUDED_DIRS:
                continue
            if _ignored(name, is_dir, mine):
                continue
            if is_dir:
                yield from visit(name, mine)
            else:
                yield name

    yield from visit("", [])


def _git_candidates(root: Path) -> list[str] | None:
    """What git says would be sent (tracked and untracked files that are not ignored), or ``None`` when git cannot say."""
    try:
        if not gitutil.available() or not gitutil.inside_work_tree(root):
            return None
        listed = gitutil.git(
            root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", timeout=120
        )
        ignored = gitutil.git(root, "ls-files", "-z", "--cached", "--ignored", "--exclude-standard")
    except ValueError:
        return None
    if listed is None or ignored is None or listed.returncode != 0 or ignored.returncode != 0:
        return None
    skip = {n for n in ignored.stdout.split("\0") if n}
    return sorted({n for n in listed.stdout.split("\0") if n and n not in skip})


# ---- packing


def _read(path: Path) -> bytes:
    """The bytes of a regular file, refusing a link swapped in since the folder was listed."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise PackError(
                f"{show(path.name)} is not a regular file any more; run the command again."
            )
        return handle.read()


def _under_link(root: Path, rel: str) -> bool:
    here = root
    for part in rel.split("/")[:-1]:
        here = here / part
        if here.is_symlink():
            return True
    return False


def _bad_name(rel: str, limits: Limits) -> bool:
    parts = rel.split("/")
    return (
        len(rel.encode("utf-8", "surrogateescape")) > limits.max_path_bytes
        or len(parts) > MAX_DEPTH
        or any(p in ("", ".", "..") for p in parts)
        or any(len(p.encode("utf-8", "surrogateescape")) > 255 for p in parts)
        or not rel.isprintable()
        or rel.startswith("/")
    )


def _size(n: int) -> str:
    if n >= 1 << 20:
        return f"{n / (1 << 20):,.1f} MB"
    return f"{n / 1024:,.0f} KB"


def _largest(sizes: list[tuple[str, int]]) -> str:
    """The folders that hold the most bytes, two levels deep, one per line."""
    totals: dict[str, list[int]] = {}
    for rel, size in sizes:
        parts = rel.split("/")[:-1]
        for depth in (1, 2):
            if len(parts) >= depth:
                entry = totals.setdefault("/".join(parts[:depth]), [0, 0])
                entry[0] += size
                entry[1] += 1
    top = sorted(totals.items(), key=lambda kv: (-kv[1][0], kv[0]))[:5]
    if not top:
        return ""
    lines = [f"  {_size(b):>10}  {n:>6} files  {show(name)}/" for name, (b, n) in top]
    return "\nThe largest folders:\n" + "\n".join(lines)


def pack(root: Path, limits: Limits) -> Packed:
    """Pack the folder, or raise :class:`PackError` saying what stops it. Nothing is written to disk."""
    root = root.resolve()
    names = _git_candidates(root)
    if names is None:
        names = sorted(_walk(root))
    keep: list[tuple[str, int, int]] = []
    links: list[str] = []
    other: list[str] = []
    secrets: list[str] = []
    bad: list[str] = []
    left_out = 0
    for rel in names:
        parts = rel.split("/")
        if any(p in EXCLUDED_DIRS for p in parts[:-1]) or any(
            fnmatch.fnmatchcase(parts[-1], p) for p in EXCLUDED_FILES
        ):
            left_out += 1
            continue
        try:
            info = os.lstat(root / rel)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or _under_link(root, rel):
            if parts[-1] in EXCLUDED_DIRS:
                left_out += 1
            else:
                links.append(rel)
            continue
        if not stat.S_ISREG(info.st_mode):
            if not stat.S_ISDIR(info.st_mode):
                other.append(rel)
            continue
        if is_secret_name(parts[-1]):
            if parts[-1].lower() in ENV_TEMPLATES:
                left_out += 1
            else:
                secrets.append(rel)
            continue
        if _bad_name(rel, limits):
            bad.append(rel)
            continue
        keep.append((rel, info.st_size, 0o755 if info.st_mode & 0o111 else 0o644))
    if secrets:
        raise PackError(
            "These files look like secrets and nothing ignores them, so they would have to go up, and no option "
            f"sends them: {_listed(secrets)}.\nNothing was deployed. Add them to .gitignore (or move them out of the "
            "folder), then run `tuvl deploy` again."
        )
    if bad:
        raise PackError(
            f"These names cannot be sent (more than {limits.max_path_bytes} bytes, more than {MAX_DEPTH} folders "
            f"deep, or with characters that are not printable): {_listed(bad)}.\nNothing was deployed. Rename or "
            "ignore them, then run `tuvl deploy` again."
        )
    if not keep:
        raise PackError("The folder has no files to send. Nothing was deployed.")
    sizes = [(rel, size) for rel, size, _ in keep]
    total = sum(size for _, size in sizes)
    if len(keep) > limits.max_files:
        raise PackError(
            f"The folder has {len(keep):,} files to send; the platform takes at most {limits.max_files:,}. "
            f"Nothing was deployed.{_largest(sizes)}"
        )
    if total > limits.max_unpacked_bytes:
        raise PackError(
            f"The folder is {_size(total)} unpacked; the platform takes at most {_size(limits.max_unpacked_bytes)}. "
            f"Nothing was deployed.{_largest(sizes)}"
        )
    biggest = max(sizes, key=lambda item: item[1])
    if biggest[1] > limits.max_archive_bytes:
        raise PackError(
            f"{show(biggest[0])} is {_size(biggest[1])}; the platform takes no file over "
            f"{_size(limits.max_archive_bytes)}. Nothing was deployed."
        )
    buf = io.BytesIO()
    counted = 0
    with (
        gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, filename="", compresslevel=9) as gz,
        tarfile.open(fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT) as tar,
    ):
        for rel, _, mode in keep:
            data = _read(root / rel)
            counted += len(data)
            member = tarfile.TarInfo(rel)
            member.size, member.mode, member.mtime = len(data), mode, EPOCH
            member.uid = member.gid = 0
            member.uname = member.gname = ""
            tar.addfile(member, io.BytesIO(data))
    blob = buf.getvalue()
    if counted > limits.max_unpacked_bytes:
        raise PackError(
            f"The folder grew to {_size(counted)} while it was packed; the platform takes at most "
            f"{_size(limits.max_unpacked_bytes)}. Nothing was deployed."
        )
    if len(blob) > limits.max_archive_bytes:
        raise PackError(
            f"The packed folder is {_size(len(blob))}; the platform takes at most "
            f"{_size(limits.max_archive_bytes)}. Nothing was deployed.{_largest(sizes)}"
        )
    return Packed(
        data=blob,
        sha256=hashlib.sha256(blob).hexdigest(),
        files=len(keep),
        unpacked_bytes=counted,
        links=tuple(links),
        left_out=left_out,
        not_regular=tuple(other),
    )
