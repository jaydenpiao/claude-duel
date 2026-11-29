"""Per-request provider timeout: one rule for every model, scaled by the reply's output cap."""

from __future__ import annotations

import math
import tomllib
from pathlib import Path

import pytest

from claude_duel.adapters.providers.http import FULL_TIMEOUT_TOKENS, MIN_REQUEST_TIMEOUT_S, request_timeout
from claude_duel.domain.modes import preset

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def test_scaled_floored_and_capped() -> None:
    assert request_timeout(300.0, FULL_TIMEOUT_TOKENS) == 300.0
    assert request_timeout(300.0, FULL_TIMEOUT_TOKENS // 2) == 150.0
    assert request_timeout(300.0, 100) == MIN_REQUEST_TIMEOUT_S
    assert request_timeout(300.0, 10 * FULL_TIMEOUT_TOKENS) == 300.0
    assert request_timeout(30.0, 100) == 30.0  # never above the configured timeout


def test_ladder_preset_stakes_leave_room_for_reasoning() -> None:
    ledger = preset("ladder").ledger
    assert (ledger.min_alloc, ledger.attack_tokens, ledger.min_try_units) == (15_000, 45_000, 15_000)


@pytest.mark.parametrize("plan", ["ladder-final", "ladder-pilot", "ladder-pilot-self", "ladder-control-200"])
def test_full_timeout_tokens_covers_the_largest_reply_in_the_ladder_plans(plan: str) -> None:
    # the configured timeout is the wait for the largest single reply: a full build, or a full attack cap sent to the
    # vendor with the most tokens per arena unit; a bigger cap must be a deliberate timeout change too
    caps = tomllib.loads((EXAMPLES / f"{plan}.toml").read_text())["caps"]
    rules = preset("ladder")
    biggest = max(caps["build"], math.ceil(caps["attack"] / min(rules.arena_ratio.values())))
    assert biggest <= FULL_TIMEOUT_TOKENS
    assert biggest > FULL_TIMEOUT_TOKENS * 0.9  # and not far below it, so the wait stays scaled to real replies
