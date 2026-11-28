"""OpenAI prompt-cache reads and writes are priced at their own rates, and the worst case assumes a 1.25x write
(integrations-2026-11-27 #1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from claude_duel.adapters.providers.openai import _parse_chat, _parse_responses
from claude_duel.adapters.store.ledger import FileSpendLedger
from claude_duel.app.budget import (
    CACHE_WRITE_MULT,
    DEFAULT_PRICES,
    REQUEST_FRAMING_TOKENS,
    BudgetLimits,
    CostBudget,
)
from claude_duel.app.estimate import agent_usd
from claude_duel.domain.models import Rules
from claude_duel.ports import Completion, CompletionRequest

REQ = CompletionRequest(system="s" * 100, prompt="p" * 900, purpose="build", max_tokens=1000)
IN = 1000 + REQUEST_FRAMING_TOKENS


def _budget(path: Path) -> CostBudget:
    return CostBudget(BudgetLimits(), FileSpendLedger(path), DEFAULT_PRICES)


def test_responses_usage_reports_cache_reads_and_writes() -> None:
    data = {
        "status": "completed",
        "output": [],
        "usage": {
            "input_tokens": 1000,
            "output_tokens": 10,
            "input_tokens_details": {"cached_tokens": 200, "cache_write_tokens": 300},
        },
    }
    c = _parse_responses(data)
    assert (c.input_tokens, c.cached_input_tokens, c.cache_write_tokens) == (1000, 200, 300)


def test_chat_usage_reports_cache_reads_and_missing_details_are_zero() -> None:
    msg = {"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}]}
    c = _parse_chat({**msg, "usage": {"prompt_tokens": 50, "prompt_tokens_details": {"cached_tokens": 20}}})
    assert (c.cached_input_tokens, c.cache_write_tokens) == (20, 0)
    bare = _parse_chat({**msg, "usage": {"prompt_tokens": 50}})
    assert (bare.cached_input_tokens, bare.cache_write_tokens) == (0, 0)


def test_cost_prices_reads_and_writes_instead_of_the_input_rate(tmp_path: Path) -> None:
    budget = _budget(tmp_path / "l.jsonl")
    c = Completion(text="", input_tokens=1000, output_tokens=0, cached_input_tokens=200, cache_write_tokens=300)
    pin = DEFAULT_PRICES["gpt-6.2-astra"][0]
    assert budget.cost("gpt-6.2-astra", c) == pytest.approx((500 + 200 * 0.05 + 300 * 1.25) * pin / 1e6)
    pin = DEFAULT_PRICES["gpt-6-luna"][0]
    assert budget.cost("gpt-6-luna", c) == pytest.approx((500 + 200 * 0.1 + 300 * 1.25) * pin / 1e6)


def test_a_model_without_a_known_read_rate_pays_full_input_for_reads(tmp_path: Path) -> None:
    budget = _budget(tmp_path / "l.jsonl")
    c = Completion(text="", input_tokens=1000, output_tokens=0, cached_input_tokens=400)
    assert budget.cost("gpt-5-mini", c) == pytest.approx(1000 * DEFAULT_PRICES["gpt-5-mini"][0] / 1e6)


def test_no_cache_fields_cost_is_unchanged(tmp_path: Path) -> None:
    budget = _budget(tmp_path / "l.jsonl")
    c = Completion(text="", input_tokens=1000, output_tokens=100)
    pin, pout = DEFAULT_PRICES["gpt-6.2-sol"]
    assert budget.cost("gpt-6.2-sol", c) == pytest.approx((1000 * pin + 100 * pout) / 1e6)


@pytest.mark.parametrize(("model", "mult"), [("gpt-6.2-sol", CACHE_WRITE_MULT), ("claude-sonnet-5-5", 1.0)])
def test_reservation_and_kept_timeout_price_openai_input_as_a_cache_write(
    tmp_path: Path, model: str, mult: float
) -> None:
    budget = _budget(tmp_path / "l.jsonl")
    pin, pout = DEFAULT_PRICES[model]
    worst = (IN * pin * mult + 1000 * pout) / 1e6
    rid = budget.reserve("m1", model, REQ)
    assert budget._ledger.total_usd() == pytest.approx(worst)
    assert budget.keep("m1", model, rid) == (IN + 1000, pytest.approx(worst))


def test_worst_case_estimate_prices_openai_input_at_the_write_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(DEFAULT_PRICES, "gpt-6.2-sol", (1.0, 0.0))  # input-only prices, same on both vendors
    monkeypatch.setitem(DEFAULT_PRICES, "claude-sonnet-5-5", (1.0, 0.0))
    rules = Rules()
    worst_openai, worst_anthropic = agent_usd(rules, "gpt-6.2-sol"), agent_usd(rules, "claude-sonnet-5-5")
    assert worst_anthropic > 0
    assert worst_openai == pytest.approx(worst_anthropic * CACHE_WRITE_MULT)
    typical = agent_usd(rules, "claude-sonnet-5-5", worst=False)
    assert agent_usd(rules, "gpt-6.2-sol", worst=False) == pytest.approx(typical)
