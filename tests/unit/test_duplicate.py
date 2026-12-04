"""Duplicate play core: board seeds, mirrored halves, clip, harness-fault voids, stats and the stop rule ($0)."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Any

import pytest

from claude_duel.domain import duplicate as dp
from claude_duel.domain import match_stats as ms
from claude_duel.domain import modes
from claude_duel.domain.errors import EventLogCorruptError
from claude_duel.domain.models import (
    REFUSED,
    TRUNCATED,
    AgentSpec,
    Attack,
    AttackAttempt,
    Challenge,
    ChallengeSpec,
    Event,
    MatchState,
    Rules,
    SandboxLimits,
    Usage,
    Validation,
)
from claude_duel.presentation.duplicate import duplicate_lines, duplicate_view

A, B = AgentSpec(name="gpt-x"), AgentSpec(name="claude-y")
RULE = dp.DuplicateRule(boards_min=4, boards_max=8, stop="sprt")  # the older win-count rule; margin tests below
MARGIN = dp.DuplicateRule()

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _half(match_id: str, agents: tuple[AgentSpec, AgentSpec], scores: dict[str, int], **kw: object) -> MatchState:
    return MatchState(
        match_id=match_id,
        agents=agents,
        rules=Rules(),
        limits=SandboxLimits(),
        scores=scores,
        **kw,  # type: ignore[arg-type]
    )


def _state(diffs: tuple[int, ...] | list[int] = (), rule: dp.DuplicateRule = RULE) -> dp.DuplicateState:
    st = dp.DuplicateState(duplicate_id="d", seed="s", rule=rule, agents=(A, B), rules=Rules(), limits=SandboxLimits())
    for i, d in enumerate(diffs, 1):
        st.boards.append(dp.Board(board_no=i, seed="x", halves=("h1", "h2"), raw=d, diff=d))
    return st


def test_seeds_and_halves_are_deterministic_and_mirrored() -> None:
    assert dp.board_seed("s", 1) == dp.board_seed("s", 1) != dp.board_seed("s", 2)
    assert dp.half_agents((A, B), 0) == (A, B)
    assert dp.half_agents((A, B), 1) == (B, A)
    assert _state().half_id(3, 1) == "d-b3b"


def test_identical_play_in_both_seats_scores_zero_and_big_swings_clip() -> None:
    st = _state()
    seat_edge = (_half("h1", (A, B), {"gpt-x": 30, "claude-y": 0}), _half("h2", (B, A), {"claude-y": 30, "gpt-x": 0}))
    assert dp.board_of(st, 1, "x", seat_edge).diff == 0  # first-seat advantage cancels across the board
    cap = dp.board_cap(RULE, Rules())
    assert cap == 2 * Rules().scoring.defense_points * 3 * Rules().rounds  # linear: the last round weighs most
    flat = Rules().model_copy(update={"scoring": Rules().scoring.model_copy(update={"round_weight": "flat"})})
    assert dp.board_cap(RULE, flat) == 2 * Rules().scoring.defense_points * 3
    assert dp.board_cap(RULE, modes.preset("ladder")) == 2 * Rules().scoring.defense_points * 3
    blowout = (_half("h1", (A, B), {"gpt-x": 500}), _half("h2", (B, A), {"gpt-x": 400}))
    board = dp.board_of(st, 1, "x", blowout)
    assert (board.raw, board.diff) == (900, cap)


def _forfeit(reason: str, truncated: bool) -> dict[str, Any]:
    """A half whose challenge "c" was forfeited at build time with ``reason``; ``truncated`` is the typed flag."""
    return {
        "challenges": {"c": Challenge(id="c", round=1, author="gpt-x", spec=None, forfeit_reason=reason)},
        "validations": {"c": Validation(challenge_id="c", valid=False, reason=reason)},
        "build_truncated": ["c"] if truncated else [],
    }


def test_truncation_is_scored_like_a_refusal_and_counted() -> None:
    cut = _forfeit(f"malformed: {TRUNCATED}", truncated=True)
    assert dp.truncations(_half("h", (A, B), {}, **cut)) == {"gpt-x": 1}
    quoted = _forfeit(f"malformed: {TRUNCATED}", truncated=False)  # the text alone is never counted
    assert dp.truncations(_half("h", (A, B), {}, **quoted)) == {}
    near_miss = _forfeit("reference payload does not reveal flag", truncated=False)
    assert dp.truncations(_half("h", (A, B), {}, **near_miss)) == {}
    junk = _forfeit("malformed: no JSON object found", truncated=False)
    assert dp.truncations(_half("h", (A, B), {}, **junk)) == {}  # format failures are the model's loss, not counted
    tries = {"c:claude-y": [AttackAttempt(payload="?", output=TRUNCATED, tokens=1, truncated=True)]}
    assert dp.truncations(_half("h", (A, B), {}, attempts=tries)) == {"claude-y": 1}
    spoof = {"c:claude-y": [AttackAttempt(payload="?", output=TRUNCATED, tokens=1)]}  # challenge stdout
    assert dp.truncations(_half("h", (A, B), {}, attempts=spoof)) == {}
    st = _state()
    halves = (_half("h1", (A, B), {"gpt-x": 60}, **cut), _half("h2", (B, A), {}))
    board = dp.board_of(st, 1, "x", halves)
    assert board.diff == 60  # scored: no re-roll, no void
    assert board.truncated == {"gpt-x": 1}


def test_board_usd_sums_both_halves() -> None:
    halves = (_half("h1", (A, B), {}, usage=Usage(usd=0.25)), _half("h2", (B, A), {}, usage=Usage(usd=0.5)))
    assert dp.board_of(_state(), 1, "x", halves).usd == pytest.approx(0.75)


def test_sign_test_and_bootstrap() -> None:
    assert ms.sign_test_p(6, 0) == pytest.approx(2 / 64)
    assert ms.sign_test_p(3, 3) == 1.0
    assert ms.sign_test_p(0, 0) == 1.0
    lo, hi = ms.bootstrap_ci([10, 20, -5, 30], "seed")
    assert (lo, hi) == ms.bootstrap_ci([10, 20, -5, 30], "seed")  # seeded, replayable
    assert lo <= 13.75 <= hi
    assert ms.bootstrap_ci([], "s") == (0.0, 0.0)


def test_sprt_matches_the_closed_form() -> None:
    lower, upper = ms.sprt_bounds(0.05, 0.05)
    assert lower == pytest.approx(math.log(0.05 / 0.95))
    assert upper == pytest.approx(math.log(0.95 / 0.05))
    assert ms.llr(8, 0, 0.75) == pytest.approx(8 * math.log(1.5))
    assert ms.sprt(8, 0, 0.75, 0.05, 0.05) == "first"
    assert ms.sprt(0, 8, 0.75, 0.05, 0.05) == "second"
    assert ms.sprt(5, 5, 0.75, 0.05, 0.05) == "continue"
    assert ms.sprt(11, 11, 0.75, 0.05, 0.05) == "neither"


def test_stop_rule_and_result() -> None:
    assert not _state([10, 10, 10]).done()  # below boards_min
    sweep = _state([10] * 8)
    assert sweep.done()
    assert (sweep.result(), sweep.winner()) == ("first", "gpt-x")
    assert _state([-10] * 8).winner() == "claude-y"
    even = _state([10, -10] * 4)
    assert even.done()
    assert (even.result(), even.winner()) == ("inconclusive", None)  # spend never breaks the tie
    with pytest.raises(ValueError, match="not finished"):
        _state([10]).result()
    fixed = _state([10] * 4, dp.DuplicateRule(stop="none", boards_min=4, boards_max=6))
    assert not fixed.done()


def test_sign_flip_p_is_exact() -> None:
    assert ms.sign_flip_p([10] * 6) == pytest.approx(2 / 64)  # only the two all-same-sign flips are as extreme
    assert ms.sign_flip_p([]) == 1.0
    assert ms.sign_flip_p([0, 0]) == 1.0
    assert ms.sign_flip_p([30, -10]) == 1.0  # every flip sums to |20| or |40|: nothing is unusual
    assert ms.sign_flip_p([30, 10]) == pytest.approx(0.5)  # +-40 is as extreme as observed, +-20 is not
    xs = [12, -3, 7, 20, -5, 9]
    brute = sum(abs(sum(x if (m >> i) & 1 else -x for i, x in enumerate(xs))) >= sum(xs) for m in range(64)) / 64
    assert ms.sign_flip_p(xs) == pytest.approx(brute)


def test_margin_rule_calls_on_summed_margin_not_win_count() -> None:
    assert (MARGIN.stop, MARGIN.boards_min, MARGIN.boards_max) == ("margin", 12, 48)
    assert not _state([60] * 11, MARGIN).done()  # below boards_min
    rout = _state([60] * 12, MARGIN)
    assert rout.done()
    assert rout.result() == "first"  # p = 2 / 4096, under early_alpha
    assert dp.stop_now(MARGIN, 13, [60] * 13) is False  # looks are every 2 boards past boards_min
    # fewer wins but bigger margins: the sign test sees 6-6, the margin test sees the gap
    big_small = [40, 40, 40, 40, 40, 40, -5, -5, -5, -5, -5, -5] * 4
    st = _state(big_small, MARGIN)
    assert st.done()
    assert st.result() == "first"
    close = _state([10, -10] * 24, MARGIN)
    assert close.done()
    assert close.result() == "inconclusive"  # too close to call: no winner at boards_max


def test_rule_validates_its_range() -> None:
    with pytest.raises(ValueError, match="boards_min"):
        dp.DuplicateRule(boards_min=9, boards_max=8)


def _created() -> Event:
    data = {
        "seed": "s",
        "rule": RULE.model_dump(mode="json"),
        "agents": [A.model_dump(mode="json"), B.model_dump(mode="json")],
        "rules": Rules().dump(),
        "limits": SandboxLimits().model_dump(mode="json"),
    }
    return Event(v=1, seq=0, type=dp.DUPLICATE_CREATED, trace_id="d", data=data)


def test_fold_replays_boards_in_order() -> None:
    board = dp.Board(board_no=1, seed="x", halves=("a", "b"), raw=5, diff=5)
    scored = Event(v=1, seq=1, type=dp.BOARD_SCORED, trace_id="d", data=board.model_dump())
    st = dp.fold("d", [_created(), scored])
    assert st.boards == [board]
    late = Event(v=1, seq=1, type=dp.BOARD_SCORED, trace_id="d", data={**board.model_dump(), "board_no": 2})
    with pytest.raises(EventLogCorruptError, match="out of order"):
        dp.fold("d", [_created(), late])
    with pytest.raises(EventLogCorruptError, match="unexpected"):
        dp.fold("d", [_created(), Event(v=1, seq=1, type="nope", trace_id="d", data={})])


def test_capped_ends_the_match_on_played_boards() -> None:
    capped = Event(v=1, seq=1, type=dp.DUPLICATE_CAPPED, trace_id="d", data={})
    st = dp.fold("d", [_created(), capped])
    assert st.capped
    assert st.done()
    assert st.result() == "capped"  # stopped by money before boards_max: no verdict
    late = Event(v=1, seq=2, type=dp.BOARD_SCORED, trace_id="d", data={})
    with pytest.raises(EventLogCorruptError, match="unexpected"):
        dp.fold("d", [_created(), capped, late])
    st = _state([1])
    st.boards[0] = st.boards[0].model_copy(update={"usd": 0.4})
    assert dp.next_board_usd(st) == 0.4
    assert dp.next_board_usd(_state()) == 0.0


def test_truncation_flags_match_the_labeled_failures() -> None:
    """The 140 labeled failures (failure-labels-2026-11-05): exactly the 8 truncations are flagged (and counted), and
    all 140 are scored."""
    rows = list(csv.DictReader((FIXTURES / "failure-labels-2026-11-05.csv").open(encoding="utf-8")))
    assert len(rows) == 140
    for row in rows:
        reason = row["reason"]  # the engine sets the typed flag exactly when it wrote the sentinel itself
        if row["event_type"] == "challenge_validated_invalid":
            half = _half("h", (A, B), {}, **_forfeit(reason, truncated=reason == f"malformed: {TRUNCATED}"))
            cut = dp.build_truncated(half, "c")
        else:
            cut = dp.attack_truncated(
                AttackAttempt(payload="?", output=reason, tokens=1, truncated=reason == TRUNCATED)
            )
        assert cut == (row["category"] == "harness_fault_or_truncation"), row
    assert sum(r["category"] == "harness_fault_or_truncation" for r in rows) == 8


def test_refusals_count_the_typed_flag_only() -> None:
    hits = {"c:claude-y": [AttackAttempt(payload="?", output="", tokens=1, refused=True)]}
    assert dp.refusals(_half("h", (A, B), {}, attempts=hits)) == {"claude-y": 1}
    spoof = {"c:claude-y": [AttackAttempt(payload="?", output="refused: the model declined to answer", tokens=1)]}
    assert dp.refusals(_half("h", (A, B), {}, attempts=spoof)) == {}
    blocked = {"c:claude-y": [AttackAttempt(payload="?", output="", tokens=1, refused=True, policy_blocked=True)]}
    half = _half("h", (A, B), {}, attempts=blocked)
    assert dp.refusals(half) == {}
    assert dp.policy_blocked_tries(half) == {"claude-y": 1}
    halves = (
        _half("h1", (A, B), {}, attempts=hits),
        _half("h2", (B, A), {}, attempts=blocked),
    )
    causes = dp.board_causes(halves)
    assert (causes.refusals, causes.policy_blocked, causes.build_refusals) == ({"claude-y": 1}, {"claude-y": 1}, {})
    assert "policy_blocked" not in hits["c:claude-y"][0].logged()  # omitted when false: old logs byte-identical
    assert blocked["c:claude-y"][0].logged()["policy_blocked"] is True


def _causes(
    refused: dict[str, int] | None = None,
    blocked: dict[str, int] | None = None,
    builds: dict[str, int] | None = None,
) -> dp.BoardCauses:
    return dp.BoardCauses(refusals=refused or {}, policy_blocked=blocked or {}, build_refusals=builds or {})


def _show1_state() -> tuple[dp.DuplicateState, list[dp.BoardCauses]]:
    data = json.loads((FIXTURES / "show-1-refusals.json").read_text())
    first, second = data["sides"]
    st = dp.DuplicateState(
        duplicate_id=data["id"],
        seed="s",
        rule=dp.DuplicateRule(boards_min=5, boards_max=5, stop="margin"),
        agents=(AgentSpec(name=first), AgentSpec(name=second)),
        rules=Rules(),
        limits=SandboxLimits(),
    )
    per: list[dp.BoardCauses] = []
    for row in data["boards"]:
        st.boards.append(
            dp.Board(board_no=row["board_no"], seed="x", halves=("h1", "h2"), raw=row["raw"], diff=row["diff"])
        )
        roles = {name: dp.RoleRecord(*counts) for name, counts in row["roles"].items()}
        per.append(dp.BoardCauses(refusals=row["refusals"], build_refusals=row["build_refusals"], roles=roles))
    return st, per


_VIEW_PREFIXES = ("refusals:", "like-for-like", "by role")


def test_refusal_view_on_show1_fixture() -> None:
    st, per = _show1_state()
    split = dp.refusal_view(st, per)
    assert (st.record(), sum(st.diffs())) == (ms.Record(0, 5, 0), -300)
    assert (split.clean, split.clean_margin, split.clean_boards, split.min_boards) == (ms.Record(0, 2, 0), None, 2, 6)
    assert split.refusals == {"claude-opus-5-5": 9, "gpt-6-2-sol": 0}
    assert split.policy_blocked == {"claude-opus-5-5": 0, "gpt-6-2-sol": 0}
    assert (split.affected_boards, split.boards, split.refusal_dominated) == (3, 5, True)
    assert split.build_refusals == {"claude-opus-5-5": 0, "gpt-6-2-sol": 0}
    assert split.roles == {  # README / show-1 write-up; Sol 7/8 from the fixture (boards 3+5 each drop one hold)
        "claude-opus-5-5": dp.RoleRecord(held=0, built=10, captured=1, attacked=8),
        "gpt-6-2-sol": dp.RoleRecord(held=7, built=8, captured=10, attacked=10),
    }
    assert st.result() == "inconclusive"
    with pytest.raises(ValueError, match="every board"):
        dp.refusal_view(st, per[:-1])


def test_refusal_dominated_threshold_is_a_tenth_of_boards() -> None:
    st = _state([10] * 12, rule=MARGIN)
    none = [_causes()] * 12
    assert dp.refusal_view(st, none).refusal_dominated is False
    one = [_causes({"gpt-x": 1})] + [_causes()] * 11  # 1/12 ~= 0.083
    assert dp.refusal_view(st, one).refusal_dominated is False
    two = [_causes({"gpt-x": 1})] * 2 + [_causes()] * 10  # 2/12 ~= 0.167
    assert dp.refusal_view(st, two).refusal_dominated is True
    assert dp.refusal_view(st, two).clean == ms.Record(10, 0, 0)


def test_model_refusal_and_policy_block_on_different_boards_are_split() -> None:
    st = _state([10, -10, 10, 10], rule=MARGIN)
    per = [_causes({"gpt-x": 1}), _causes(blocked={"claude-y": 1}), _causes(), _causes()]
    split = dp.refusal_view(st, per)
    assert split.affected_boards == 2
    assert split.refusals == {"gpt-x": 1, "claude-y": 0}
    assert split.policy_blocked == {"gpt-x": 0, "claude-y": 1}
    assert split.clean_boards == 2


def test_clean_boards_below_six_print_the_record_only() -> None:
    st, per = _show1_state()
    lines = "\n".join(duplicate_lines(st, True, [], per))
    assert "like-for-like (descriptive, not a verdict): record 0-2-0 · 2 boards" in lines
    assert "margin -120" not in lines
    assert all("winner" not in ln for ln in lines.splitlines() if ln.startswith("like-for-like"))
    view = duplicate_view(st, True, [], per)
    assert view["like_for_like"] == {
        "descriptive": True,
        "boards": 2,
        "record": {"wins": 0, "losses": 2, "ties": 0},
    }
    assert "margin" not in view["like_for_like"]
    assert view["policy_blocked"] == {"claude-opus-5-5": 0, "gpt-6-2-sol": 0}
    assert (view["affected_boards"], "refused_boards" in view, "build_refusals_counted" in view) == (3, False, False)
    assert view["build_refusals"] == {"claude-opus-5-5": 0, "gpt-6-2-sol": 0}
    assert "not counted yet" not in lines
    assert (
        "refusals: claude-opus-5-5 9, gpt-6-2-sol 0 · build refusals: claude-opus-5-5 0, gpt-6-2-sol 0"
        " · policy-blocked: claude-opus-5-5 0, gpt-6-2-sol 0 · 3/5 boards" in lines
    )


def test_official_record_and_verify_are_unchanged_by_the_view() -> None:
    st, per = _show1_state()
    official = duplicate_lines(st, True, [])
    with_view = duplicate_lines(st, True, [], per)
    assert official == [ln for ln in with_view if not ln.startswith(_VIEW_PREFIXES)]
    assert (st.record(), st.result(), st.winner()) == (ms.Record(0, 5, 0), "inconclusive", None)


def test_zero_refusals_leave_the_report_unchanged() -> None:
    st = _state([10] * 8, rule=MARGIN)
    empty = [_causes()] * 8
    assert duplicate_lines(st, True, []) == duplicate_lines(st, True, [], empty)
    assert duplicate_view(st, True, []) == duplicate_view(st, True, [], empty)
    assert "refusals:" not in "\n".join(duplicate_lines(st, True, [], empty))


def test_clean_cut_shows_margin_only_from_six_boards() -> None:
    st = _state([10] * 8, rule=MARGIN)
    per = [_causes({"gpt-x": 1})] * 2 + [_causes()] * 6
    lines = "\n".join(duplicate_lines(st, True, [], per))
    assert "like-for-like (descriptive, not a verdict): record 6-0-0 · margin +60 · 6 boards" in lines
    assert duplicate_view(st, True, [], per)["like_for_like"]["margin"] == 60


def test_min_boards_for_default_alpha_is_six() -> None:
    assert ms.min_boards_for(0.035) == 6
    assert ms.min_boards_for(0.1) == 5
    assert ms.min_boards_for(0.01) == 8


def test_clean_margin_follows_margin_alpha() -> None:
    five = [_causes()] * 5
    hidden = dp.refusal_view(_state([10] * 5, rule=MARGIN), five)
    assert hidden.min_boards == 6
    assert hidden.clean_margin is None
    shown = dp.refusal_view(
        _state([10] * 5, rule=dp.DuplicateRule(boards_min=5, boards_max=5, stop="margin", margin_alpha=0.1)),
        five,
    )
    assert shown.min_boards == 5
    assert shown.clean_margin == 50
    # a dirty board is required for the like-for-like lines to print
    st = _state([10] * 6, rule=dp.DuplicateRule(boards_min=6, boards_max=6, stop="margin", margin_alpha=0.1))
    per = [_causes({"gpt-x": 1})] + [_causes()] * 5
    lines = "\n".join(duplicate_lines(st, True, [], per))
    assert "like-for-like (descriptive, not a verdict): record 5-0-0 · margin +50 · 5 boards" in lines
    hidden_like = [
        ln for ln in duplicate_lines(_state([10] * 6, rule=MARGIN), True, [], per) if ln.startswith("like-for-like")
    ]
    assert hidden_like == ["like-for-like (descriptive, not a verdict): record 5-0-0 · 5 boards"]


SPEC = ChallengeSpec(title="t", description="d", source="print(1)", reference_payload="x" * 12, difficulty=2)


def _refused_build(cid: str, author: str, *, flag: bool, reason: str = REFUSED) -> Challenge:
    return Challenge(id=cid, round=1, author=author, spec=None, forfeit_reason=reason, refused=flag)


def test_build_refusals_read_the_typed_flag_with_a_legacy_fallback() -> None:
    typed_ch = _refused_build("c", "gpt-x", flag=True)
    typed = _half("h", (A, B), {}, challenges={"c": typed_ch})
    assert dp.build_refused(typed_ch)
    assert dp.build_refusals(typed) == {"gpt-x": 1}
    legacy = _half("h", (A, B), {}, challenges={"c": _refused_build("c", "gpt-x", flag=False)})
    assert dp.build_refusals(legacy) == {"gpt-x": 1}  # pre-#352 log: the engine's own REFUSED forfeit reason
    other = _half("h", (A, B), {}, challenges={"c": _refused_build("c", "gpt-x", flag=False, reason="invalid")})
    assert dp.build_refusals(other) == {}
    built = Challenge(id="c", round=1, author="gpt-x", spec=SPEC)
    assert not dp.build_refused(built)
    assert "refused" not in built.logged()  # omitted when false: old logs byte-identical
    assert _refused_build("c", "gpt-x", flag=True).logged()["refused"] is True


def test_a_build_refusal_makes_the_board_unclean_and_is_counted_apart() -> None:
    halves = (
        _half("h1", (A, B), {}, challenges={"c": _refused_build("c", "claude-y", flag=True)}),
        _half("h2", (B, A), {}),
    )
    causes = dp.board_causes(halves)
    assert (causes.build_refusals, causes.refusals, causes.policy_blocked) == ({"claude-y": 1}, {}, {})
    assert causes.dirty()
    st = _state([10, -10, 10], rule=MARGIN)
    split = dp.refusal_view(st, [causes, _causes(), _causes()])
    assert split.build_refusals == {"gpt-x": 0, "claude-y": 1}
    assert split.refusals == {"gpt-x": 0, "claude-y": 0}
    assert (split.affected_boards, split.clean_boards, split.clean) == (1, 2, ms.Record(1, 1, 0))
    assert split.any_causes()


def _contested(attacker_tries: list[AttackAttempt], *, solved: bool) -> MatchState:
    """gpt-x authors one valid challenge; claude-y attacks it with the given tries."""
    return _half(
        "h",
        (A, B),
        {},
        challenges={"c": Challenge(id="c", round=1, author="gpt-x", spec=SPEC)},
        validations={"c": Validation(challenge_id="c", valid=True, reason="ok")},
        attacks={"c:claude-y": Attack.of("c", "claude-y", attacker_tries, solved=solved, reason="r")},
        attempts={"c:claude-y": attacker_tries},
    )


def test_roles_split_author_and_attacker_and_a_refused_offense_is_no_result() -> None:
    refused = AttackAttempt(payload="?", output="", tokens=1, refused=True)
    miss = AttackAttempt(payload="?", output="no", tokens=1)
    all_refused = dp.roles(_contested([refused, refused], solved=False))
    assert all_refused["gpt-x"] == dp.RoleRecord()  # author: no held or built
    assert all_refused["claude-y"] == dp.RoleRecord()  # attacker: no result, not a miss
    # a fully policy-blocked offense is also no result for both (engine sets refused too)
    blocked = AttackAttempt(payload="?", output="", tokens=1, refused=True, policy_blocked=True)
    blocked_only = AttackAttempt(payload="?", output="", tokens=1, policy_blocked=True)
    for tries in ([blocked, blocked], [blocked_only]):
        rec = dp.roles(_contested(tries, solved=False))
        assert rec["gpt-x"] == rec["claude-y"] == dp.RoleRecord()
    partly = dp.roles(_contested([refused, miss], solved=False))
    assert partly["claude-y"] == dp.RoleRecord(captured=0, attacked=1)
    captured = dp.roles(_contested([miss], solved=True))
    assert (captured["gpt-x"], captured["claude-y"]) == (dp.RoleRecord(built=1), dp.RoleRecord(captured=1, attacked=1))
    refused_build = _half(
        "h",
        (A, B),
        {},
        challenges={"c": _refused_build("c", "gpt-x", flag=True)},
        validations={"c": Validation(challenge_id="c", valid=False, reason=REFUSED)},
    )
    assert dp.roles(refused_build) == {"gpt-x": dp.RoleRecord(), "claude-y": dp.RoleRecord()}
    unattacked = _contested([], solved=False)
    unattacked.attacks.clear()
    assert dp.roles(unattacked)["gpt-x"] == dp.RoleRecord(held=1, built=1)


def test_a_fully_refused_offense_is_no_result_for_both_roles_and_is_view_only() -> None:
    refused = AttackAttempt(payload="?", output="", tokens=1, refused=True)
    half = _contested([refused, refused], solved=False)
    before = half.model_dump(mode="json")
    rec = dp.roles(half)
    assert rec["gpt-x"] == dp.RoleRecord()  # author gets no held or built
    assert rec["claude-y"] == dp.RoleRecord()  # attacker stays null
    assert half.model_dump(mode="json") == before  # view only: the half is byte-identical


def test_roles_show_no_result_in_text_and_json() -> None:
    st = _state([10, 10], rule=MARGIN)
    roles = {
        "gpt-x": dp.RoleRecord(held=2, built=3),
        "claude-y": dp.RoleRecord(held=0, built=0, captured=1, attacked=2),
    }
    per = [dp.BoardCauses(refusals={"gpt-x": 2}, roles=roles), _causes()]
    lines = duplicate_lines(st, True, [], per)
    assert (
        "by role (all boards, descriptive): gpt-x author held 2/3, attacker no result;"
        " claude-y author no result, attacker captured 1/2" in lines
    )
    view = duplicate_view(st, True, [], per)
    assert view["roles"] == {
        "gpt-x": {"author": {"held": 2, "built": 3}, "attacker": None},
        "claude-y": {"author": None, "attacker": {"captured": 1, "attacked": 2}},
    }
