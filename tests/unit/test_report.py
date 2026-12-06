"""Pure-logic unit tests for the HTML portfolio report generator."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from memguard.bench.charts import generate_benchmark_charts
from memguard.bench.harness import summarize_csv
from memguard.bench.report import (
    build_metric_rows,
    generate_multi_config_html_report,
    generate_single_csv_html_report,
    load_phase3_groups,
)


def _write_synthetic_run(
    folder: Path,
    stem: str,
    *,
    start_commit_pct: float,
    end_commit_pct: float,
    start_commit_mb: float,
    end_commit_mb: float,
    pg_p95: float,
    ui_p95: float,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    csv_path = folder / f"{stem}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "timestamp_iso",
                "elapsed_s",
                "scenario",
                "pressure_score",
                "pressure_raw",
                "avail_mb",
                "total_usable_mb",
                "commit_mb",
                "commit_limit_mb",
                "commit_pct",
                "pages_input_sec",
                "pages_output_sec",
                "pagefile_pct",
                "pdh_available",
                "sched_delay_ms",
                "msg_roundtrip_ms",
                "ui_latency_ms",
                "stutter_event",
                "self_rss_mb",
                "self_cpu_pct",
                "top10_processes_json",
            ]
        )
        for sec in range(1, 31):
            frac = (sec - 1) / 29.0
            c_pct = start_commit_pct + (end_commit_pct - start_commit_pct) * frac
            c_mb = start_commit_mb + (end_commit_mb - start_commit_mb) * frac
            writer.writerow(
                [
                    "2026-01-01T00:00:00+00:00",
                    sec,
                    "B",
                    50.0,
                    50.0,
                    800.0,
                    7549.3,
                    round(c_mb, 2),
                    14300.0,
                    round(c_pct, 2),
                    round(pg_p95 if sec >= 28 else 10.0, 2),
                    0.0,
                    12.0,
                    True,
                    round(ui_p95 if sec >= 28 else 8.0, 2),
                    0.5,
                    round(ui_p95 if sec >= 28 else 8.0, 2),
                    0,
                    38.0,
                    0.45,
                    "[]",
                ]
            )
    summary = summarize_csv(csv_path)
    Path(str(csv_path).replace(".csv", "_summary.json")).write_text(
        json.dumps(summary), encoding="utf-8"
    )
    return csv_path


def test_generate_multi_config_html_report(tmp_path: Path) -> None:
    bench_dir = tmp_path / "phase3"
    c1 = bench_dir / "c1_baseline_off"
    c2 = bench_dir / "c2_phase2_only"
    c3 = bench_dir / "c3_phase3_discard"
    for idx in range(2):
        _write_synthetic_run(
            c1,
            f"run_{idx}",
            start_commit_pct=92.0 + idx * 0.2,
            end_commit_pct=92.2 + idx * 0.2,
            start_commit_mb=13150.0,
            end_commit_mb=13160.0 + idx * 10,
            pg_p95=1500.0 + idx * 400,
            ui_p95=20.0 + idx * 4,
        )
        _write_synthetic_run(
            c2,
            f"run_{idx}",
            start_commit_pct=91.5 + idx * 0.2,
            end_commit_pct=90.8 + idx * 0.2,
            start_commit_mb=13100.0,
            end_commit_mb=13020.0 + idx * 10,
            pg_p95=1400.0 + idx * 500,
            ui_p95=19.0 + idx * 5,
        )
        _write_synthetic_run(
            c3,
            f"run_{idx}",
            start_commit_pct=91.8 + idx * 0.1,
            end_commit_pct=85.0 + idx * 0.2,
            start_commit_mb=13120.0,
            end_commit_mb=12150.0 + idx * 10,
            pg_p95=1600.0 + idx * 200,
            ui_p95=21.0 + idx * 2,
        )

    groups = load_phase3_groups(bench_dir)
    assert [g.key for g in groups] == ["c1_baseline_off", "c2_phase2_only", "c3_phase3_discard"]

    rows = build_metric_rows(groups)
    row_map = {r.metric: r for r in rows}
    assert row_map["Committed RAM Delta (Start->End)"].verdict_vs_baseline["c3_phase3_discard"] == (
        "improved (non-overlapping)"
    )
    assert row_map["UI Latency P95"].verdict_vs_baseline["c3_phase3_discard"] == (
        "inconclusive (spread overlaps)"
    )

    out_html = tmp_path / "out" / "report.html"
    generated = generate_multi_config_html_report(bench_dir, out_html)
    text = generated.read_text(encoding="utf-8")
    assert "data:image/png;base64," in text
    assert "inconclusive (spread overlaps)" in text
    assert "improved (non-overlapping)" in text
    assert "<script" not in text


def test_generate_single_csv_html_report(tmp_path: Path) -> None:
    csv_path = _write_synthetic_run(
        tmp_path,
        "single",
        start_commit_pct=90.0,
        end_commit_pct=86.0,
        start_commit_mb=13000.0,
        end_commit_mb=12400.0,
        pg_p95=500.0,
        ui_p95=18.0,
    )
    summary = summarize_csv(csv_path)
    charts = generate_benchmark_charts(csv_path, output_dir=tmp_path)
    out_html = tmp_path / "single_report.html"
    generate_single_csv_html_report(csv_path, summary, charts, out_html)
    html_text = out_html.read_text(encoding="utf-8")
    assert "MemGuard Benchmark Report" in html_text
    assert "data:image/png;base64," in html_text
