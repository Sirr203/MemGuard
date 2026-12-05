"""Unit tests for before/after summary comparison."""

from __future__ import annotations

from memguard.bench.compare import compare_multi_runs, compare_summaries


def _summary(p95: float, stutters: int, pgin: float) -> dict[str, object]:
    return {
        "ui_latency_ms": {"median": 12.0, "p95": p95, "max": p95 * 2},
        "stutter_events": stutters,
        "pages_input_sec": {"p95": pgin, "max": pgin * 2},
        "pagefile_pct": {"max": 20.0},
        "commit_pct": {"median": 90.0, "max": 95.0},
        "available_mb": {"min": 500.0},
        "pressure_score": {"median": 70.0},
        "self_overhead": {"rss_mb_median": 42.0, "cpu_pct_mean": 0.2},
    }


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


def test_compare_multi_runs_flags_overlapping_spread_as_inconclusive() -> None:
    before = [_summary(50.0, 3, 9000.0), _summary(60.0, 4, 10000.0), _summary(70.0, 5, 11000.0)]
    after = [_summary(40.0, 0, 5500.0), _summary(45.0, 1, 6000.0), _summary(55.0, 2, 6500.0)]
    rows = {r.metric: r for r in compare_multi_runs(before, after)}

    # UI Latency P95 spreads [50..70] and [40..55] overlap -> must NOT claim improvement
    assert rows["UI Latency P95"].spreads_overlap is True
    assert rows["UI Latency P95"].verdict == "inconclusive (spread overlaps)"

    # Stutters [3..5] vs [0..2] and Pages Input [9000..11000] vs [5500..6500] do not overlap
    assert rows["Stutter Events (>200ms)"].spreads_overlap is False
    assert rows["Stutter Events (>200ms)"].verdict == "improved (non-overlapping)"
    assert rows["Pages Input/sec P95"].verdict == "improved (non-overlapping)"
