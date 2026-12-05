"""Helpers shared by every renderer (commentary, arena): event folding, redaction and the
sentences both views print. Pure presentation: nothing here mutates a match the engine owns.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from weakref import ref

from claude_duel.domain import events as ev
from claude_duel.domain.flags import last_flag_epoch, match_flags, scrub
from claude_duel.domain.models import (
    ATTACK_TIMEOUT,
    AgentSpec,
    Attack,
    Challenge,
    Event,
    Handicap,
    MatchState,
    Usage,
    Validation,
)
from claude_duel.domain.scoring import defense_award, solve_award, weight
from claude_duel.domain.series import decide

SNIPPET_LINES = 3
SNIPPET_WIDTH = 72

HOOKS = {
    ev.MATCH_CREATED: "_created",
    ev.STAGE_CHANGED: "_stage",
    ev.CHALLENGE_BUILT: "_built",
    ev.CHALLENGE_VALIDATED: "_validated",
    ev.ATTACK_STARTED: "_started",
    ev.ALLOCATE_STARTED: "_allocate",
    ev.ATTACK_ATTEMPTED: "_attempted",
    ev.CHALLENGE_ATTACKED: "_attacked",
    ev.ROUND_SCORED: "_scored",
    ev.STAKES_SET: "_staked",
    ev.KEYSTONE_REVEALED: "_revealed",
    ev.MATCH_FAILED: "_failed",
    ev.MATCH_RECOVERED: "_recovered",
    ev.FINDING_FLAGGED: "_flagged",
    ev.CALL_CHARGED: "_charged",
    ev.BUILD_REJECTED: "_rejected",
    ev.GHOST_RUN: "_ghost_ran",
    ev.TERRAIN_DRAWN: "_terrain",
}


# Flag set for ``shown``, keyed by the fold's live MatchState (id, plus a weakref
# so discarded folds don't leak). Recomputed when the secret or a last epoch changes (L185).
# MatchState is unhashable, so this cannot be a WeakKeyDictionary.
_FlagEntry = tuple[ref[MatchState], tuple[object, ...], tuple[str, ...]]
_FLAGS: dict[int, _FlagEntry] = {}


def _flag_sig(s: MatchState) -> tuple[object, ...]:
    cids = set(s.challenges) | set(s.build_errors)
    return (
        s.secret,
        tuple(
            sorted(
                (
                    cid,
                    last_flag_epoch(
                        s.challenges[cid].flag_epoch if cid in s.challenges else 0,
                        len(s.build_errors.get(cid, [])),
                    ),
                )
                for cid in cids
            )
        ),
    )


def _flags_of(s: MatchState) -> tuple[str, ...]:
    sig = _flag_sig(s)
    key = id(s)
    cached = _FLAGS.get(key)
    if cached is not None and cached[0]() is s and cached[1] == sig:
        return cached[2]
    flags = tuple(match_flags(s))

    def _drop(_wr: ref[MatchState], k: int = key) -> None:
        _FLAGS.pop(k, None)

    _FLAGS[key] = (ref(s, _drop), sig, flags)
    return flags


def shown(s: MatchState, text: str) -> str:
    """``scrub`` with every flag of the match: the one redactor for model text a renderer shows (#128).

    ``s`` is a fold of the log, which has no secret; ``MatchFold.use_secret`` puts it back."""
    return scrub(text, _flags_of(s))


def snippet(s: MatchState, source: str) -> list[str]:
    lines = [ln.rstrip() for ln in source.strip().splitlines() if ln.strip()]
    out = [shown(s, ln)[:SNIPPET_WIDTH] for ln in lines[:SNIPPET_LINES]]
    if len(lines) > SNIPPET_LINES:
        out.append(f"… (+{len(lines) - SNIPPET_LINES} lines)")
    return out


class MatchFold:
    """Base EventObserver: folds each event into a private copy of the match with
    ``domain.events.apply`` (the code the engine and replay use), then calls the subclass hook
    named in ``HOOKS`` (e.g. ``_built(state, event)``) when it defines one.

    A ``ports.KeyedObserver``: with ``use_secret`` the fold carries the match secret, so ``shown``
    redacts the match's own flags and their variants, not only flag-shaped text.
    """

    def __init__(self, match_id: str) -> None:
        self._match_id = match_id
        self._secret = ""
        self._state: MatchState | None = None

    def use_secret(self, secret: str) -> None:
        """Call before the first event (``session.play`` and ``duel replay --view arena`` do)."""
        self._secret = secret

    @property
    def state(self) -> MatchState | None:
        return self._state

    def __call__(self, event: Event) -> None:
        if self._state is None:
            self._state = ev.initial_state(self._match_id, event)
            self._state.secret = self._secret
        ev.apply(self._state, event)
        hook = HOOKS.get(event.type)
        handler: Callable[[MatchState, Event], None] | None = getattr(self, hook, None) if hook else None
        if handler is not None:
            handler(self._state, event)


@dataclass(frozen=True)
class AttemptView:
    attacker: str
    author: str
    title: str
    try_no: int
    captured: bool
    award: int


def attempt_view(s: MatchState, e: Event) -> AttemptView:
    key = str(e.data["key"])
    cid, _, attacker = key.rpartition(":")
    n = len(s.attempts[key])
    ch = s.challenges[cid]
    assert ch.spec is not None, "only valid challenges are attacked"
    captured = s.attempts[key][-1].captured
    award = solve_award(ch.spec, ch.round, n, s.rules.scoring) if captured else 0
    return AttemptView(attacker, ch.author, shown(s, ch.spec.title), n, captured, award)


def defense(s: MatchState, e: Event) -> tuple[Attack, Challenge, int] | None:
    """(attack, challenge, award) when the challenge held, else None."""
    atk = Attack.model_validate(e.data["attack"])
    ch = s.challenges[atk.challenge_id]
    assert ch.spec is not None, "only valid challenges are attacked"
    if atk.solved:
        return None
    return atk, ch, defense_award(ch.spec, ch.round, s.rules.scoring)


def verdict(s: MatchState, e: Event) -> tuple[Challenge, str, bool]:
    """(challenge, shown title, valid) plus the verdict text via ``verdict_text``."""
    v = Validation.model_validate(e.data["validation"])
    ch = s.challenges[v.challenge_id]
    title = shown(s, ch.spec.title) if ch.spec else "forfeit"
    return ch, title, v.valid


def verdict_text(s: MatchState, e: Event) -> str:
    v = Validation.model_validate(e.data["validation"])
    if v.valid:
        return "solvable ✓"
    if v.reason == ATTACK_TIMEOUT:
        return "voided ⌛ too slow (0 both sides)"
    rule = s.rules.scoring
    penalty = rule.invalid_penalty * weight(s.challenges[v.challenge_id].round, rule)
    return f"rejected ✗ ({shown(s, v.reason)}) -{penalty}"


def labels(agents: Sequence[AgentSpec]) -> dict[str, str]:
    """Display label per agent: its model when models differ; its configured name when they match.

    Same provider model id (both ``fake-1``, both ``gpt-6-luna``, …) used to append ``(A)``/``(B)`` and
    hide config names like ``fake-1-s2`` / ``fake-1-s5``. Prefer the agent name in that case so skill tags
    and other explicit display names stay on screen (CLI arena, commentary, card).
    """
    models = [a.model or a.name for a in agents]
    if len(set(models)) < len(models):
        return {a.name: a.name for a in agents}
    return {a.name: m for a, m in zip(agents, models, strict=True)}


def who(s: MatchState, name: str) -> str:
    return labels(s.agents).get(name, name)


def board(s: MatchState) -> str:
    final = s.final_scores()
    return "  ".join(f"{who(s, a.name)} {final[a.name]}" for a in s.agents)


def handicap_text(h: Handicap) -> str:
    parts = [
        f"tries {h.attempts_delta:+d}" if h.attempts_delta else "",
        f"attack tokens x{h.token_budget_mult:g}" if h.token_budget_mult != 1 else "",
        f"clock x{h.bank_mult:g}" if h.bank_mult != 1 else "",
        f"score {h.score_offset:+d}" if h.score_offset else "",
    ]
    return ", ".join(x for x in parts if x)


def spend(s: MatchState, lifetime_usd: float, cap_usd: float) -> str:
    return f"${s.usage.usd:.4f} this match · ${lifetime_usd:.4f} of ${cap_usd:g} cap"


def _per(usd: float, n: int) -> str:
    return f"${usd / n:.4f}" if n else "—"


def agent_cost(s: MatchState, name: str) -> str:
    """One agent's tokens in/out (thinking share), dollars, and dollars per capture and per defense.

    Per capture: the agent's attack spend over its captures. Per defense: the rest of its spend (builds and
    repairs) over its challenges that held. Every call is counted, failed or not."""
    u = s.usage_by_agent.get(name) or Usage()
    mine = [a for a in s.attacks.values() if a.attacker == name]
    attack_usd = sum(a.usd_micros for a in mine) / 1_000_000
    captures = sum(a.solved for a in mine)
    defenses = sum(not a.solved and s.challenges[a.challenge_id].author == name for a in s.attacks.values())
    return (
        f"in {u.input_tokens:,} · out {u.output_tokens:,} (think {u.reasoning_tokens:,}) · ${u.usd:.4f} · "
        f"{_per(attack_usd, captures)}/capture · {_per(max(u.usd - attack_usd, 0.0), defenses)}/defense"
    )


def leader(s: MatchState) -> str | None:
    """Name of the agent ahead on the shared tiebreak (``series.decide``), or None on a full tie."""
    return decide(s, s.final_scores()) if len(s.agents) == 2 else None


def result(s: MatchState) -> str:
    top = leader(s)
    return f"draw: {board(s)}" if top is None else f"winner: {who(s, top)} · {board(s)}"
