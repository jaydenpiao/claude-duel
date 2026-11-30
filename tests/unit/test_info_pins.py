"""Pins for accepted INFO findings, so a change to the behavior is a deliberate one (security-qa 2026-11-26/28)."""

from __future__ import annotations

import math
from pathlib import Path

from claude_duel.adapters.providers.http import FULL_TIMEOUT_TOKENS, request_timeout
from claude_duel.app.duplicate import run_calls_for
from claude_duel.config import load_settings
from claude_duel.domain import duplicate as dp
from claude_duel.domain.modes import preset


def test_i21_2_duplicate_run_call_scaling_leaves_every_usd_cap_alone(tmp_path: Path) -> None:
    """I21-2: the run call cap scales to 2 x boards_max x match_max_calls; dollars are the bound that stays."""
    settings = load_settings(None, env={"DUEL_STORE_DIR": str(tmp_path)})
    scaled = run_calls_for(settings, dp.DuplicateRule(boards_min=34, boards_max=34, stop="none")).budget
    lim = settings.budget
    assert scaled.run_max_calls == 2 * 34 * lim.match_max_calls
    assert scaled.model_dump(exclude={"run_max_calls"}) == lim.model_dump(exclude={"run_max_calls"})


def test_i21_3_request_wait_scales_with_vendor_tokens_but_never_passes_the_ceiling() -> None:
    """I21-3: the same arena cap is more vendor tokens for Claude (ratio 0.63), so Claude may wait up to 1/0.63 =
    1.59x longer, always <= the configured timeout."""
    ratios = preset("ladder").arena_ratio
    cap, ceiling = FULL_TIMEOUT_TOKENS // 4, 300.0
    waits = {v: request_timeout(ceiling, math.ceil(cap / r)) for v, r in ratios.items()}
    assert waits["anthropic"] / waits["openai"] <= 1 / ratios["anthropic"] + 1e-3  # the token count is rounded up
    assert waits["anthropic"] > waits["openai"]
    big = {v: request_timeout(ceiling, math.ceil(FULL_TIMEOUT_TOKENS / r)) for v, r in ratios.items()}
    assert max(big.values()) == ceiling
