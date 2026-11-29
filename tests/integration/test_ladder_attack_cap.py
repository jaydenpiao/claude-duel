"""Pilot run 3 (2026-11-28): one vendor-neutral attack cap for every model. The ladder preset's try floor, minimum
stake and stake pool are sized from it, and the real-model ladder plans send it. $0, fake providers."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from claude_duel.adapters.providers.fake import FakeProvider
from claude_duel.domain.models import AgentSpec, CallCaps, MatchState, SandboxLimits
from claude_duel.domain.modes import LADDER_ATTACK_CAP, LADDER_MAX_ATTEMPTS, LADDER_TRY_INPUT, LADDER_TRY_UNITS, preset
from claude_duel.ports import Completion, CompletionRequest

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
REAL_PLANS = ("ladder-final", "ladder-pilot", "ladder-pilot-self", "ladder-control-200")


def test_the_ladder_preset_is_sized_from_the_attack_cap() -> None:
    rules = preset("ladder")
    assert rules.ledger is not None
    assert rules.max_attempts == LADDER_MAX_ATTEMPTS
    assert LADDER_TRY_UNITS == LADDER_ATTACK_CAP + LADDER_TRY_INPUT
    assert rules.ledger.min_try_units == LADDER_TRY_UNITS  # a try always has its prompt plus a full cap of room
    assert rules.ledger.min_alloc == LADDER_TRY_UNITS  # so every non-zero stake funds one full try
    assert rules.ledger.attack_tokens == LADDER_MAX_ATTEMPTS * LADDER_TRY_UNITS


@pytest.mark.parametrize("plan", REAL_PLANS)
def test_real_model_plans_send_the_ladder_attack_cap(plan: str) -> None:
    caps = tomllib.loads((EXAMPLES / f"{plan}.toml").read_text())["caps"]
    assert caps["attack"] == LADDER_ATTACK_CAP
    assert caps["max_attempts"] == LADDER_MAX_ATTEMPTS


class Recorder:
    """Stakes the minimum and records every attack request's max_tokens; the replies use 100 output tokens."""

    name = "fake"

    def __init__(self, stake: int) -> None:
        self.fake, self.stake = FakeProvider(skill=0), stake
        self.attack_max: list[int] = []

    def complete(self, request: CompletionRequest) -> Completion:
        out = self.fake.complete(request)
        if request.purpose == "allocate":
            return out.model_copy(update={"text": json.dumps({"stakes": [self.stake], "keystone": 0})})
        if request.purpose == "attack":
            self.attack_max.append(request.max_tokens)
            return out.model_copy(update={"output_tokens": 100})
        return out


def test_a_minimum_stake_gets_full_cap_tries_until_the_floor(make_engine) -> None:  # type: ignore[no-untyped-def]
    rules = preset("ladder").model_copy(
        update={"call_caps": CallCaps(build=24_000, allocate=2_000, attack=LADDER_ATTACK_CAP)}
    )
    assert rules.ledger is not None
    agents = (AgentSpec(name="alice", model="fake-1"), AgentSpec(name="bob", model="fake-1"))
    state = MatchState(match_id="cap", secret="s" * 64, agents=agents, rules=rules, limits=SandboxLimits())
    alice, bob = Recorder(rules.ledger.min_alloc), Recorder(rules.ledger.attack_tokens)
    state = make_engine({"alice": alice, "bob": bob}).run(state)
    assert alice.attack_max
    assert bob.attack_max
    assert alice.attack_max[0] == LADDER_ATTACK_CAP  # never cut below the cap by the stake
    assert all(m == LADDER_ATTACK_CAP for m in bob.attack_max)  # the full pool: every try at the full cap
    assert len(alice.attack_max) == 1  # min stake less one try is under the floor: no cut-down second try
