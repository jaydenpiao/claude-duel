"""Changelog fragments: each PR adds ``changes/<slug>.<section>.md`` (one or more ``- `` bullets) instead of editing
CHANGELOG.md, so parallel PRs never conflict on it. ``fold`` moves every fragment under its section of
``## [Unreleased]`` (run in the release bump PR, see .agents/skills/cut-release); ``check`` validates the fragments.

    python scripts/changelog.py check
    python scripts/changelog.py fold
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECTIONS = ("Security", "Added", "Changed", "Deprecated", "Removed", "Fixed")  # Keep a Changelog order
NAME = re.compile(r"^[a-z0-9][a-z0-9-]*\.(security|added|changed|deprecated|removed|fixed)\.md$")


def fragments(changes: Path) -> list[Path]:
    return sorted(p for p in changes.glob("*.md") if p.name != "README.md")


def problems(changes: Path) -> list[str]:
    if changes.is_symlink():  # S21-2: a symlinked changes/ dir would otherwise be followed and folded
        return ["changes/: must be a regular directory (no symlinks)"]
    bad = []
    base = changes.resolve() if changes.exists() else changes
    for p in fragments(changes):
        if p.is_symlink() or not p.is_file():  # S20-1: never follow a link out of changes/ into the fold
            bad.append(f"{p.name}: must be a regular file (no symlinks)")
            continue
        try:
            p.resolve().relative_to(base)
        except ValueError:
            bad.append(f"{p.name}: must resolve under the changes directory")
            continue
        if not NAME.match(p.name):
            bad.append(f"{p.name}: name must be <slug>.<section>.md, section one of {[s.lower() for s in SECTIONS]}")
            continue
        lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not lines or not all(ln.startswith(("- ", "  ")) for ln in lines):
            bad.append(f"{p.name}: every line must be a '- ' bullet (or an indented continuation)")
    return bad


def fold(changelog: Path, changes: Path) -> int:
    """Insert every fragment's bullets at the top of its Unreleased section (created in Keep a Changelog order),
    delete the fragments, and return how many were folded."""
    if bad := problems(changes):
        raise SystemExit("\n".join(bad))
    text = changelog.read_text(encoding="utf-8")
    head, rest = text.split("## [Unreleased]\n", 1)
    unreleased, sep, older = rest.partition("\n## [")
    preamble: list[str] = []
    blocks: dict[str, list[str]] = {}
    current = ""
    for line in unreleased.strip("\n").splitlines():
        if line.startswith("### "):
            current = line[4:].strip()
            blocks.setdefault(current, [])
        elif current:
            blocks[current].append(line)
        elif line.strip():
            preamble.append(line)  # keep prose between ## [Unreleased] and the first ### (do not drop it)
    done = fragments(changes)
    for p in reversed(done):  # reversed + insert at 0 keeps fragment order (sorted by name) at the section top
        section = SECTIONS[[s.lower() for s in SECTIONS].index(p.name.split(".")[-2])]
        body = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        blocks[section] = body + blocks.get(section, [])
    order = [s for s in SECTIONS if s in blocks] + [s for s in blocks if s not in SECTIONS]
    out = "\n\n".join(f"### {s}\n" + "\n".join(ln for ln in blocks[s] if ln.strip()) for s in order)
    pre = ("\n".join(preamble) + "\n\n") if preamble else ""
    text = f"{head}## [Unreleased]\n\n{pre}{out}\n"
    changelog.write_text(f"{text}{sep}{older}" if sep else text, encoding="utf-8")
    for p in done:
        p.unlink()
    return len(done)


def main(argv: list[str]) -> int:
    changes, changelog = ROOT / "changes", ROOT / "CHANGELOG.md"
    if changes.is_symlink() or (changes.exists() and changes.resolve() != ROOT.resolve() / "changes"):
        print("changes/: must be the repository's changes directory (no symlinks)")
        return 1
    if argv[1:] == ["check"]:
        bad = problems(changes)
        print("\n".join(bad) or "changes ok")
        return 1 if bad else 0
    if argv[1:] == ["fold"]:
        print(f"folded {fold(changelog, changes)} fragments into CHANGELOG.md")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
