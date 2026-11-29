import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "release_notes", ROOT / "scripts" / "release_notes.py"
)
assert _spec and _spec.loader
release_notes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_notes)

CHANGELOG = """# Changelog

## [Unreleased]

## [2.1.10] — 2027-01-01

ten

## [2.1.1] — 2026-11-28

Summary.

### Fixed

- See [the docs](docs/cli.md), [below](#211) and [the site](https://tuvl.dev).

---

## [2.1.0-beta.1] — 2026-11-10

beta
"""


def test_section_is_that_release_only() -> None:
    body = release_notes.section(CHANGELOG, "2.1.1")
    assert body.startswith("Summary.") and body.endswith("(https://tuvl.dev).")
    assert "ten" not in body and "beta" not in body
    assert release_notes.section(CHANGELOG, "2.1.0-beta.1") == "beta"


@pytest.mark.parametrize("version", ["2.1.2", "Unreleased"])
def test_a_missing_or_empty_section_fails(version: str) -> None:
    with pytest.raises(LookupError):
        release_notes.section(CHANGELOG, version)


def test_relative_links_point_at_the_tag() -> None:
    body = release_notes.absolute_links(release_notes.section(CHANGELOG, "2.1.1"), "o/r", "v2.1.1")
    assert "](https://github.com/o/r/blob/v2.1.1/docs/cli.md)" in body
    assert "](https://github.com/o/r/blob/v2.1.1/CHANGELOG.md#211)" in body
    assert "](https://tuvl.dev)" in body


def test_exit_code_and_the_real_changelog(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert release_notes.main(["v2.1.1"]) == 0
    assert "### Security" in capsys.readouterr().out
    empty = tmp_path / "CHANGELOG.md"
    empty.write_text("# Changelog\n")
    assert release_notes.main(["v9.9.9", "--changelog", str(empty)]) == 1
