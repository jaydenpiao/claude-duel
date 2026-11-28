"""Changelog fragments (changes/): valid in the repo, and `fold` files each under its Unreleased section once."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("changelog", ROOT / "scripts" / "changelog.py")
assert _spec is not None
assert _spec.loader is not None
changelog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(changelog)

BASE = """# Changelog

## [Unreleased]

### Fixed
- old fix

## [0.1.0]
- first
"""


def test_repo_fragments_are_valid() -> None:
    assert changelog.problems(ROOT / "changes") == []


def test_fold_files_fragments_under_their_sections_in_order(tmp_path: Path) -> None:
    log, changes = tmp_path / "CHANGELOG.md", tmp_path / "changes"
    changes.mkdir()
    log.write_text(BASE)
    (changes / "README.md").write_text("not a fragment")
    (changes / "b-two.fixed.md").write_text("- second fix\n")
    (changes / "a-one.fixed.md").write_text("- first fix\n  continued\n")
    (changes / "sec.security.md").write_text("- a security note\n")
    assert changelog.fold(log, changes) == 3
    assert log.read_text() == (
        "# Changelog\n\n## [Unreleased]\n\n### Security\n- a security note\n"
        "### Fixed\n- first fix\n  continued\n- second fix\n- old fix\n\n## [0.1.0]\n- first\n"
    )
    assert [p.name for p in changes.iterdir()] == ["README.md"]
    assert changelog.fold(log, changes) == 0  # nothing left to fold


def test_bad_fragments_are_reported(tmp_path: Path) -> None:
    (tmp_path / "Bad.fixed.md").write_text("- x\n")
    (tmp_path / "ok.misc.md").write_text("- x\n")
    (tmp_path / "prose.fixed.md").write_text("not a bullet\n")
    assert len(changelog.problems(tmp_path)) == 3
