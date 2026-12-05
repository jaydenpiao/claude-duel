"""Duplicate play end to end with fake agents ($0): mirrored halves, resume, verify, cap, CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from claude_duel.app import budget, container
from claude_duel.app.container import build_event_log, build_store
from claude_duel.app.duplicate import play_duplicate, run_calls_for, verify_duplicate
from claude_duel.cli import main
from claude_duel.config import Settings
from claude_duel.domain import duplicate as dp
from claude_duel.domain.events import initial_state
from claude_duel.domain.models import AgentSpec, Rules
from claude_duel.domain.modes import preset
from claude_duel.observability import InMemoryMetrics
from claude_duel.ports import Completion, CompletionRequest, LLMProvider, Metrics
from claude_duel.presentation.duplicate import duplicate_view

AGENTS = (AgentSpec(name="strong", skill=5), AgentSpec(name="weak", skill=0))
RULE = dp.DuplicateRule(boards_min=2, boards_max=4)


class Refusing:
    """Wraps the real provider and refuses every reply for one purpose (typed ``refused`` flag, ADR 0016)."""

    name = "refusing"

    def __init__(self, inner: LLMProvider, purpose: str) -> None:
        self.inner, self.purpose = inner, purpose

    def complete(self, request: CompletionRequest) -> Completion:
        if request.purpose == self.purpose:
            return Completion(text="", input_tokens=4, output_tokens=1, refused=True)
        return self.inner.complete(request)


def _weak_refuses(monkeypatch: pytest.MonkeyPatch, purpose: str = "attack") -> None:
    real = container.make_provider

    def make(agent: AgentSpec, settings: Settings, metrics: Metrics) -> LLMProvider:
        inner = real(agent, settings, metrics)
        return Refusing(inner, purpose) if agent.name == "weak" else inner

    monkeypatch.setattr(container, "make_provider", make)


def _cli_config(root: Path) -> Path:
    cfg = root / "duel.toml"
    cfg.write_text(
        f'store_dir = "{root}"\nsandbox = "subprocess"\n[rules]\nrounds = 1\n'
        '[[agents]]\nname = "strong"\nskill = 5\n[[agents]]\nname = "weak"\nskill = 0\n'
    )
    return cfg


def _settings(root: Path, agents: tuple[AgentSpec, AgentSpec] = AGENTS) -> Settings:
    return Settings(store_dir=root, sandbox="subprocess", rules=Rules(rounds=1), agents=agents)


def test_boards_mirror_seats_and_seeds_then_resume_and_verify(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    state = play_duplicate(settings, "d1", RULE, InMemoryMetrics())
    assert state.done()
    assert 2 <= len(state.boards) <= 4
    log = build_event_log(settings)
    for b in state.boards:
        first, second = (initial_state(m, log.read(m)[0]) for m in b.halves)
        assert [a.name for a in first.agents] == ["strong", "weak"]
        assert [a.name for a in second.agents] == ["weak", "strong"]
        assert first.seed == second.seed == dp.board_seed(state.seed, b.board_no)
    assert all(b.diff >= 0 for b in state.boards)
    again = play_duplicate(settings, "d1", dp.DuplicateRule(boards_min=8, boards_max=8), InMemoryMetrics())
    assert again.boards == state.boards  # resume keeps the saved rule; nothing is replayed or re-paid
    assert verify_duplicate(settings, "d1").consistent


def test_verify_flags_a_board_that_does_not_recompute(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    state = play_duplicate(settings, "d3", RULE, InMemoryMetrics())
    half = build_store(settings).load(state.boards[0].halves[0])
    half.scores = {"strong": 0, "weak": 99}
    build_store(settings).save(half)
    report = verify_duplicate(settings, "d3")
    assert not report.consistent
    assert "board 1: result" in report.mismatches


def test_cap_stops_before_a_board_that_could_pass_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(budget.DEFAULT_PRICES, budget.FAKE_MODEL, (1.0, 1.0))
    settings = _settings(tmp_path)
    first = play_duplicate(settings, "d4", dp.DuplicateRule(boards_min=1, boards_max=1), InMemoryMetrics())
    cost = first.boards[0].usd
    assert cost > 0
    rule = dp.DuplicateRule(boards_min=4, boards_max=4, match_max_usd=cost * 1.5)
    state = play_duplicate(settings, "d5", rule, InMemoryMetrics())
    assert state.capped
    assert len(state.boards) == 1
    assert state.spent_usd() <= rule.match_max_usd


def test_cli_prints_the_board_table_and_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # type: ignore[no-untyped-def]
    cfg = tmp_path / "duel.toml"
    cfg.write_text(
        f'store_dir = "{tmp_path}"\nsandbox = "subprocess"\n[rules]\nrounds = 1\n'
        '[[agents]]\nname = "strong"\nskill = 5\n[[agents]]\nname = "weak"\nskill = 0\n'
    )
    assert (
        main(["--config", str(cfg), "duplicate", "--duplicate-id", "c1", "--boards-min", "2", "--boards-max", "2"]) == 0
    )
    out = capsys.readouterr().out
    assert "duplicate c1: strong vs weak" in out
    assert "board 1:" in out
    assert "verified ✓" in out
    assert main(["--config", str(cfg), "duplicate", "--duplicate-id", "c1", "--format", "json"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["sides"] == ["strong", "weak"]
    assert view["verified"] is True
    assert len(view["boards"]) == 2


def test_projected_cap_abort_stops_a_fixed_match_at_board_4_and_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(budget.DEFAULT_PRICES, budget.FAKE_MODEL, (1.0, 1.0))
    settings = _settings(tmp_path)
    cost = play_duplicate(settings, "p0", dp.DuplicateRule(boards_min=1, boards_max=1), InMemoryMetrics()).boards[0].usd
    # each board ~1.5x what the cap allows per scheduled board: stop at board 4, not after spending most of the cap
    dear = dp.DuplicateRule(boards_min=12, boards_max=12, stop="none", match_max_usd=cost * 12 / 1.5)
    state = play_duplicate(settings, "p1", dear, InMemoryMetrics())
    assert (state.capped, state.cap_reason, len(state.boards)) == (True, "projected_over_cap", dp.PROJECT_FROM)
    assert state.result() == "capped"
    assert verify_duplicate(settings, "p1").consistent
    assert play_duplicate(settings, "p1", dear, InMemoryMetrics()).boards == state.boards  # same stop on resume
    fits = dp.DuplicateRule(boards_min=12, boards_max=12, stop="none", match_max_usd=cost * 12 * 1.3)
    full = play_duplicate(settings, "p2", fits, InMemoryMetrics())
    assert (full.capped, len(full.boards)) == (False, 12)


def test_a_12_board_duplicate_is_not_stopped_by_the_flat_run_call_cap(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert settings.budget.run_max_calls == 200  # the one-match default the 12-board run used to hit
    rule = dp.DuplicateRule(boards_min=12, boards_max=12, stop="none")
    assert run_calls_for(settings, rule).budget.run_max_calls == 2 * 12 * settings.budget.match_max_calls
    assert run_calls_for(settings, dp.DuplicateRule(boards_min=1, boards_max=1)).budget.run_max_calls == 200
    state = play_duplicate(settings, "rc12", rule, InMemoryMetrics())
    assert state.done()
    assert len(state.boards) == 12


@pytest.mark.parametrize(("weak", "strong"), [(1, 3), (0, 3)])
def test_the_stronger_fake_bot_wins_boards_in_ladder_mode(tmp_path: Path, weak: int, strong: int) -> None:
    """M64: the README demo (docs/duplicate.tape, skills 1 vs 3, ladder mode) must stay decisive. #315 silently
    turned the old 2 vs 3 demo into a 0-0 draw; this fails if a rules change does that again."""
    agents = (AgentSpec(name="ember", skill=weak), AgentSpec(name="frost", skill=strong))
    settings = Settings(store_dir=tmp_path, sandbox="subprocess", rules=preset("ladder"), agents=agents)
    state = play_duplicate(
        settings, "demo", dp.DuplicateRule(boards_min=2, boards_max=2, stop="none"), InMemoryMetrics()
    )
    assert any(b.diff < 0 for b in state.boards)  # frost (second agent) wins at least one board
    assert all(b.diff <= 0 for b in state.boards)  # and ember wins none


def test_refusals_reach_the_like_for_like_view_through_verify_and_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """M77: the real path (play, verify_duplicate, `duel duplicate`) feeds the refusal view, not hand-built causes."""
    _weak_refuses(monkeypatch)
    cfg = _cli_config(tmp_path)
    args = ["--config", str(cfg), "duplicate", "--duplicate-id", "r1", "--boards-min", "2", "--boards-max", "2"]
    assert main(args) == 0
    text = capsys.readouterr().out
    report = verify_duplicate(_settings(tmp_path), "r1")
    assert report.consistent
    assert len(report.causes_by_board) == 2  # one entry per board, both halves folded in
    per_board = [c.refusals.get("weak", 0) for c in report.causes_by_board]
    assert all(n > 0 for n in per_board)
    assert all(c.refusals.get("strong", 0) == 0 for c in report.causes_by_board)
    assert all(not c.policy_blocked for c in report.causes_by_board)
    assert (
        f"refusals: strong 0, weak {sum(per_board)} · build refusals: strong 0, weak 0"
        " · policy-blocked: strong 0, weak 0 · 2/2 boards" in text
    )
    assert "weak author held 0/8, attacker no result" in text  # refused offense: no result, not 0
    assert "like-for-like (descriptive, not a verdict): record 0-0-0 · 0 boards" in text
    assert main(["--config", str(cfg), "duplicate", "--duplicate-id", "r1", "--format", "json"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["refusals"] == {"strong": 0, "weak": sum(per_board)}
    assert view["policy_blocked"] == {"strong": 0, "weak": 0}
    assert (view["affected_boards"], view["refusal_dominated"]) == (2, True)
    assert view["like_for_like"] == {"descriptive": True, "boards": 0, "record": {"wins": 0, "losses": 0, "ties": 0}}
    assert "refused_boards" not in view
    assert view["roles"]["weak"] == {"author": {"held": 0, "counted": 8}, "attacker": None}


def test_build_refusals_reach_the_like_for_like_view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#352: a refused build is a typed flag on the challenge, makes its board unclean and is no author result."""
    _weak_refuses(monkeypatch, "build")
    settings = _settings(tmp_path)
    state = play_duplicate(settings, "rb", dp.DuplicateRule(boards_min=2, boards_max=2), InMemoryMetrics())
    report = verify_duplicate(settings, "rb")
    assert report.consistent
    assert [c.build_refusals for c in report.causes_by_board] == [{"weak": 4}, {"weak": 4}]  # 2 builds a half
    assert all(not c.refusals for c in report.causes_by_board)
    view = duplicate_view(state, report.consistent, report.mismatches, report.causes_by_board)
    assert view["build_refusals"] == {"strong": 0, "weak": 8}
    assert (view["affected_boards"], view["like_for_like"]["boards"]) == (2, 0)
    weak = view["roles"]["weak"]
    assert weak["author"] is None  # every build refused: no result, not 0
    assert weak["attacker"] is not None
