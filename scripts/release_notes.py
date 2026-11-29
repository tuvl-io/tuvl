#!/usr/bin/env python3
"""Print the CHANGELOG.md section of a release, for its GitHub release page.

scripts/release_notes.py v2.1.1 [--changelog CHANGELOG.md] [--repo tuvl-io/tuvl]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# a Markdown link target that is not already absolute
_RELATIVE_LINK = re.compile(r"\]\((?![a-z][a-z0-9+.-]*:|//)([^)\s]+)\)")


def section(changelog: str, version: str) -> str:
    """The text under ``## [version]``, up to the next release heading."""
    heading = re.compile(rf"^## \[{re.escape(version)}\].*$", re.M)
    found = heading.search(changelog)
    if not found:
        raise LookupError(f"CHANGELOG.md has no '## [{version}]' heading")
    rest = changelog[found.end() :]
    end = re.search(r"^## ", rest, re.M)
    body = rest[: end.start()] if end else rest
    body = re.sub(r"\n-{3,}\s*$", "", body.rstrip()).strip()
    if not body:
        raise LookupError(f"the '## [{version}]' section of CHANGELOG.md is empty")
    return body


def absolute_links(body: str, repo: str, tag: str) -> str:
    """A release page has no folder of its own, so relative links must point at the tagged files."""
    base = f"https://github.com/{repo}/blob/{tag}/"

    def rewrite(match: re.Match[str]) -> str:
        target = match.group(1)
        if target.startswith("#"):
            target = f"CHANGELOG.md{target}"
        return f"]({base}{target.removeprefix('./')})"

    return _RELATIVE_LINK.sub(rewrite, body)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="the release tag, e.g. v2.1.1")
    parser.add_argument("--changelog", type=Path, default=ROOT / "CHANGELOG.md")
    parser.add_argument("--repo", default="tuvl-io/tuvl")
    args = parser.parse_args(argv)
    try:
        body = section(args.changelog.read_text(encoding="utf-8"), args.tag.removeprefix("v"))
    except LookupError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(absolute_links(body, args.repo, args.tag))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
