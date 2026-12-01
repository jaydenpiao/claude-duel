"""Changelog fragments (changes/): valid in the repo, and `fold` files each under its Unreleased section once."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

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
    assert log.read_text(encoding="utf-8") == (
        "# Changelog\n\n## [Unreleased]\n\n### Security\n- a security note\n\n"
        "### Fixed\n- first fix\n  continued\n- second fix\n- old fix\n\n## [0.1.0]\n- first\n"
    )
    assert [p.name for p in changes.iterdir()] == ["README.md"]
    assert changelog.fold(log, changes) == 0  # nothing left to fold


def test_bad_fragments_are_reported(tmp_path: Path) -> None:
    (tmp_path / "Bad.fixed.md").write_text("- x\n")
    (tmp_path / "ok.misc.md").write_text("- x\n")
    (tmp_path / "prose.fixed.md").write_text("not a bullet\n")
    assert len(changelog.problems(tmp_path)) == 3


def test_a_symlinked_or_non_regular_fragment_is_rejected_and_never_folded(tmp_path: Path) -> None:
    """S20-1: a fragment that links outside changes/ must not be inlined into CHANGELOG.md."""
    secret = tmp_path / "outside.txt"
    secret.write_text("- leaked\n")
    changes = tmp_path / "changes"
    changes.mkdir()
    (changes / "z.security.md").symlink_to(secret)
    (changes / "d.fixed.md").mkdir()
    bad = changelog.problems(changes)
    assert any(b.startswith("z.security.md:") and "symlink" in b for b in bad)
    assert any(b.startswith("d.fixed.md:") for b in bad)
    log = tmp_path / "CHANGELOG.md"
    log.write_text(BASE)
    with pytest.raises(SystemExit):
        changelog.fold(log, changes)
    assert "leaked" not in log.read_text()
    assert (changes / "z.security.md").is_symlink()  # nothing was unlinked either


def test_a_symlinked_changes_dir_is_rejected_and_never_folded(tmp_path: Path) -> None:
    """S21-2: if changes/ itself is a symlink, fold must not inline or unlink files outside the repo."""
    outside = tmp_path / "ext"
    outside.mkdir()
    secret = outside / "o.fixed.md"
    secret.write_text("- from outside\n")
    changes = tmp_path / "changes"
    changes.symlink_to(outside)
    log = tmp_path / "CHANGELOG.md"
    log.write_text(BASE)
    bad = changelog.problems(changes)
    assert any(b.startswith("changes/") and "symlink" in b for b in bad)
    with pytest.raises(SystemExit):
        changelog.fold(log, changes)
    assert "from outside" not in log.read_text()
    assert secret.read_text() == "- from outside\n"
    assert changes.is_symlink()


def test_fold_keeps_preamble_and_blank_lines_between_headings(tmp_path: Path) -> None:
    """A blank line stays before each ### heading (Keep a Changelog), and prose under Unreleased is not dropped."""
    log, changes = tmp_path / "CHANGELOG.md", tmp_path / "changes"
    changes.mkdir()
    log.write_text(
        "# Changelog\n\n## [Unreleased]\n\nA note above the headings.\n\n### Fixed\n- old fix\n\n## [0.1.0]\n- first\n",
        encoding="utf-8",
    )
    (changes / "README.md").write_text("not a fragment")
    (changes / "a-one.added.md").write_text("- a new thing\n")
    assert changelog.fold(log, changes) == 1
    text = log.read_text(encoding="utf-8")
    assert "A note above the headings.\n\n### Added\n- a new thing\n\n### Fixed\n- old fix\n" in text
    assert "\n\n### " in text
