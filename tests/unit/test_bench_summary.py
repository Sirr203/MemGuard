"""Unit tests for benchmark aggregation, CSV summary, and chart generation."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from memguard.bench.charts import generate_benchmark_charts
from memguard.bench.harness import (
    CSV_COLUMNS,
    SampleRecord,
    percentile,
    summarize_csv,
    summarize_samples,
)
from memguard.bench.scenarios import SCENARIO_B_URLS, get_scenario
from memguard.monitor.memory import ProcessMemInfo, SystemMemorySnapshot
from memguard.monitor.pdh import PdhSnapshot
from memguard.monitor.pressure import PressureBreakdown
from memguard.monitor.responsiveness import ResponsivenessSnapshot


def test_percentile_interpolation() -> None:
    assert percentile([], 95) == 0.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 0) == 10.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 50) == pytest.approx(25.0)
    assert percentile([10.0, 20.0, 30.0, 40.0], 95) == pytest.approx(38.5)


def test_scenarios_and_15_unique_urls() -> None:
    assert len(SCENARIO_B_URLS) == 15
    assert len(set(SCENARIO_B_URLS)) == 15
    assert all(url.startswith("https://") for url in SCENARIO_B_URLS)
    assert get_scenario("b").name == "vscode_15tabs"
    with pytest.raises(ValueError):
        get_scenario("Z")


def test_summarize_samples_matches_summarize_csv_and_renders_charts(tmp_path: Path) -> None:
    records: list[SampleRecord] = []
    latencies = [12.0, 15.0, 240.0, 18.0, 30.0]
    for idx, lat in enumerate(latencies, start=1):
        records.append(
            SampleRecord(
                timestamp_iso=f"2026-12-05T03:00:0{idx}+00:00",
                elapsed_s=idx,
                scenario="A",
                pressure=PressureBreakdown(
                    raw_score=20.0 + idx * 5,
                    ewma_score=20.0 + idx * 3,
                    avail_component=0.2,
                    commit_component=0.3,
                    pages_in_component=0.1,
                    pagefile_component=0.1,
                ),
                memory=SystemMemorySnapshot(
                    total_usable_mb=7549.0,
                    avail_mb=2000.0 - idx * 50,
                    memory_load_pct=75.0,
                    commit_mb=8500.0,
                    commit_limit_mb=11227.0,
                    commit_ratio=0.757,
                    commit_pct=75.7,
                    system_cache_mb=250.0,
                ),
                pdh=PdhSnapshot(
                    pages_input_sec=10.0 * idx,
                    pages_output_sec=2.0,
                    pagefile_pct=15.0,
                    available=True,
                ),
                responsiveness=ResponsivenessSnapshot(
                    sched_delay_ms=lat,
                    msg_roundtrip_ms=1.5,
                    ui_latency_ms=lat,
                    stutter_event=lat > 200.0,
                    window_probe_available=True,
                ),
                self_rss_mb=24.5,
                self_cpu_pct=0.2,
                top_processes=[
                    ProcessMemInfo(
                        pid=100, name="Code.exe", working_set_mb=450.0, private_mb=400.0
                    ),
                    ProcessMemInfo(
                        pid=200, name="chrome.exe", working_set_mb=320.0 + idx, private_mb=300.0
                    ),
                ],
            )
        )

    csv_path = tmp_path / "sample_a.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for rec in records:
            writer.writerow(rec.to_csv_row())

    mem_summary = summarize_samples(records, scenario="A")
    csv_summary = summarize_csv(csv_path, scenario="A")
    assert mem_summary == csv_summary
    assert mem_summary["stutter_events"] == 1
    assert mem_summary["ui_latency_ms"]["median"] == 18.0

    charts = generate_benchmark_charts(csv_path, output_dir=tmp_path)
    assert len(charts) == 2
    assert all(chart.exists() and chart.stat().st_size > 1000 for chart in charts)
