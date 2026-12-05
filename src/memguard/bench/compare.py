"""Before/after benchmark comparison utilities."""

from __future__ import annotations

import json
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


def _extract_nested(data: dict[str, object], path: tuple[str, ...]) -> float:
    cur: object = data
    for key in path:
        if not isinstance(cur, dict):
            return 0.0
        cur = cur.get(key, 0.0)
    return float(cur) if isinstance(cur, (int, float)) else 0.0


def compare_summaries(before: dict[str, object], after: dict[str, object]) -> list[ComparisonRow]:
    """Compute signed deltas and percentage changes across key MemGuard benchmark metrics."""
    specs: tuple[tuple[str, tuple[str, ...], str], ...] = (
        ("UI Latency Median", ("ui_latency_ms", "median"), "ms"),
        ("UI Latency P95", ("ui_latency_ms", "p95"), "ms"),
        ("UI Latency Max", ("ui_latency_ms", "max"), "ms"),
        ("Stutter Events (>200ms)", ("stutter_events",), "count"),
        ("Pages Input/sec P95", ("pages_input_sec", "p95"), "/s"),
        ("Pages Input/sec Max", ("pages_input_sec", "max"), "/s"),
        ("Pagefile % Peak", ("pagefile_pct", "max"), "%"),
        ("Commit % Median", ("commit_pct", "median"), "%"),
        ("Commit % Peak", ("commit_pct", "max"), "%"),
        ("Available RAM Min", ("available_mb", "min"), "MB"),
        ("Pressure Score Median", ("pressure_score", "median"), "pts"),
        ("MemGuard RSS Median", ("self_overhead", "rss_mb_median"), "MB"),
        ("MemGuard CPU Mean", ("self_overhead", "cpu_pct_mean"), "%"),
    )
    rows: list[ComparisonRow] = []
    for label, path, unit in specs:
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


def load_summary(path: Path) -> dict[str, object]:
    """Load a benchmark summary JSON file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data
