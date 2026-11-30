"""S19-3: a kept timeout (call_timed_out) is billed, so the live ladder spend and the synced call rows count it."""

from __future__ import annotations

import io

from claude_duel.app.sync import _call_row
from claude_duel.domain import events as ev
from claude_duel.domain.models import Event
from claude_duel.presentation.ladder import LadderTicker

CHARGED = {"agent": "a", "model": "m", "tokens": 30, "usd": 0.25, "input_tokens": 10, "output_tokens": 20}
TIMED_OUT = {"agent": "a", "model": "m", "tokens": 9000, "usd": 0.5, "elapsed_ms": 300_000, "purpose": "attack"}


def _e(seq: int, kind: str, data: dict[str, object]) -> Event:
    return Event(seq=seq, type=kind, trace_id="t", data=data)


def test_the_ticker_spend_includes_kept_timeouts() -> None:
    out = io.StringIO()
    ticker = LadderTicker(out)
    ticker(_e(0, ev.CALL_CHARGED, CHARGED))
    ticker(_e(1, ev.CALL_TIMED_OUT, TIMED_OUT))
    assert ticker.usd == 0.75
    assert ticker.counts["timed_out"] == 1
    assert "a attack timed out ($0.5000 kept)" in out.getvalue()


def test_a_kept_timeout_is_a_synced_call_row_with_no_in_out_split() -> None:
    row = _call_row("m1", "h", _e(1, ev.CALL_TIMED_OUT, TIMED_OUT))
    assert (row.tokens, row.input_tokens, row.output_tokens, row.usd, row.elapsed_ms) == (9000, 0, 0, 0.5, 300_000)
    charged = _call_row("m1", "h0", _e(0, ev.CALL_CHARGED, CHARGED))
    assert (charged.input_tokens, charged.output_tokens, charged.usd) == (10, 20, 0.25)
