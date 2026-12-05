"""Unit tests for configuration schema and TOML loader."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from memguard.config.loader import DEFAULT_CONFIG_PATH, load_config
from memguard.config.schema import MemGuardConfig, PressureThresholdsConfig, PressureWeightsConfig


def test_default_toml_loads_cleanly() -> None:
    cfg = load_config(DEFAULT_CONFIG_PATH)
    assert isinstance(cfg, MemGuardConfig)
    assert cfg.monitor.sample_interval_sec == 1.0
    assert cfg.monitor.stutter_threshold_ms == 200.0


def test_weights_must_sum_to_one() -> None:
    with pytest.raises(ValidationError):
        PressureWeightsConfig(
            available_ram=0.50,
            commit_charge=0.50,
            pages_input=0.20,
            pagefile_swap=0.10,
        )


def test_thresholds_reject_inverted_bounds() -> None:
    with pytest.raises(ValidationError):
        PressureThresholdsConfig(available_mb_high=400.0, available_mb_low=500.0)


def test_load_missing_explicit_config_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "does_not_exist.toml")
