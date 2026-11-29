"""S19-1 regression: under accounting="arena" a kept timeout folds its reservation into match usage in arena units
(request bytes / 4 in, max_tokens out at the vendor's ratio), like call_charged, not vendor tokens. No model calls."""

from __future__ import annotations

import contextlib

from claude_duel.adapters.providers.fake import FakeProvider
from claude_duel.adapters.sandbox.subprocess_sandbox import SubprocessSandbox
from claude_duel.adapters.store.ledger import FileSpendLedger
from claude_duel.app.budget import DEFAULT_PRICES, BudgetLimits, CostBudget
from claude_duel.app.engine import MatchEngine
from claude_duel.domain import arena_units
from claude_duel.domain import events as ev
from claude_duel.domain.errors import ProviderTimeoutError
from claude_duel.domain.models import AgentSpec, MatchState, Rules, SandboxLimits
from claude_duel.observability import InMemoryMetrics
from claude_duel.ports import Completion, CompletionRequest
from tests.helpers import any_source


class StallOnce:
    """Time out once, then delegate, so a kept timeout and a charge share one request."""

    name = "fake"

    def __init__(self, inner: FakeProvider) -> None:
        self._inner = inner
        self.requests: list[CompletionRequest] = []
        self._n = 0

    def complete(self, request: CompletionRequest) -> Completion:
        self.requests.append(request)
        self._n += 1
        if self._n == 1:
            raise ProviderTimeoutError("anthropic timeout")
        return self._inner.complete(request)


class Stalls:
    name = "fake"

    def __init__(self) -> None:
        self.requests: list[CompletionRequest] = []

    def complete(self, request: CompletionRequest) -> Completion:
        self.requests.append(request)
        raise ProviderTimeoutError("anthropic timeout")


def _run(accounting: str, store, event_log, store_root, mid: str):  # type: ignore[no-untyped-def]
    prices = {**DEFAULT_PRICES, "fake-1": (1.0, 5.0)}
    limits = BudgetLimits(match_max_usd=5.0, run_max_usd=5.0, run_max_calls=10_000)
    agents = (AgentSpec(name="alice", model="fake-1", provider="anthropic"), AgentSpec(name="bob", model="fake-1"))
    rules = Rules(rounds=1, challenges_per_round=1, accounting=accounting, arena_ratio={"anthropic": 0.63})
    state = MatchState(match_id=mid, secret="s" * 64, agents=agents, rules=rules, limits=SandboxLimits())
    alice = Stalls()
    eng = MatchEngine(
        {"alice": alice, "bob": FakeProvider(skill=3)},
        SubprocessSandbox(any_source),
        store,
        event_log,
        InMemoryMetrics(),
        CostBudget(limits, FileSpendLedger(store_root / f"{mid}.jsonl"), prices),
        {"alice": "fake-1", "bob": "fake-1"},
    )
    with contextlib.suppress(ProviderTimeoutError):
        eng.run(state)
    kept = [ev.CallTimedOut.model_validate(e.data) for e in event_log.read(mid) if e.type == ev.CALL_TIMED_OUT]
    return alice, kept, store.load(mid)


def test_kept_timeouts_count_arena_units(store, event_log, store_root) -> None:  # type: ignore[no-untyped-def]
    alice, kept, final = _run("arena", store, event_log, store_root, "arena-1")
    assert kept
    assert len(kept) == len(alice.requests)
    want = []
    for r in alice.requests:
        unit_in, unit_out = arena_units.units(
            arena_units.request_bytes(r.system, r.prompt, r.json_schema), r.max_tokens, 0.63
        )
        want.append(unit_in + unit_out)
    assert [k.tokens for k in kept] == want
    assert final.usage_by_agent["alice"].tokens == sum(want)
    assert final.usage_by_agent["alice"].clock_tokens == 0  # the token clock still ignores kept timeouts


def test_vendor_accounting_keeps_vendor_tokens(store, event_log, store_root) -> None:  # type: ignore[no-untyped-def]
    alice, kept, _final = _run("vendor", store, event_log, store_root, "vendor-1")
    assert kept
    assert all(k.tokens > r.max_tokens for k, r in zip(kept, alice.requests, strict=True))  # reserved input + output


def test_timeout_and_charge_share_units_in(store, event_log, store_root) -> None:  # type: ignore[no-untyped-def]
    prices = {**DEFAULT_PRICES, "fake-1": (1.0, 5.0)}
    limits = BudgetLimits(match_max_usd=5.0, run_max_usd=5.0, run_max_calls=10_000)
    agents = (AgentSpec(name="alice", model="fake-1", provider="anthropic"), AgentSpec(name="bob", model="fake-1"))
    rules = Rules(rounds=1, challenges_per_round=1, accounting="arena", arena_ratio={"anthropic": 0.63})
    mid = "arena-share"
    state = MatchState(match_id=mid, secret="s" * 64, agents=agents, rules=rules, limits=SandboxLimits())
    alice = StallOnce(FakeProvider(skill=3))
    eng = MatchEngine(
        {"alice": alice, "bob": FakeProvider(skill=3)},
        SubprocessSandbox(any_source),
        store,
        event_log,
        InMemoryMetrics(),
        CostBudget(limits, FileSpendLedger(store_root / f"{mid}.jsonl"), prices),
        {"alice": "fake-1", "bob": "fake-1"},
    )
    eng.run(state)
    r = alice.requests[0]
    reserved_in, reserved_out = arena_units.units(
        arena_units.request_bytes(r.system, r.prompt, r.json_schema), r.max_tokens, 0.63
    )
    kept = [ev.CallTimedOut.model_validate(e.data) for e in event_log.read(mid) if e.type == ev.CALL_TIMED_OUT]
    charged = [e.data for e in event_log.read(mid) if e.type == ev.CALL_CHARGED and e.data.get("agent") == "alice"]
    assert kept
    assert charged
    assert charged[0]["units_in"] == reserved_in
    assert kept[0].tokens == reserved_in + reserved_out
