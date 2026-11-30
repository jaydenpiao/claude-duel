"""Board table and margin for `duel duplicate` (plain text or JSON; pure)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from claude_duel.domain.duplicate import (
    CLEAN_MARGIN_BOARDS,
    BoardCauses,
    DuplicateState,
    RefusalSplit,
    refusal_view,
)
from claude_duel.domain.match_stats import Record


def duplicate_view(
    state: DuplicateState,
    verified: bool,
    mismatches: list[str],
    causes_by_board: Sequence[BoardCauses] | None = None,
) -> dict[str, object]:
    """JSON-ready summary: boards, W-L-T, margin p (the call), sign-test p, bootstrap CI, SPRT, spend and result."""
    r, done = state.record(), state.done()
    first, second = (a.name for a in state.agents)
    out = {
        "duplicate_id": state.duplicate_id,
        "sides": [first, second],
        "boards": [b.model_dump() for b in state.boards],
        "record": {"wins": r.wins, "losses": r.losses, "ties": r.ties},
        "margin": sum(state.diffs()),
        "stop": state.rule.stop,
        "margin_p": round(state.margin_p(), 4),
        "p_value": round(state.p_value(), 4),
        "ci95": [round(x, 2) for x in state.ci()],
        "sprt": state.sprt(),
        "spent_usd": round(state.spent_usd(), 4),
        "cap_usd": state.rule.match_max_usd,
        "capped": state.capped,
        "cap_reason": state.cap_reason,
        "truncated": truncated(state),
        "result": state.result() if done else "unfinished",
        "winner": state.winner() if done else None,
        "verified": verified,
        "mismatches": mismatches,
    }
    if causes_by_board is not None:
        split = refusal_view(state, causes_by_board)
        if split.any_causes():
            like: dict[str, object] = {
                "descriptive": True,
                "boards": split.clean_boards,
                "record": {"wins": split.clean.wins, "losses": split.clean.losses, "ties": split.clean.ties},
            }
            if split.clean_boards >= CLEAN_MARGIN_BOARDS:
                like["margin"] = split.clean_margin
            out["refusals"] = split.refusals
            out["policy_blocked"] = split.policy_blocked
            out["refused_boards"] = split.refused_boards
            out["refusal_dominated"] = split.refusal_dominated
            out["like_for_like"] = like
            out["build_refusals_counted"] = False
    return out


def truncated(state: DuplicateState) -> dict[str, int]:
    """Per agent: twice-truncated builds and attack tries over all boards (scored like refusals, never voided)."""
    total = sum((Counter(b.truncated) for b in state.boards), Counter[str]())
    return {a.name: total[a.name] for a in state.agents}


def duplicate_lines(
    state: DuplicateState,
    verified: bool,
    mismatches: list[str],
    causes_by_board: Sequence[BoardCauses] | None = None,
) -> list[str]:
    first, second = (a.name for a in state.agents)
    lines = [f"duplicate {state.duplicate_id}: {first} vs {second} (board diff is {first}'s side)"]
    for b in state.boards:
        lines.append(f"board {b.board_no}: {b.diff:+d} · raw {b.raw:+d} · ${b.usd:.4f}")
    r, (lo, hi) = state.record(), state.ci()
    lines.append(
        f"record {r.wins}-{r.losses}-{r.ties} · margin {sum(state.diffs()):+d} (p={state.margin_p():.4f})"
        f" · sign p={state.p_value():.4f}"
        f" · 95% CI [{lo:.2f}, {hi:.2f}] · SPRT {state.sprt()}"
        f" · ${state.spent_usd():.4f}/${state.rule.match_max_usd}"
        + (f" · CAPPED ({state.cap_reason or 'cap'})" if state.capped else "")
    )
    cut = truncated(state)
    if any(cut.values()):
        lines.append("truncated (scored): " + ", ".join(f"{name} {n}" for name, n in cut.items()))
    if causes_by_board is not None:
        split = refusal_view(state, causes_by_board)
        if split.any_causes():
            lines.extend(_refusal_lines(split))
    if state.done():
        winner = state.winner()
        lines.append(f"result: {state.result()}" + (f" · winner {winner}" if winner else ""))
    else:
        lines.append("result: unfinished (run again to resume)")
    lines.append("verified ✓" if verified else "verified ✗ " + ", ".join(mismatches))
    return lines


def _record(row: Record) -> str:
    return f"{row.wins}-{row.losses}-{row.ties}"


def _counts(row: dict[str, int]) -> str:
    return ", ".join(f"{name} {n}" for name, n in row.items())


def _refusal_lines(split: RefusalSplit) -> list[str]:
    flag = " · refusal-dominated" if split.refusal_dominated else ""
    like = f"like-for-like (descriptive, not a verdict): record {_record(split.clean)}"
    if split.clean_boards >= CLEAN_MARGIN_BOARDS:
        like += f" · margin {split.clean_margin:+d}"
    like += f" · {split.clean_boards} boards"
    return [
        f"refusals: {_counts(split.refusals)} · policy-blocked: {_counts(split.policy_blocked)}"
        f" · {split.refused_boards}/{split.boards} boards{flag}",
        like,
        "build refusals are not counted yet",
    ]
