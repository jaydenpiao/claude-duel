"""A half-run ladder step resumes when the rest of its basis fits ladder_max_usd: the step-start gate counts the
step's own spend once, not again on top of a full basis (run 4 control shards, 2026-11-28). No model calls."""

from __future__ import annotations

from pathlib import Path

import pytest

from claude_duel.adapters.store.ledger import FileSpendLedger
from claude_duel.app import ladder as ladder_mod
from claude_duel.app import ladder_config as lc
from claude_duel.app.ladder import play_ladder
from claude_duel.config import Settings
from claude_duel.observability import InMemoryMetrics

FAKE = Path(__file__).resolve().parents[2] / "examples" / "ladder-fake.toml"  # ladder_max_usd = 1.0


def _play(tmp_path: Path, prior_match: str, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    cfg = lc.load(FAKE, allow_premium=True)
    dry = ladder_mod.project(cfg)  # the real dry run passes; only the step gate sees the priced basis below
    monkeypatch.setattr(ladder_mod, "project", lambda c: dry)
    monkeypatch.setattr(ladder_mod, "basis_usd", lambda c, a, b: 0.6)
    FileSpendLedger(tmp_path / "ledger.jsonl").record(prior_match, "fake-1", 100, 0.5)  # spent before a crash
    return play_ladder(Settings(store_dir=tmp_path, sandbox="subprocess"), "lad-res", cfg, InMemoryMetrics())


def test_a_half_run_step_resumes_on_the_rest_of_its_basis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _play(tmp_path, "lad-res-s1-b1a", monkeypatch)  # step 1's own $0.50: $0.50 + ($0.60 - $0.50) <= $1.00
    assert state.steps


def test_other_ladder_spend_still_counts_in_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _play(tmp_path, "lad-res-s0-x", monkeypatch)  # not step 1's: $0.50 + $0.60 > $1.00
    assert state.capped
    assert not state.steps
