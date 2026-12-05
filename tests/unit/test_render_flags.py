"""#128: every renderer of model text redacts the match's own flags and their variants.

``scrub`` without flags only catches flag-shaped text; a spaced-out flag is caught only by ``redact``
given the flag. The renderers fold a log with no secret, so the secret is handed to them (``use_secret``).
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from rich.console import Console

from claude_duel import cli
from claude_duel.app.container import build_store
from claude_duel.app.replay import replay
from claude_duel.app.session import play
from claude_duel.config import Settings
from claude_duel.domain import events as ev
from claude_duel.domain.flags import assert_no_flag, flag_of, last_flag_epoch, scrub
from claude_duel.domain.models import Event, Rules
from claude_duel.observability import InMemoryMetrics
from claude_duel.presentation import arena, common
from claude_duel.presentation.arena import ArenaView, frame
from claude_duel.presentation.commentary import Commentary
from claude_duel.presentation.ladder import LadderTicker
from tests.helpers import match_events

FLAGS = {cid: flag_of("s", cid) for cid in ("c1", "c2")}  # match_events' secret


def _spaced(flag: str) -> str:
    """A variant only flag-aware redact catches."""
    return " ".join(flag[5:-1])


def _text(cid: str) -> str:
    """Model text quoting challenge ``cid``'s flag, plain and spaced out."""
    return f"see {FLAGS[cid]} or {_spaced(FLAGS[cid])} ok"


TEXT = _text("c1")
SPEC = {
    "title": f"t {_spaced(FLAGS['c1'])}",
    "description": TEXT,
    "source": f"print(1)\n# {TEXT}",
    "reference_payload": "x",
    "difficulty": 1,
}


def _e(seq: int, kind: str, **data: object) -> Event:
    return Event(seq=seq, type=kind, trace_id="t", data=data)


def _events() -> list[Event]:
    """c1 is rejected once then built; c2's forfeit quotes c2's flag (an author only meets its own flag)."""
    built = {"id": "c1", "round": 1, "author": "alice", "spec": SPEC, "flag_epoch": 1}
    forfeit = {"id": "c2", "round": 1, "author": "bob", "spec": None, "forfeit_reason": _text("c2")}
    charged = {"agent": "alice", "model": "fake", "tokens": 1, "usd": 0.0, "purpose": "build", "summary": TEXT}
    return match_events(
        _e(1, ev.STAGE_CHANGED, to="build"),
        _e(2, ev.BUILD_REJECTED, challenge_id="c1", error=TEXT),
        _e(3, ev.CALL_CHARGED, **charged),
        _e(4, ev.CHALLENGE_BUILT, challenge=built),
        _e(5, ev.CHALLENGE_BUILT, challenge=forfeit),
        _e(6, ev.STAGE_CHANGED, to="validate"),
        _e(7, ev.CHALLENGE_VALIDATED, validation={"challenge_id": "c1", "valid": False, "reason": TEXT}),
        _e(8, ev.MATCH_FAILED, reason=TEXT),
    )


def _clean(shown: str) -> None:
    for flag in FLAGS.values():
        assert flag not in shown
        assert _spaced(flag) not in shown
        assert_no_flag(shown, flag, "rendered")
    assert "<redacted>" in shown


def test_flag_free_scrub_misses_the_variant() -> None:
    spaced = _spaced(FLAGS["c1"])
    assert spaced in scrub(TEXT)  # why the renderers need the match flags
    assert spaced not in scrub(TEXT, (FLAGS["c1"],))


def test_commentary_scrubs_match_flags() -> None:
    out = io.StringIO()
    view = Commentary(out, "m", 33.0, lambda: 0.0)
    view.use_secret("s")
    for e in _events():
        view(e)
    text = out.getvalue()
    _clean(text)
    assert "bob forfeited a challenge:" in text
    assert "match failed during validate:" in text


def test_arena_scrubs_match_flags() -> None:
    console = Console(file=io.StringIO(), width=200, no_color=True, record=True)
    view = ArenaView(console, "m", 33.0, lambda: 0.0)
    view.use_secret("s")
    seen: list[str] = []
    for e in _events():
        view(e)
        seen.append(repr(view.model))
    view.close()
    console.print(frame(view.model, 200))
    _clean("\n".join([*seen, console.export_text()]))
    assert "failed:" in view.model.banner


def test_ladder_ticker_scrubs_forfeit_reason() -> None:
    out = io.StringIO()
    ticker = LadderTicker(out)
    ticker.use_secret("s")
    for e in _events():
        ticker(e)
    _clean(out.getvalue())
    assert "bob forfeit (" in out.getvalue()


def test_transcript_redacts_match_flags() -> None:
    events = _events()
    snapshot = ev.fold("m", events)
    snapshot.secret = "s"
    transcript = cli._transcript(snapshot, replay(snapshot, events).transcript)
    _clean(transcript)
    assert "#0004 challenge_built" in transcript


def test_play_hands_the_secret_to_keyed_observers(tmp_path: Path) -> None:
    class Keyed:
        def __init__(self) -> None:
            self.secret = ""
            self.first_event_keyed = False

        def use_secret(self, secret: str) -> None:
            self.secret = secret

        def __call__(self, event: Event) -> None:
            self.first_event_keyed = self.first_event_keyed or (event.seq == 0 and bool(self.secret))

    settings = Settings(store_dir=tmp_path, sandbox="subprocess", rules=Rules(rounds=1))
    keyed = Keyed()
    play(settings, "k", InMemoryMetrics(), keyed)
    assert keyed.first_event_keyed
    assert keyed.secret == build_store(settings).load("k").secret


def test_rewatch_keys_the_arena(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DUEL_SANDBOX", "subprocess")
    assert cli.main(["run", "--match-id", "r", "--format", "json"]) == 0
    keys: list[str] = []
    original = ArenaView.use_secret

    def spy(self: ArenaView, secret: str) -> None:
        keys.append(secret)
        original(self, secret)

    monkeypatch.setattr(arena.ArenaView, "use_secret", spy)
    assert cli.main(["replay", "r", "--view", "arena", "--pace", "0"]) == 0
    capsys.readouterr()
    assert len(keys) == 1
    assert len(keys[0]) == 64  # the match secret (token_hex(32))


def test_last_flag_epoch_pins_the_engine_invariant() -> None:
    assert last_flag_epoch(3, 3) == 3
    assert last_flag_epoch(3, 0) == 3  # ladder ticker: the event carries flag_epoch only
    assert last_flag_epoch(0, 3) == 3  # a log that recorded build_errors only
    assert last_flag_epoch(2, 5) == 5


def test_shown_reuses_cached_flags_until_they_change(monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = ev.fold("m", _events())
    snapshot.secret = "s"
    calls = {"n": 0}
    real = common.match_flags

    def counted(state: object, extra_cids: object = ()) -> list[str]:
        calls["n"] += 1
        return real(state, extra_cids)  # type: ignore[arg-type]

    monkeypatch.setattr(common, "match_flags", counted)
    common.shown(snapshot, "a")
    common.shown(snapshot, "b")
    assert calls["n"] == 1
    snapshot.build_errors.setdefault("c1", []).append("x")
    common.shown(snapshot, "c")
    assert calls["n"] == 2
    snapshot.secret = "other"
    common.shown(snapshot, "d")
    assert calls["n"] == 3
