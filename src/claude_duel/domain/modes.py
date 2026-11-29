"""Named rule presets (ADR 0007). A mode is plain ``Rules`` data; config overrides any field on top."""

from claude_duel.domain.heat_tokens import HISTORY_MATCHES, REF_CAP
from claude_duel.domain.models import ClockRule, DeepRule, LedgerRule, MemoryRule, Rules, ScoringRule, WalletRule

_SEALED = LedgerRule(
    keystone=True,
    terrain="seeded",
    heat_window=2,
    heat_vs_opponent=True,
    heat_ref_cap=REF_CAP,
    heat_compare="full",
    heat_metric="lcs-v1",
    heat_history_matches=HISTORY_MATCHES,
)

MODES: dict[str, Rules] = {
    "classic": Rules(),
    "quick": Rules(mode="quick", rounds=1, challenges_per_round=1),
    "gated": Rules(mode="gated", difficulty_gate=True),
    "checked": Rules(
        mode="checked",
        challenge_form="check",
        max_format_retries=3,
        variety=True,
        early_bonus_attempts=2,
        retry_hint=True,
        retry_feedback=True,
    ),
    # Scored modes (#67) run on a token clock, so provider latency never decides a result; the wall-clock
    # match_deadline_s stays only as a safety backstop that fails (never scores) a match.
    "efficiency": Rules(
        mode="efficiency",
        scoring=ScoringRule(kind="efficiency"),
        clock=ClockRule(bank_tokens=60_000, increment_tokens=500),
    ),
    "capped": Rules(mode="capped", wallet=WalletRule(per_agent_tokens=30_000)),
    "blitz": Rules(
        mode="blitz", clock=ClockRule(bank_tokens=40_000, increment_tokens=500), scoring=ScoringRule(kind="timed")
    ),
    # Sealed Ledger (design-core-logic.md): stakes, keystone, seeded terrain and novelty heat.
    "ledger": Rules(
        mode="ledger",
        challenges_per_round=3,
        max_attempts=3,
        scoring=ScoringRule(kind="ledger"),
        ledger=_SEALED,
        clock=ClockRule(bank_tokens=60_000, increment_tokens=500),  # scored modes run on a token clock (#67)
        memory=MemoryRule(kind="summary"),
    ),
}
# Deep layer phase 1 (design-deep-layer.md): ledger plus the Ghost Codex.
MODES["ledger_deep"] = MODES["ledger"].model_copy(update={"mode": "ledger_deep", "deep": DeepRule(ghosts=True)})
# No-fluke ladder (design-no-fluke): short flat-weight rounds, one challenge a side, no seeded terrain luck.
# Played as duplicate boards (`duel duplicate`); keystone and heat stay, since they reward skill.
_LEDGER = MODES["ledger"]
LADDER_ATTACK_CAP = (
    14_000  # arena units per attack reply; ladder TOMLs set caps.attack to this (test_ladder_attack_cap)
)
LADDER_TRY_INPUT = 1_000  # stake room for an attack prompt's input (runs 2-3: median 301 units, max 461)
LADDER_TRY_UNITS = LADDER_ATTACK_CAP + LADDER_TRY_INPUT  # one full try: prompt in, a full cap out
LADDER_MAX_ATTEMPTS = 3
assert _LEDGER.ledger is not None
MODES["ladder"] = _LEDGER.model_copy(
    update={
        "mode": "ladder",
        "rounds": 1,
        "challenges_per_round": 1,
        "max_attempts": LADDER_MAX_ATTEMPTS,
        "scoring": ScoringRule(kind="ledger", round_weight="flat"),
        # Stakes and the try floor (history: pilot 2026-11-26 min_alloc 6000; run 2 min_try_units 5000): an attack's
        # max_tokens is cut to the stake left, and hidden reasoning that hits the cut returns no answer. No vendor lets
        # us cap thinking inside max_tokens, so stakes are the vendor-neutral lever. Pilot run 3 (2026-11-28, jayden:
        # one change for all models): 45 of Haiku's 216 attacks truncated, all thinking, 25 at the full 8000-unit cap.
        # A right-censored lognormal fit of runs 2-3 puts Haiku's 95th-percentile attack reply at ~13.8k units (Luna's
        # ~2.7k), hence LADDER_ATTACK_CAP. A try needs room for its prompt plus a full cap (min_try_units; the floor is
        # on stake room only, never on opponent-authored prompt bytes, S18-6), every stake funds one full try
        # (min_alloc) and the pool funds max_attempts of them.
        "ledger": _SEALED.model_copy(
            update={
                "terrain": "none",
                "min_alloc": LADDER_TRY_UNITS,
                "attack_tokens": LADDER_MAX_ATTEMPTS * LADDER_TRY_UNITS,
                "min_try_units": LADDER_TRY_UNITS,
            }
        ),
        "neutral_ids": True,  # models see seats (p1/p2), never model or vendor names
        # stakes, clock and caps in vendor-neutral units; Claude's ratio is 1/1.594, its input tokens over GPT's on
        # identical prompts (fairness audit 2026-11-19); re-pin from logged input_bytes / input_tokens per vendor
        "accounting": "arena",
        "arena_ratio": {"anthropic": 0.63, "openai": 1.0},
    }
)


def preset(name: str) -> Rules:
    """The preset called ``name``; unknown names list the known ones."""
    if name not in MODES:
        raise KeyError(f"unknown mode {name!r}; known: {', '.join(sorted(MODES))}")
    return MODES[name]


def pin_opponent_heat(rules: Rules) -> Rules:
    """Config rules -> an explicit ``heat_vs_opponent`` for every new heat-on log (S13-5): the mode preset's value,
    else False. ``None`` stays only in logs written before the flag, so store history never decides it."""
    led = rules.ledger
    if led is None or not led.heat_window or led.heat_vs_opponent is not None:
        return rules
    base = MODES.get(rules.mode)
    default = base is not None and base.ledger is not None and base.ledger.heat_vs_opponent is True
    return rules.model_copy(update={"ledger": led.model_copy(update={"heat_vs_opponent": default})})
