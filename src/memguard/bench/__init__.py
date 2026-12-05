"""Benchmark harness, scenario metadata, and chart generation."""

from memguard.bench.charts import generate_benchmark_charts
from memguard.bench.compare import (
    ComparisonRow,
    MultiRunComparisonRow,
    MultiRunStats,
    compare_multi_runs,
    compare_summaries,
    compute_stats,
    load_summary,
    ranges_overlap,
)
from memguard.bench.harness import (
    CSV_COLUMNS,
    BenchmarkHarness,
    BenchmarkRunResult,
    SampleRecord,
    percentile,
    summarize_csv,
    summarize_samples,
)
from memguard.bench.scenarios import SCENARIO_B_URLS, SCENARIOS, ScenarioSpec, get_scenario

__all__ = [
    "CSV_COLUMNS",
    "SCENARIOS",
    "SCENARIO_B_URLS",
    "BenchmarkHarness",
    "BenchmarkRunResult",
    "ComparisonRow",
    "MultiRunComparisonRow",
    "MultiRunStats",
    "SampleRecord",
    "ScenarioSpec",
    "compare_multi_runs",
    "compare_summaries",
    "compute_stats",
    "generate_benchmark_charts",
    "get_scenario",
    "load_summary",
    "percentile",
    "ranges_overlap",
    "summarize_csv",
    "summarize_samples",
]
