"""Before/after and multi-run benchmark comparison utilities."""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ComparisonRow:
    """One comparable metric across before and after summaries."""

    metric: str
    before: float
    after: float
    delta: float
    pct_change: float | None
    unit: str


@dataclass(frozen=True, slots=True)
class MultiRunStats:
    """Mean and spread statistics across repeated benchmark runs."""

    mean: float
    minimum: float
    maximum: float
    spread: float
    stdev: float


@dataclass(frozen=True, slots=True)
class MultiRunComparisonRow:
    """Comparison across repeated runs with explicit overlap-based honesty check."""

    metric: str
    unit: str
    lower_is_better: bool | None
    before: MultiRunStats
    after: MultiRunStats
    mean_delta: float
    pct_change: float | None
    spreads_overlap: bool
    verdict: str


# (label, nested path, unit, lower_is_better)
COMPARISON_SPECS: tuple[tuple[str, tuple[str, ...], str, bool | None], ...] = (
    ("UI Latency Median", ("ui_latency_ms", "median"), "ms", True),
    ("UI Latency P95", ("ui_latency_ms", "p95"), "ms", True),
    ("UI Latency Max", ("ui_latency_ms", "max"), "ms", True),
    ("Stutter Events (>200ms)", ("stutter_events",), "count", True),
    ("Pages Input/sec P95", ("pages_input_sec", "p95"), "/s", True),
    ("Pages Input/sec Max", ("pages_input_sec", "max"), "/s", True),
    ("Pagefile % Peak", ("pagefile_pct", "max"), "%", True),
    ("Commit % Median", ("commit_pct", "median"), "%", True),
    ("Commit % Peak", ("commit_pct", "max"), "%", True),
    ("Available RAM Min", ("available_mb", "min"), "MB", False),
    ("Pressure Score Median", ("pressure_score", "median"), "pts", True),
    ("MemGuard RSS Median", ("self_overhead", "rss_mb_median"), "MB", None),
    ("MemGuard CPU Mean", ("self_overhead", "cpu_pct_mean"), "%", None),
)


def _extract_nested(data: dict[str, object], path: tuple[str, ...]) -> float:
    cur: object = data
    for key in path:
        if not isinstance(cur, dict):
            return 0.0
        cur = cur.get(key, 0.0)
    return float(cur) if isinstance(cur, (int, float)) else 0.0


def compute_stats(values: list[float]) -> MultiRunStats:
    """Compute mean, min, max, spread (max-min), and sample stdev."""
    if not values:
        return MultiRunStats(0.0, 0.0, 0.0, 0.0, 0.0)
    lo = min(values)
    hi = max(values)
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return MultiRunStats(
        mean=round(statistics.mean(values), 3),
        minimum=round(lo, 3),
        maximum=round(hi, 3),
        spread=round(hi - lo, 3),
        stdev=round(sd, 3),
    )


def ranges_overlap(a_min: float, a_max: float, b_min: float, b_max: float) -> bool:
    """Return True if closed intervals ``[a_min, a_max]`` and ``[b_min, b_max]`` intersect."""
    return max(a_min, b_min) <= min(a_max, b_max)


def compare_summaries(before: dict[str, object], after: dict[str, object]) -> list[ComparisonRow]:
    """Compute signed deltas and percentage changes across two single summaries."""
    rows: list[ComparisonRow] = []
    for label, path, unit, _ in COMPARISON_SPECS:
        b_val = _extract_nested(before, path)
        a_val = _extract_nested(after, path)
        delta = round(a_val - b_val, 3)
        pct = round((delta / b_val) * 100.0, 2) if abs(b_val) > 1e-9 else None
        rows.append(
            ComparisonRow(
                metric=label,
                before=round(b_val, 3),
                after=round(a_val, 3),
                delta=delta,
                pct_change=pct,
                unit=unit,
            )
        )
    return rows


def compare_multi_runs(
    before_runs: list[dict[str, object]], after_runs: list[dict[str, object]]
) -> list[MultiRunComparisonRow]:
    """Compare repeated benchmark runs reporting mean, spread, and overlap verdict."""
    if not before_runs or not after_runs:
        raise ValueError("Both before_runs and after_runs must contain at least one summary")

    rows: list[MultiRunComparisonRow] = []
    for label, path, unit, lower_is_better in COMPARISON_SPECS:
        b_vals = [_extract_nested(run, path) for run in before_runs]
        a_vals = [_extract_nested(run, path) for run in after_runs]
        b_stats = compute_stats(b_vals)
        a_stats = compute_stats(a_vals)

        mean_delta = round(a_stats.mean - b_stats.mean, 3)
        pct = round((mean_delta / b_stats.mean) * 100.0, 2) if abs(b_stats.mean) > 1e-9 else None
        overlap = ranges_overlap(b_stats.minimum, b_stats.maximum, a_stats.minimum, a_stats.maximum)

        if lower_is_better is None:
            verdict = "overhead"
        elif overlap:
            verdict = "inconclusive (spread overlaps)"
        elif (lower_is_better and mean_delta < 0) or (not lower_is_better and mean_delta > 0):
            verdict = "improved (non-overlapping)"
        elif mean_delta == 0.0:
            verdict = "unchanged"
        else:
            verdict = "regressed (non-overlapping)"

        rows.append(
            MultiRunComparisonRow(
                metric=label,
                unit=unit,
                lower_is_better=lower_is_better,
                before=b_stats,
                after=a_stats,
                mean_delta=mean_delta,
                pct_change=pct,
                spreads_overlap=overlap,
                verdict=verdict,
            )
        )
    return rows


def load_summary(path: Path) -> dict[str, object]:
    """Load a benchmark summary JSON file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data
