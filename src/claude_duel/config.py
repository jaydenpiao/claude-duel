"""Configuration: TOML file, then DUEL_* env overrides. Secrets only from env."""

from __future__ import annotations

import os
import shlex
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator

from claude_duel.app.budget import FAKE_MODEL, BudgetLimits, check_model_allowed, vendor_of
from claude_duel.domain.errors import ConfigError
from claude_duel.domain.heat_bound import pin_heat_bound
from claude_duel.domain.models import RULES_VERSION, AgentSpec, Rules, SandboxLimits
from claude_duel.domain.modes import pin_opponent_heat, preset
from claude_duel.domain.tournament import TournamentRule
from claude_duel.domain.vendors import VENDORS
from claude_duel.sandbox_image import DEFAULT_IMAGE


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agents: tuple[AgentSpec, AgentSpec] = (AgentSpec(name="alice", skill=2), AgentSpec(name="bob", skill=3))
    rules: Rules = Rules()
    limits: SandboxLimits = SandboxLimits()
    sandbox: str = Field(default="auto", pattern="^(auto|docker|subprocess)$")
    store_dir: Path = Path(".duel")
    log_level: str = "INFO"
    seed: str | None = None  # match seed; default sha256(match_id)[:16]
    gate_model: str = "gpt-6-luna"  # the cheapest low-tier model; used only when rules.difficulty_gate
    budget: BudgetLimits = BudgetLimits()
    tournament: TournamentRule | None = None  # [tournament] entrants for `duel tournament` (#39)
    provider_timeout: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    provider_max_retries: int = Field(default=4, ge=0)
    provider_call_deadline: float = Field(default=120.0, gt=0, allow_inf_nan=False)  # seconds, retries included
    models: dict[str, str] = Field(default_factory=dict)  # vendor -> default model; TOML `<vendor>_model`
    api_keys: dict[str, SecretStr] = Field(default_factory=dict)  # vendor -> key, from env only (VENDORS)
    database_url: SecretStr | None = None  # DATABASE_URL: a duel_ingest login, for `duel sync` (ADR 0012)
    migrate_database_url: SecretStr | None = None  # MIGRATE_DATABASE_URL: schema owner, for migrate and --rebuild
    export_database_url: SecretStr | None = None  # EXPORT_DATABASE_URL: a duel_exporter login, for `duel export`
    allow_premium: bool = False  # top-tier models (budget.PREMIUM) are refused unless this is set (#10)
    docker_command: tuple[str, ...] = ("docker",)
    docker_image: str = DEFAULT_IMAGE
    metrics: str = Field(default="log", pattern="^(log|jsonl)$")  # jsonl: also append to <store>/metrics.jsonl
    docker_runtime: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_.-]*$")  # e.g. "runsc" (ADR 0011)
    replay_bucket: str | None = None  # gs://... for `duel backup` (ADR 0012)

    @field_validator("rules", mode="before")
    @classmethod
    def _pin_heat(cls, rules: Any) -> Any:
        """Config rules are what a new log stores, so heat is pinned here, once, then the v2 contract is checked.
        A driver's children and every resume take the logged rules via ``model_copy`` (no validation), so a
        logged contract is never re-pinned."""
        obj = rules if isinstance(rules, Rules) else Rules.model_validate(rules, context={"pin_later": True})
        pinned = pin_heat_bound(pin_opponent_heat(obj))
        if pinned.rules_version != RULES_VERSION:
            pinned = pinned.model_copy(update={"rules_version": RULES_VERSION})
        return pinned.dump()

    @model_validator(mode="before")
    @classmethod
    def _per_vendor(cls, data: Any) -> Any:
        """Fold `<vendor>_model` and `<vendor>_api_key` (TOML, env) into the per-vendor maps."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        for name in VENDORS:
            if f"{name}_model" in data:
                data["models"] = {**data.get("models", {}), name: data.pop(f"{name}_model")}
            if f"{name}_api_key" in data:
                data["api_keys"] = {**data.get("api_keys", {}), name: data.pop(f"{name}_api_key")}
        return data

    def default_model(self, vendor: str) -> str:
        if vendor not in VENDORS:
            raise ConfigError(f"unknown provider {vendor!r}; known: {sorted(VENDORS)}")
        return self.models.get(vendor, VENDORS[vendor].default_model)

    def model_for(self, agent: AgentSpec) -> str:
        """The single place an agent's effective model is resolved."""
        if agent.provider == "fake":
            return FAKE_MODEL
        return agent.model or self.default_model(agent.provider)


