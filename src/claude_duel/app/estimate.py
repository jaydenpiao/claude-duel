"""Offline cost preview per preset (#37): an upper bound from the rules, the price table and the budget caps."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from claude_duel.app.budget import DEFAULT_PRICES, BudgetLimits, list_rates, vendor_of, worst_input_rate
from claude_duel.domain.models import TIMEOUTS_TO_VOID, AgentSpec, Purpose, Rules

REFUNDED = TIMEOUTS_TO_VOID - 1  # paid attack calls past max_attempts: the refunded timeouts before a void

IN_TOKENS, OUT_TOKENS = 2000, 400  # assumed tokens per call (docs/design/design-rules-abstraction.md)


@dataclass(frozen=True)
class Estimate:
    mode: str
    model: str
    calls: int
    tokens: int
    usd: float
    bound: str  # which limit set the token figure: "rules", "wallet" or "match cap"


def estimate(rules: Rules, model: str, limits: BudgetLimits, agents: Sequence[AgentSpec] = ()) -> Estimate:
    """Worst-case calls and tokens for one match, priced at ``DEFAULT_PRICES[model]``; no API calls.

    An agent with its own ``max_output_tokens`` (a thinking model) is assumed to use all of it on every reply,
    capped by the wallet as in the engine; the largest such cap prices every call."""
    pin, pout = list_rates(DEFAULT_PRICES[model])
    pin = worst_input_rate(model, pin)  # S20-2: an OpenAI input token may be a 1.25x cache write
    own = [rules.output_cap(a.max_output_tokens) for a in agents if a.max_output_tokens is not None]
    out = max(own) if own else min(OUT_TOKENS, rules.output_cap())
    per_call_usd = (IN_TOKENS * pin + out * pout) / 1_000_000
    per_call_tokens = IN_TOKENS + out
    builds = _builds(rules)
    bonus = rules.early_bonus_attempts
    allocs = rules.rounds * 2 if rules.ledger is not None else 0
    calls = min(
        rules.rounds * 2 * rules.challenges_per_round * (builds + rules.max_attempts + bonus + REFUNDED) + allocs,
        limits.match_max_calls,
    )
    bounds = [(calls * per_call_tokens, "rules"), (limits.match_max_tokens, "match cap")]
    if rules.ledger is not None:  # attacks spend at most their stakes; builds and allocations as in "rules"
        non_attack = rules.rounds * 2 * (rules.challenges_per_round * builds + 1) * per_call_tokens
        bounds.append((non_attack + rules.rounds * 2 * rules.ledger.attack_tokens, "stakes"))
    if rules.wallet.per_agent_tokens is not None:
        bounds.append((2 * rules.wallet.per_agent_tokens, "wallet"))
    tokens, bound = min(bounds)
    usd = min(tokens / per_call_tokens * per_call_usd, limits.match_max_usd)
    if rules.wallet.per_agent_usd is not None and 2 * rules.wallet.per_agent_usd < usd:
        usd, bound = 2 * rules.wallet.per_agent_usd, "wallet"
    return Estimate(rules.mode, model, min(calls, -(-tokens // per_call_tokens)), tokens, usd, bound)


def _builds(rules: Rules) -> int:
    """Worst-case build calls per challenge: the first try, every format retry and the gate probe."""
    return 1 + rules.max_format_retries + (1 if rules.difficulty_gate else 0)


def agent_usd(rules: Rules, model: str, *, worst: bool = True) -> float:
    """One agent's cost for one match at ``DEFAULT_PRICES[model]``, per purpose. ``worst``: every retry and every
    reply at its full output cap (``Rules.output_cap`` per purpose), attacks bounded by the ledger stakes; else a
    typical match (no retries, ``OUT_TOKENS`` per reply). No API calls."""
    pin, pout = list_rates(DEFAULT_PRICES[model])
    if worst:  # an OpenAI input token may be a cache write at 1.25x (integrations-2026-11-27 #1)
        pin = worst_input_rate(model, pin)
    challenges = rules.rounds * rules.challenges_per_round

    ratio = rules.arena_ratio.get(vendor_of(model), 1.0) if rules.accounting == "arena" else 1.0

    def usd(calls: int, purpose: Purpose) -> float:  # an arena-unit cap is sent as cap / ratio vendor tokens
        out = math.ceil(rules.output_cap(purpose=purpose) / ratio) if worst else OUT_TOKENS
        return calls * (IN_TOKENS * pin + out * pout) / 1_000_000

    tries = rules.max_attempts + rules.early_bonus_attempts + (REFUNDED if worst else 0)
    attacks = usd(challenges * tries, "attack")
    if rules.ledger is not None:  # attack replies are bounded by the stakes, priced at the dearer rate
        attacks = min(attacks, rules.rounds * rules.ledger.attack_tokens / ratio * max(pin, pout) / 1_000_000)
    builds = usd(challenges * (_builds(rules) if worst else 1), "build")
    allocs = usd(rules.rounds, "allocate") if rules.ledger is not None else 0.0
    return builds + attacks + allocs


def render(rows: list[Estimate]) -> str:
    lines = [f"{'mode':<11}{'model':<14}{'calls':>6}{'tokens':>9}{'usd':>10}  bound"]
    lines += [f"{e.mode:<11}{e.model:<14}{e.calls:>6}{e.tokens:>9}{e.usd:>10.4f}  {e.bound}" for e in rows]
    return "\n".join(lines)
