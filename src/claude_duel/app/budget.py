"""Cost circuit breaker.

Caps: per match (persisted in state), per run (this process only), and lifetime (the shared
ledger, re-read before every call so concurrent processes see each other's spend). Concurrent
processes can each overshoot the lifetime cap by at most one in-flight call.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, model_validator

from claude_duel.domain.errors import BudgetExceededError, ConfigError, MatchCapError
from claude_duel.domain.models import MatchState
from claude_duel.domain.vendors import VENDORS
from claude_duel.ports import CHAT_MODELS, RESPONSES_MODELS, Completion, CompletionRequest, ReplyStore, SpendLedger

# USD per 1M tokens (input, output). This is also the model allowlist (low/medium-tier only). It is code-defined
# and deliberately not configurable: a config that could add models or lower prices would bypass the spend caps.
FAKE_MODEL = "fake-1"
# (input, output) $/Mtok, and for OpenAI rows with pinned cache prices
# (input, output, cache_read_mult, cache_write_mult).
# OpenAI prompt caching (https://developers.openai.com/api/docs/guides/prompt-caching): a cache write (default
# 30-minute lifetime) bills 1.25x the uncached input rate; a cache read bills 0.1x on gpt-5.6-sol, gpt-6-luna and
# gpt-6-astra, and 0.05x on the gpt-6.1 and gpt-6.2 lines. The multipliers replace the input rate, they are not an
# extra fee. Older mini/nano rows have no pinned cache rate, so they are 2-tuples and any cache tokens bill as
# uncached input (never undercounts). Anthropic rows stay 2-tuples (no cache billing in the ledger yet).
CACHE_WRITE_MULT = 1.25  # the pinned OpenAI write multiplier, used in the OpenAI 4-tuples below
DEFAULT_PRICES: dict[str, tuple[float, ...]] = {
    FAKE_MODEL: (0.0, 0.0),
    "gpt-5-nano": (0.05, 0.40),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-4.1-mini": (0.40, 1.60),
    # Current lineups, standard (non-batch, short-context, global) list prices as of 2026-10-22:
    # https://docs.anthropic.com/en/docs/about-claude/pricing and https://platform.openai.com/docs/pricing
    "claude-haiku-5-5": (0.10, 0.50),  # prompts up to 100k tokens; arena prompts are far below that
    "gpt-6-luna": (0.10, 0.50, 0.1, CACHE_WRITE_MULT),
    "claude-sonnet-5-5": (2.00, 10.00),
    "gpt-6.1-sol": (2.00, 10.00, 0.05, CACHE_WRITE_MULT),
    "claude-opus-5-5": (4.00, 20.00),
    "gpt-5.6-sol": (4.00, 20.00, 0.1, CACHE_WRITE_MULT),
    "claude-fable-5-1": (10.00, 50.00),
    "claude-fable-5-2": (8.00, 40.00),  # standard list, 2026-11-13, same Anthropic pricing URL
    "gpt-6-astra": (10.00, 50.00, 0.1, CACHE_WRITE_MULT),
    # Standard list, 2026-11-19, https://developers.openai.com/api/docs/pricing (per-model pages agree)
    "gpt-6.1-terra": (1.00, 5.00, 0.05, CACHE_WRITE_MULT),
    "gpt-6.2-sol": (2.00, 10.00, 0.05, CACHE_WRITE_MULT),
    "gpt-6.2-astra": (8.00, 40.00, 0.05, CACHE_WRITE_MULT),
}
# Top-tier models (#10): priced and allowlisted, but refused unless a config sets ``allow_premium = true``,
# so a typo or a default can never start a costly match. The spend caps still apply on top.
PREMIUM: frozenset[str] = frozenset(
    {
        "claude-sonnet-5-5",
        "gpt-6.1-sol",
        "claude-opus-5-5",
        "gpt-5.6-sol",
        "claude-fable-5-1",
        "claude-fable-5-2",
        "gpt-6-astra",
        "gpt-6.1-terra",
        "gpt-6.2-sol",
        "gpt-6.2-astra",
    }
)


POLICY_BLOCKS_TO_PAUSE = 2  # the 2nd cyber_policy block from one vendor in a ladder step pauses the ladder (S18-5)


def vendor_of(model: str) -> str:
    if model == FAKE_MODEL:
        return "fake"
    return next((v.name for v in VENDORS.values() if model.startswith(v.model_prefix)), "unknown")


def list_rates(row: tuple[float, ...]) -> tuple[float, float]:
    """Uncached input and output $/Mtok from a ``DEFAULT_PRICES`` row (2- or 4-tuple)."""
    return row[0], row[1]


def cache_mults(row: tuple[float, ...]) -> tuple[float, float] | None:
    """(read_mult, write_mult) when the row prices cache traffic; otherwise cache tokens bill as uncached input."""
    return (row[2], row[3]) if len(row) >= 4 else None


def worst_input_rate(model: str, pin: float, prices: Mapping[str, tuple[float, ...]] | None = None) -> float:
    """$/Mtok for a worst-case input token: a cache write at the row's write multiplier, else the uncached rate."""
    m = cache_mults((prices or DEFAULT_PRICES)[model])
    return pin * m[1] if m else pin


