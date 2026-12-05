"""Unit tests for pure-logic memory pressure scoring."""

from __future__ import annotations

import pytest

from memguard.config.schema import PressureConfig, PressureThresholdsConfig
from memguard.monitor.pressure import PressureScorer, clamp_ramp


def test_clamp_ramp_standard_and_inverted() -> None:
    assert clamp_ramp(0.0, 10.0, 20.0) == 0.0
    assert clamp_ramp(15.0, 10.0, 20.0) == pytest.approx(0.5)
    assert clamp_ramp(25.0, 10.0, 20.0) == 1.0

    assert clamp_ramp(3000.0, 500.0, 2500.0, invert=True) == 0.0
    assert clamp_ramp(1500.0, 500.0, 2500.0, invert=True) == pytest.approx(0.5)
    assert clamp_ramp(400.0, 500.0, 2500.0, invert=True) == 1.0


def test_pressure_scorer_bounds_zero_and_hundred() -> None:
    scorer = PressureScorer()
    calm = scorer.score(
        avail_mb=4000.0,
        commit_ratio=0.40,
        pages_input_sec=0.0,
        pagefile_pct=5.0,
        pages_output_sec=0.0,
    )
    assert calm.raw_score == 0.0
    assert calm.ewma_score == 0.0

    scorer.reset()
    critical = scorer.score(
        avail_mb=300.0,
        commit_ratio=0.99,
        pages_input_sec=800.0,
        pagefile_pct=90.0,
        pages_output_sec=400.0,
    )
    assert critical.raw_score == 100.0
    assert critical.ewma_score == 100.0


def test_pressure_scorer_ewma_dampens_single_spike() -> None:
    cfg = PressureConfig(thresholds=PressureThresholdsConfig(ewma_alpha=0.25))
    scorer = PressureScorer(cfg)

    baseline = scorer.score(
        avail_mb=3000.0, commit_ratio=0.50, pages_input_sec=0.0, pagefile_pct=10.0
    )
    assert baseline.ewma_score == 0.0

    spike = scorer.score(
        avail_mb=500.0, commit_ratio=0.95, pages_input_sec=500.0, pagefile_pct=80.0
    )
    assert spike.raw_score == 100.0
    assert spike.ewma_score == pytest.approx(25.0)

    recovery = scorer.score(
        avail_mb=3000.0, commit_ratio=0.50, pages_input_sec=0.0, pagefile_pct=10.0
    )
    assert recovery.ewma_score == pytest.approx(18.75)
