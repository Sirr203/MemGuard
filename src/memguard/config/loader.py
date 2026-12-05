"""TOML configuration loading utilities."""

from __future__ import annotations

import tomllib
from pathlib import Path

from memguard.config.schema import MemGuardConfig

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[3] / "config" / "default.toml"


def load_config(path: Path | None = None) -> MemGuardConfig:
    """Load configuration from a TOML file, falling back to built-in defaults.

    Args:
        path: Optional explicit TOML file path. When omitted, attempts to load
            ``config/default.toml`` relative to the repository root if present.
    """
    target = path if path is not None else DEFAULT_CONFIG_PATH
    if not target.exists():
        if path is not None:
            raise FileNotFoundError(f"Config file not found: {target}")
        return MemGuardConfig()

    with target.open("rb") as handle:
        raw_data = tomllib.load(handle)
    return MemGuardConfig.model_validate(raw_data)
