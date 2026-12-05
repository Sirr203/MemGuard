"""Unit tests for before/after summary comparison."""

from __future__ import annotations

from memguard.bench.compare import compare_summaries


def test_compare_summaries_computes_deltas() -> None:
    before = {
        "ui_latency_ms": {"median": 20.0, "p95": 100.0, "max": 450.0},
        "stutter_events": 6,
        "pages_input_sec": {"p95": 10000.0, "max": 80000.0},
        "pagefile_pct": {"max": 25.0},
        "commit_pct": {"median": 90.0, "max": 98.0},
        "available_mb": {"min": 100.0},
        "pressure_score": {"median": 75.0},
        "self_overhead": {"rss_mb_median": 40.0, "cpu_pct_mean": 0.15},
    }
    after = {
        "ui_latency_ms": {"median": 12.0, "p95": 50.0, "max": 180.0},
        "stutter_events": 0,
        "pages_input_sec": {"p95": 5000.0, "max": 40000.0},
        "pagefile_pct": {"max": 20.0},
        "commit_pct": {"median": 85.0, "max": 92.0},
        "available_mb": {"min": 300.0},
        "pressure_score": {"median": 60.0},
        "self_overhead": {"rss_mb_median": 38.0, "cpu_pct_mean": 0.2},
    }
    rows = {r.metric: r for r in compare_summaries(before, after)}
    assert rows["UI Latency P95"].delta == -50.0
    assert rows["UI Latency P95"].pct_change == -50.0
    assert rows["Stutter Events (>200ms)"].delta == -6.0
    assert rows["Available RAM Min"].delta == 200.0
