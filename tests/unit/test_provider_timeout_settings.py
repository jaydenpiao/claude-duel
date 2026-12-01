"""I21-1 / S21-3: a typo in DUEL_PROVIDER_TIMEOUT must not be accepted (0 or negative times out at once)."""

from __future__ import annotations

from pathlib import Path

import pytest

from claude_duel.config import load_settings
from claude_duel.domain.errors import ConfigError


@pytest.mark.parametrize("value", ["0", "-5", "nan", "inf"])
def test_provider_timeout_rejects_zero_negative_and_non_finite(value: str) -> None:
    with pytest.raises(ConfigError):
        load_settings(None, {"DUEL_PROVIDER_TIMEOUT": value})


def test_provider_max_retries_rejects_a_negative() -> None:
    with pytest.raises(ConfigError):
        load_settings(None, {"DUEL_PROVIDER_MAX_RETRIES": "-1"})


def test_provider_max_retries_allows_zero() -> None:
    assert load_settings(None, {"DUEL_PROVIDER_MAX_RETRIES": "0"}).provider_max_retries == 0


def test_provider_call_deadline_rejects_inf(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text("provider_call_deadline = inf\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(cfg, {})