def check_model_allowed(model: str, allow_premium: bool = False) -> None:
    if model not in DEFAULT_PRICES:
        raise ConfigError(f"model {model!r} is not in the allowlist: {sorted(DEFAULT_PRICES)}")
    if vendor_of(model) == "openai" and not model.startswith(RESPONSES_MODELS) and model not in CHAT_MODELS:
        raise ConfigError(f"model {model!r} has no OpenAI route (neither /responses nor the chat allowlist)")
    if model in PREMIUM and not allow_premium:
        raise ConfigError(f"model {model!r} is premium; set allow_premium = true in the config to use it")


class BudgetLimits(BaseModel):
    model_config = ConfigDict(frozen=True)
    match_max_calls: int = Field(default=80, ge=1)
    match_max_tokens: int = Field(default=150_000, ge=1)
    match_max_usd: float = Field(default=0.25, gt=0)
    run_max_calls: int = Field(default=200, ge=1)
    run_max_usd: float = Field(default=0.50, gt=0)
    lifetime_max_usd: float = Field(default=33.0, gt=0)
    key_limit_usd: float = Field(default=50.0, gt=0, description="key's hard limit; must be >= lifetime_max_usd")

    @model_validator(mode="after")
    def _ceiling_under_key_limit(self) -> BudgetLimits:
        if self.lifetime_max_usd > self.key_limit_usd:
            raise ValueError("lifetime_max_usd must not exceed key_limit_usd")
        return self


RUN_OVERRIDE_CEILING_USD = 2.00  # hard top for ``--run-max-usd``; code-defined, not configurable


class RunOverride(BaseModel):
    """A per-invocation raise of ``run_max_usd`` (``duel experiment``); defaults never change."""

    model_config = ConfigDict(frozen=True)
    field: str = "run_max_usd"
    default: float
    value: float
    reason: str
    ceiling: float = RUN_OVERRIDE_CEILING_USD


def make_override(limits: BudgetLimits, field: str, value: float, reason: str, spent: float) -> RunOverride:
    """Check every guard rail; raise ``ConfigError`` before any call is made."""
    if field != "run_max_usd":
        raise ConfigError(f"budget override: only run_max_usd may be overridden, not {field!r}")
    if not reason.strip():
        raise ConfigError("budget override: --override-reason is required")
    if not math.isfinite(value):  # NaN would pass every comparison below and disable the run cap
        raise ConfigError(f"budget override: {value!r} is not a finite amount")
    if value > RUN_OVERRIDE_CEILING_USD:
        raise ConfigError(f"budget override: {value:.2f} exceeds the ceiling {RUN_OVERRIDE_CEILING_USD:.2f}")
    if value < limits.run_max_usd:
        raise ConfigError(f"budget override: {value:.2f} is below the default {limits.run_max_usd:.2f}")
    if spent + value > limits.lifetime_max_usd:
        raise ConfigError(
            f"budget override: lifetime spent ${spent:.2f} + {value:.2f} exceeds ${limits.lifetime_max_usd:.2f}"
        )
    return RunOverride(field=field, default=limits.run_max_usd, value=value, reason=reason.strip())


