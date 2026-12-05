"""Typer CLI entrypoint for MemGuard."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import psutil
import typer
from rich.console import Console
from rich.table import Table

from memguard import __version__
from memguard.bench.charts import generate_benchmark_charts
from memguard.bench.harness import BenchmarkHarness, summarize_csv
from memguard.bench.scenarios import get_scenario
from memguard.config.loader import load_config
from memguard.monitor.memory import read_system_memory, read_top_processes
from memguard.monitor.pdh import PdhSampler
from memguard.monitor.pressure import PressureScorer
from memguard.monitor.responsiveness import ResponsivenessMonitor

app = typer.Typer(
    name="memguard",
    help="Adaptive memory-pressure manager for low-RAM Windows PCs.",
    no_args_is_help=True,
)
console = Console()


@app.command()
def version() -> None:
    """Print MemGuard version."""
    console.print(f"memguard {__version__}")


@app.command()
def monitor(
    config_path: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to TOML config file.")
    ] = None,
    interval: Annotated[
        float | None, typer.Option("--interval", "-i", help="Sampling interval in seconds.")
    ] = None,
    samples: Annotated[
        int, typer.Option("--samples", "-n", help="Number of samples (0 = run until Ctrl+C).")
    ] = 0,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit one JSON line per sample.")
    ] = False,
) -> None:
    """Stream real-time memory pressure, paging, and UI responsiveness metrics."""
    cfg = load_config(config_path)
    step_sec = interval if interval is not None else cfg.monitor.sample_interval_sec
    scorer = PressureScorer(cfg.pressure)
    proc = psutil.Process(os.getpid())
    logical_cpus = psutil.cpu_count(logical=True) or 1
    proc.cpu_percent(interval=None)

    with (
        PdhSampler() as pdh,
        ResponsivenessMonitor(
            timer_interval_ms=cfg.monitor.timer_probe_interval_ms,
            stutter_threshold_ms=cfg.monitor.stutter_threshold_ms,
        ) as resp,
    ):
        if not json_output:
            console.print(
                f"[bold cyan]MemGuard Monitor[/bold cyan] (interval={step_sec:.1f}s, "
                "Ctrl+C to stop)"
            )
        count = 0
        try:
            while samples <= 0 or count < samples:
                time.sleep(step_sec)
                count += 1

                mem = read_system_memory()
                pdh_snap = pdh.sample()
                resp_snap = resp.sample()
                bd = scorer.score(
                    avail_mb=mem.avail_mb,
                    commit_ratio=mem.commit_ratio,
                    pages_input_sec=pdh_snap.pages_input_sec,
                    pagefile_pct=pdh_snap.pagefile_pct,
                    pages_output_sec=pdh_snap.pages_output_sec,
                )
                top = pdh.read_top_processes(limit=5)
                if top is None:
                    top = read_top_processes(limit=5)
                rss_mb = round(proc.memory_info().rss / (1024.0 * 1024.0), 2)
                cpu_pct = round(proc.cpu_percent(interval=None) / logical_cpus, 3)

                if json_output:
                    payload = {
                        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
                        "pressure": bd.ewma_score,
                        "pressure_raw": bd.raw_score,
                        "avail_mb": mem.avail_mb,
                        "commit_pct": mem.commit_pct,
                        "pages_input_sec": round(pdh_snap.pages_input_sec, 2),
                        "pagefile_pct": round(pdh_snap.pagefile_pct, 2),
                        "pdh_available": pdh_snap.available,
                        "ui_latency_ms": resp_snap.ui_latency_ms,
                        "stutter": resp_snap.stutter_event,
                        "self_rss_mb": rss_mb,
                        "self_cpu_pct": cpu_pct,
                        "top": [{"name": p.name, "ws_mb": p.working_set_mb} for p in top],
                    }
                    typer.echo(json.dumps(payload))
                else:
                    top_str = ", ".join(f"{p.name} ({p.working_set_mb:.0f} MB)" for p in top[:3])
                    pdh_tag = "" if pdh_snap.available else " [PDH off]"
                    console.print(
                        f"[{count:>4}] Pressure={bd.ewma_score:5.1f} | "
                        f"Avail={mem.avail_mb:6.0f} MB | Commit={mem.commit_pct:5.1f}% | "
                        f"PgIn={pdh_snap.pages_input_sec:6.1f}/s PF={pdh_snap.pagefile_pct:4.1f}%"
                        f"{pdh_tag} | UI={resp_snap.ui_latency_ms:5.1f} ms | "
                        f"Self={rss_mb:.1f}MB/{cpu_pct:.2f}% | Top: {top_str}"
                    )
        except KeyboardInterrupt:
            if not json_output:
                console.print("\n[yellow]Monitor stopped.[/yellow]")


@app.command()
def bench(
    scenario: Annotated[
        str, typer.Option("--scenario", "-s", help="Scenario code: A, B, or C.")
    ] = "A",
    duration: Annotated[
        int | None, typer.Option("--duration", "-d", help="Duration in seconds.")
    ] = None,
    output_dir: Annotated[
        Path | None, typer.Option("--out", "-o", help="Output directory for CSV and charts.")
    ] = None,
    config_path: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to TOML config file.")
    ] = None,
    no_charts: Annotated[
        bool, typer.Option("--no-charts", help="Skip PNG chart generation.")
    ] = False,
) -> None:
    """Run a 1 Hz repeatable benchmark capture and export CSV + charts."""
    cfg = load_config(config_path)
    spec = get_scenario(scenario)
    run_duration = duration if duration is not None else spec.default_duration_sec
    target_dir = output_dir if output_dir is not None else Path(cfg.bench.output_dir)

    console.print(
        f"[bold cyan]Starting Scenario {spec.code} ({spec.name})[/bold cyan]: "
        f"{spec.description} Duration={run_duration}s"
    )
    harness = BenchmarkHarness(cfg)

    def _progress(rec: object) -> None:
        from memguard.bench.harness import SampleRecord

        assert isinstance(rec, SampleRecord)
        if rec.elapsed_s == 1 or rec.elapsed_s % 15 == 0 or rec.elapsed_s == run_duration:
            console.print(
                f"  t={rec.elapsed_s:>4}s | Pressure={rec.pressure.ewma_score:5.1f} | "
                f"Avail={rec.memory.avail_mb:6.0f} MB | Commit={rec.memory.commit_pct:5.1f}% | "
                f"PgIn={rec.pdh.pages_input_sec:5.1f}/s | "
                f"UI={rec.responsiveness.ui_latency_ms:5.1f} ms"
            )

    result = harness.run(
        scenario=spec.code,
        duration_sec=run_duration,
        output_dir=target_dir,
        on_sample=_progress,
    )

    chart_paths: list[Path] = []
    if not no_charts:
        chart_paths = generate_benchmark_charts(
            result.csv_path,
            output_dir=target_dir,
            stutter_threshold_ms=cfg.monitor.stutter_threshold_ms,
        )

    _print_summary_table(result.summary)
    console.print(f"[green]CSV saved:[/green] {result.csv_path}")
    console.print(f"[green]Summary saved:[/green] {result.summary_path}")
    for cp in chart_paths:
        console.print(f"[green]Chart saved:[/green] {cp}")


@app.command()
def report(
    csv_path: Annotated[
        Path | None, typer.Option("--csv", help="Benchmark CSV file to summarize and plot.")
    ] = None,
    output_dir: Annotated[
        Path | None, typer.Option("--out", "-o", help="Directory for generated charts.")
    ] = None,
) -> None:
    """Summarize a benchmark CSV and render charts (full HTML report in Phase 5)."""
    target_csv = csv_path
    if target_csv is None:
        candidates = sorted(Path("benchmarks/baseline").rglob("*.csv"))
        if not candidates:
            console.print("[red]No CSV files found under benchmarks/baseline.[/red]")
            raise typer.Exit(code=1)
        target_csv = candidates[-1]

    summary = summarize_csv(target_csv)
    charts = generate_benchmark_charts(target_csv, output_dir=output_dir)
    _print_summary_table(summary)
    for cp in charts:
        console.print(f"[green]Chart generated:[/green] {cp}")
    console.print("[dim]Note: One-page HTML portfolio report will be added in Phase 5.[/dim]")


@app.command()
def run(
    active: Annotated[
        bool, typer.Option("--active/--dry-run", help="Enable active throttling (Phase 2).")
    ] = False,
) -> None:
    """Run the adaptive memory-pressure manager (implemented in Phase 2)."""
    mode = "active" if active else "dry-run"
    console.print(
        f"[yellow]memguard run (--{mode}) is scheduled for Phase 2.[/yellow] "
        "Use `memguard monitor` or `memguard bench` in Phase 1."
    )


@app.command("restore-all")
def restore_all() -> None:
    """Restore any throttled or modified processes (implemented in Phase 2)."""
    console.print(
        "[yellow]memguard restore-all is scheduled for Phase 2.[/yellow] "
        "No processes are modified in Phase 1."
    )


def _print_summary_table(summary: dict[str, object]) -> None:
    table = Table(title=f"Benchmark Summary — Scenario {summary.get('scenario')}")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")

    ui = summary.get("ui_latency_ms", {})
    ps = summary.get("pressure_score", {})
    avail = summary.get("available_mb", {})
    commit = summary.get("commit_pct", {})
    pg_in = summary.get("pages_input_sec", {})
    pf = summary.get("pagefile_pct", {})
    oh = summary.get("self_overhead", {})

    assert isinstance(ui, dict)
    assert isinstance(ps, dict)
    assert isinstance(avail, dict)
    assert isinstance(commit, dict)
    assert isinstance(pg_in, dict)
    assert isinstance(pf, dict)
    assert isinstance(oh, dict)

    table.add_row(
        "Samples / Duration", f"{summary.get('samples')} ({summary.get('duration_sec')}s)"
    )
    table.add_row("PDH Samples Available", str(summary.get("pdh_available_samples")))
    table.add_row(
        "Pressure Score (med / p95 / max)",
        f"{ps.get('median')} / {ps.get('p95')} / {ps.get('max')}",
    )
    table.add_row("Available RAM MB (min / med)", f"{avail.get('min')} / {avail.get('median')}")
    table.add_row("Commit % (med / max)", f"{commit.get('median')}% / {commit.get('max')}%")
    table.add_row(
        "Pages Input/sec (med / p95 / max)",
        f"{pg_in.get('median')} / {pg_in.get('p95')} / {pg_in.get('max')}",
    )
    table.add_row("Pagefile % (med / max)", f"{pf.get('median')}% / {pf.get('max')}%")
    table.add_row(
        "UI Latency ms (med / p95 / max)",
        f"{ui.get('median')} / {ui.get('p95')} / {ui.get('max')}",
    )
    table.add_row("Stutter Events (>200 ms)", str(summary.get("stutter_events")))
    table.add_row("Self RSS MB (med / max)", f"{oh.get('rss_mb_median')} / {oh.get('rss_mb_max')}")
    table.add_row(
        "Self CPU % total (mean / max)",
        f"{oh.get('cpu_pct_mean')}% / {oh.get('cpu_pct_max')}%",
    )
    console.print(table)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
