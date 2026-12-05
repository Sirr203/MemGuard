"""Matplotlib chart generation for MemGuard benchmarks (lazy-imported)."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path


def generate_benchmark_charts(
    csv_path: Path,
    output_dir: Path | None = None,
    *,
    stutter_threshold_ms: float = 200.0,
) -> list[Path]:
    """Render time-series and top-processes charts from a benchmark CSV.

    Matplotlib is imported inside this function so the low-footprint runtime
    monitor loop never pays its RAM/import overhead.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    target_dir = output_dir if output_dir is not None else csv_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)

    elapsed: list[float] = []
    pressure_ewma: list[float] = []
    pressure_raw: list[float] = []
    avail_mb: list[float] = []
    commit_pct: list[float] = []
    pages_in: list[float] = []
    pagefile_pct: list[float] = []
    ui_latency: list[float] = []
    sched_delay: list[float] = []
    proc_ws: dict[str, list[float]] = defaultdict(list)
    scenario_label = "benchmark"

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            scenario_label = row.get("scenario", scenario_label)
            elapsed.append(float(row["elapsed_s"]))
            pressure_ewma.append(float(row["pressure_score"]))
            pressure_raw.append(float(row["pressure_raw"]))
            avail_mb.append(float(row["avail_mb"]))
            commit_pct.append(float(row["commit_pct"]))
            pages_in.append(float(row["pages_input_sec"]))
            pagefile_pct.append(float(row["pagefile_pct"]))
            ui_latency.append(float(row["ui_latency_ms"]))
            sched_delay.append(float(row["sched_delay_ms"]))

            for proc in json.loads(row["top10_processes_json"]):
                proc_ws[str(proc["name"])].append(float(proc["ws_mb"]))

    if not elapsed:
        raise ValueError(f"Benchmark CSV contains no samples: {csv_path}")

    stem = csv_path.stem
    timeseries_path = target_dir / f"{stem}_timeseries.png"
    top_proc_path = target_dir / f"{stem}_top_processes.png"

    fig, axes = plt.subplots(4, 1, figsize=(11, 10), sharex=True)
    fig.suptitle(f"MemGuard Telemetry — Scenario {scenario_label}", fontsize=13, fontweight="bold")

    # Panel 1: Pressure score
    axes[0].plot(elapsed, pressure_ewma, color="#d62728", linewidth=1.8, label="Pressure (EWMA)")
    axes[0].plot(elapsed, pressure_raw, color="#ff9896", linewidth=0.9, alpha=0.7, label="Raw")
    axes[0].set_ylim(0, 100)
    axes[0].set_ylabel("Score (0-100)")
    axes[0].grid(True, alpha=0.3)
    axes[0].legend(loc="upper right")

    # Panel 2: Available RAM & Commit %
    ax2_right = axes[1].twinx()
    l1 = axes[1].plot(elapsed, avail_mb, color="#1f77b4", linewidth=1.6, label="Available MB")
    l2 = ax2_right.plot(
        elapsed, commit_pct, color="#ff7f0e", linewidth=1.3, linestyle="--", label="Commit %"
    )
    axes[1].set_ylabel("Available MB", color="#1f77b4")
    ax2_right.set_ylabel("Commit %", color="#ff7f0e")
    ax2_right.set_ylim(0, 105)
    axes[1].grid(True, alpha=0.3)
    lines = l1 + l2
    axes[1].legend(lines, [line.get_label() for line in lines], loc="upper right")

    # Panel 3: Pages Input/sec & Pagefile %
    ax3_right = axes[2].twinx()
    l3 = axes[2].plot(elapsed, pages_in, color="#9467bd", linewidth=1.5, label="Pages Input/sec")
    l4 = ax3_right.plot(
        elapsed, pagefile_pct, color="#8c564b", linewidth=1.2, linestyle="--", label="Pagefile %"
    )
    axes[2].set_ylabel("Pages Input/s", color="#9467bd")
    ax3_right.set_ylabel("Pagefile %", color="#8c564b")
    ax3_right.set_ylim(0, 105)
    axes[2].grid(True, alpha=0.3)
    lines3 = l3 + l4
    axes[2].legend(lines3, [line.get_label() for line in lines3], loc="upper right")

    # Panel 4: UI Responsiveness Latency
    axes[3].plot(elapsed, ui_latency, color="#2ca02c", linewidth=1.6, label="UI Latency (ms)")
    axes[3].plot(
        elapsed, sched_delay, color="#98df8a", linewidth=0.9, alpha=0.8, label="Sched Jitter (ms)"
    )
    axes[3].axhline(
        stutter_threshold_ms,
        color="#d62728",
        linestyle=":",
        linewidth=1.3,
        label=f"Stutter threshold ({stutter_threshold_ms:.0f} ms)",
    )
    axes[3].set_ylabel("Latency (ms)")
    axes[3].set_xlabel("Elapsed Time (seconds)")
    axes[3].grid(True, alpha=0.3)
    axes[3].legend(loc="upper right")

    fig.tight_layout()
    fig.savefig(timeseries_path, dpi=150)
    plt.close(fig)

    # Chart 2: Top 10 processes by peak Working Set
    peak_items = sorted(
        ((name, max(vals), sum(vals) / len(vals)) for name, vals in proc_ws.items()),
        key=lambda item: item[1],
        reverse=True,
    )[:10]

    names = [item[0] for item in reversed(peak_items)]
    peaks = [item[1] for item in reversed(peak_items)]
    means = [item[2] for item in reversed(peak_items)]

    fig2, ax2 = plt.subplots(figsize=(9, 5.5))
    y_pos = list(range(len(names)))
    ax2.barh(y_pos, peaks, height=0.6, color="#aec7e8", label="Peak Working Set (MB)")
    ax2.barh(y_pos, means, height=0.35, color="#1f77b4", label="Mean Working Set (MB)")
    ax2.set_yticks(y_pos)
    ax2.set_yticklabels(names)
    ax2.set_xlabel("Working Set (MB)")
    ax2.set_title(f"Top 10 Processes by Working Set — Scenario {scenario_label}")
    ax2.grid(True, axis="x", alpha=0.3)
    ax2.legend(loc="lower right")
    fig2.tight_layout()
    fig2.savefig(top_proc_path, dpi=150)
    plt.close(fig2)

    return [timeseries_path, top_proc_path]