@dataclass(frozen=True)
class SpendCap:
    """A spend ceiling over every match whose id starts with ``prefix``, read from the shared ledger."""

    label: str
    prefix: str
    max_usd: float


class CostBudget:
    def __init__(
        self,
        limits: BudgetLimits,
        ledger: SpendLedger,
        prices: Mapping[str, tuple[float, ...]],
        override: RunOverride | None = None,
        replies: ReplyStore | None = None,
    ) -> None:
        self.limits = limits
        self.override = override
        self._ledger = ledger
        self._replies = replies  # None: attempts are not made resumable (no reply is kept)
        self._prices = prices
        self.run_calls = 0
        self.run_usd = 0.0
        # Hard stops: a call whose worst case (its reservation) could take a prefix's spend past its cap is never
        # made. The caller sets these per ladder step; empty means none.
        self.hard_caps: tuple[SpendCap, ...] = ()
        self._reserved: dict[str, tuple[int, int]] = {}  # reservation id -> (input, output) tokens it covers
        # cyber_policy blocks per vendor in this scope. The rule applies to every match: the first attack block is a
        # spent try, the POLICY_BLOCKS_TO_PAUSE-th (or any non-attack block) stops the match so a limited org is not
        # called again (S18-5). play_ladder resets this per step; outside a ladder the count is per process.
        self.policy_blocks: dict[str, int] = {}

    def reset_policy_blocks(self) -> None:
        self.policy_blocks = {}

    def policy_block(self, model: str) -> int:
        """Count one cyber_policy block against ``model``'s vendor; returns that vendor's count in this scope."""
        vendor = vendor_of(model)
        self.policy_blocks[vendor] = self.policy_blocks.get(vendor, 0) + 1
        return self.policy_blocks[vendor]

    def cost(self, model: str, completion: Completion) -> float:
        """Uncached input at the input rate; OpenAI cache reads and writes (subsets of ``input_tokens``) at their own
        rates; output at the output rate."""
        pin, pout = list_rates(self._prices[model])
        total = max(completion.input_tokens, 0)
        # S20-3: both are subsets of input_tokens. Writes are dearer, so they take priority when the counts overlap.
        written = min(max(completion.cache_write_tokens, 0), total)
        cached = min(max(completion.cached_input_tokens, 0), total - written)
        plain = total - cached - written
        read, write = cache_mults(self._prices[model]) or (1.0, 1.0)
        tokens_in = plain + cached * read + written * write
        return (tokens_in * pin + completion.output_tokens * pout) / 1_000_000

    def check_lifetime(self) -> None:
        spent = self._ledger.total_usd()
        if spent >= self.limits.lifetime_max_usd:
            raise BudgetExceededError(
                f"budget exceeded: lifetime spend ${spent:.4f}/${self.limits.lifetime_max_usd}; refusing new work"
            )

    def check(self, state: MatchState) -> None:
        """Raise before a call that would start above any cap."""
        u, lim = state.usage, self.limits
        for limit, spent, cap in (
            ("match_calls", u.calls, lim.match_max_calls),
            ("match_tokens", u.tokens, lim.match_max_tokens),
            ("match_usd", u.usd, lim.match_max_usd),
        ):
            if spent >= cap:
                raise MatchCapError(limit, spent, cap)  # terminal CAPPED, never resumable (ADR 0014)
        breaches = [  # run and lifetime caps stay resumable failures
            (self.run_calls >= lim.run_max_calls, f"run calls {self.run_calls}/{lim.run_max_calls}"),
            (self.run_usd >= lim.run_max_usd, f"run cost ${self.run_usd:.4f}/${lim.run_max_usd}"),
        ]
        for hit, what in breaches:
            if hit:
                raise BudgetExceededError(f"budget exceeded: {what}")
        self.check_lifetime()

    def reserve(self, match_id: str, model: str, request: CompletionRequest, key: str | None = None) -> str:
        """Ledger the worst case before the call: every request character (system, prompt, answer schema, plus a
        fixed framing allowance) as an input token, and ``max_tokens`` out. The hard caps are checked against the
        ledger under the same lock as the append (``SpendLedger.reserve``)."""
        pin, pout = list_rates(self._prices[model])
        tokens_in = reserved_input_tokens(request)
        usd = tokens_in * worst_input_rate(model, pin, self._prices) / 1_000_000 + request.max_tokens * pout / 1_000_000
        caps = [(c.label, c.prefix, c.max_usd) for c in self.hard_caps]
        rid = self._ledger.reserve(match_id, model, usd, caps=caps, key=key)
        self._reserved[rid] = (tokens_in, request.max_tokens)
        return rid

    def release(self, match_id: str, model: str, reservation: str) -> None:
        """The call failed without a charge: cancel its reservation."""
        self._reserved.pop(reservation, None)
        self._ledger.record(match_id, model, 0, 0.0, settles=reservation)

    def keep(self, match_id: str, model: str, reservation: str) -> tuple[int, float]:
        """The call timed out: vendors generally bill tokens generated after the client gave up, so settle its
        reservation at the full reserved worst case instead of $0, and count it against the run caps. Returns the
        kept (tokens, usd) so the engine can fold them into the match's usage (S18-1)."""
        tokens_in, tokens_out = self._reserved.pop(reservation, (0, 0))
        pin, pout = list_rates(self._prices[model])
        usd = tokens_in * worst_input_rate(model, pin, self._prices) / 1_000_000 + tokens_out * pout / 1_000_000
        self.run_calls += 1
        self.run_usd += usd
        self._ledger.record(match_id, model, tokens_in + tokens_out, usd, settles=reservation)
        return tokens_in + tokens_out, usd

    def settled(self, key: str) -> Completion | None:
        """The reply of an attempt already charged under ``key`` (a resume after a crash before its event)."""
        if self._replies is None or not self._ledger.charged(key):
            return None  # a kept reply without its charge line was never paid for: call again
        reply = self._replies.get(key)
        return Completion.model_validate(reply) if reply is not None else None

    def forget(self, key: str) -> None:
        if self._replies is not None:
            self._replies.forget(key)

    def recount(self, model: str, completion: Completion) -> float:
        """Count a reused, already-ledgered reply against this process's run caps; return its cost."""
        usd = self.cost(model, completion)
        self.run_calls += 1
        self.run_usd += usd
        return usd

    def charge(
        self,
        match_id: str,
        model: str,
        completion: Completion,
        reservation: str | None = None,
        key: str | None = None,
    ) -> float:
        """Count the call against the run caps and the shared ledger; return its cost in USD. Then, after the charge
        is durable: a reply bigger than its reservation is rejected, and a hard cap passed by the settled total stops
        the run (both raise ``BudgetExceededError``; the money is already counted, so nothing is under-reported)."""
        usd = self.recount(model, completion)
        bound = self._reserved.pop(reservation, None) if reservation else None
        over = bound is not None and (completion.input_tokens > bound[0] or completion.output_tokens > bound[1])
        if key and not over and self._replies is not None:  # an over-size reply is not reused
            self._replies.keep(key, completion.model_dump(mode="json"))  # durable before the charge line
        # Every call is ledgered, $0 included, so mispriced or free models stay visible.
        self._ledger.record(match_id, model, completion.total_tokens, usd, settles=reservation, key=key)
        if over and bound is not None:
            raise BudgetExceededError(
                f"budget exceeded: the provider reported {completion.input_tokens} in / {completion.output_tokens} out"
                f" tokens, more than the reserved {bound[0]} / {bound[1]}; the call is charged and its reply rejected"
            )
        for cap in self.hard_caps:
            spent = self._ledger.spent_usd(cap.prefix)
            if spent > cap.max_usd:
                raise BudgetExceededError(
                    f"hard stop: {cap.label} settled spend ${spent:.4f} > ${cap.max_usd:.2f}; stopping after this call"
                )
        return usd


REQUEST_FRAMING_TOKENS = 64  # vendor role and message framing around a request, counted as input in the reservation


def reserved_input_tokens(request: CompletionRequest) -> int:
    """Worst-case input tokens for a request: one per character (a token is never shorter than one character for
    the text vendors bill) of system, prompt and answer schema, plus the framing allowance."""
    schema = len(json.dumps(request.json_schema)) if request.json_schema else 0
    return len(request.system) + len(request.prompt) + schema + REQUEST_FRAMING_TOKENS