_ENV_SCALARS = {
    "DUEL_SANDBOX": "sandbox",
    "DUEL_METRICS": "metrics",
    "DUEL_DOCKER_RUNTIME": "docker_runtime",
    "DUEL_STORE_DIR": "store_dir",
    "DUEL_REPLAY_BUCKET": "replay_bucket",
    "DUEL_LOG_LEVEL": "log_level",
    "DUEL_GATE_MODEL": "gate_model",
    "DUEL_PROVIDER_TIMEOUT": "provider_timeout",
    "DUEL_PROVIDER_MAX_RETRIES": "provider_max_retries",
    **{f"DUEL_{name.upper()}_MODEL": f"{name}_model" for name in VENDORS},
}
_ENV_RULES = {
    "DUEL_ROUNDS": "rounds",
    "DUEL_MAX_ATTEMPTS": "max_attempts",
    "DUEL_CHALLENGES_PER_ROUND": "challenges_per_round",
    "DUEL_MODE": "mode",
    "DUEL_TOKEN_BUDGET": "attack_token_budget",
}

_ENV_BUDGET = {
    "DUEL_MATCH_MAX_USD": "match_max_usd",
    "DUEL_RUN_MAX_USD": "run_max_usd",
    "DUEL_MATCH_MAX_CALLS": "match_max_calls",
    "DUEL_MATCH_MAX_TOKENS": "match_max_tokens",
    "DUEL_RUN_MAX_CALLS": "run_max_calls",
    "DUEL_LIFETIME_MAX_USD": "lifetime_max_usd",
}
_ENV_SECRETS = {  # vendor API keys come from VENDORS (domain/vendors.py), not this map
    "DATABASE_URL": "database_url",
    "MIGRATE_DATABASE_URL": "migrate_database_url",
    "EXPORT_DATABASE_URL": "export_database_url",
}
_ENV_SECTIONS = {"rules": _ENV_RULES, "budget": _ENV_BUDGET}
ENV_VARS = (*_ENV_SCALARS, *_ENV_RULES, *_ENV_BUDGET, "DUEL_DOCKER")  # every DUEL_* knob; README must list all


def _overlay(target: dict[str, Any], mapping: dict[str, str], env: dict[str, str]) -> None:
    for var, key in mapping.items():
        if var in env:
            target[key] = env[var]


def _with_preset(rules: dict[str, Any]) -> dict[str, Any]:
    """Preset first, then the config's own fields (shallow: a given section such as ``scoring`` replaces it)."""
    name = str(rules.get("mode", "classic"))
    try:
        base = preset(name)
    except KeyError as exc:
        raise ConfigError(str(exc.args[0])) from exc
    return base.model_dump() | rules


def read_toml(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc


def _refuse_file_keys(data: dict[str, Any]) -> None:
    """API keys come from env only; a key in a config file is refused."""
    for key in data:
        if key == "api_keys" or key.endswith("_api_key"):
            envs = ", ".join(v.key_env for v in VENDORS.values())
            raise ConfigError(f"config key {key!r} is not allowed; set the API key in env ({envs})")


def load_settings(path: Path | None = None, env: dict[str, str] | None = None) -> Settings:
    env = dict(os.environ) if env is None else env
    data = read_toml(path)
    _refuse_file_keys(data)
    _overlay(data, _ENV_SCALARS, env)
    for section, mapping in _ENV_SECTIONS.items():
        nested = dict(data.get(section, {}))
        _overlay(nested, mapping, env)
        if nested:
            data[section] = nested
    if "rules" in data:
        data["rules"] = _with_preset(data["rules"])
    if env.get("DUEL_DOCKER"):
        data["docker_command"] = shlex.split(env["DUEL_DOCKER"])
    for vendor in VENDORS.values():
        if env.get(vendor.key_env):
            data[f"{vendor.name}_api_key"] = env[vendor.key_env]
    for var, key in _ENV_SECRETS.items():
        if env.get(var):
            data[key] = env[var]
    try:
        settings = Settings.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc
    _check_models(settings)
    return settings


def _check_models(settings: Settings) -> None:
    """Every default and agent model is allowlisted, premium only when allowed, and of the agent's vendor."""
    for name in VENDORS:
        check_model_allowed(settings.default_model(name))
    for agent in settings.agents:
        model = settings.model_for(agent)
        check_model_allowed(model, settings.allow_premium)
        if vendor_of(model) != agent.provider:
            raise ConfigError(f"agent {agent.name!r}: model {model!r} is not a {agent.provider} model")
