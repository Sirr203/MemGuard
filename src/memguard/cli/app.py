"""Typer CLI entrypoint for MemGuard."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import psutil
import typer
from rich.console import Console
from rich.table import Table

from memguard import __version__
from memguard.actuators.ledger import ActionLedger
from memguard.bench.charts import generate_benchmark_charts
from memguard.bench.compare import (
    compare_multi_runs,
    compare_summaries,
    load_summary,
)
from memguard.bench.harness import BenchmarkHarness, summarize_csv
from memguard.bench.report import (
    generate_multi_config_html_report,
    generate_single_csv_html_report,
)
from memguard.bench.scenarios import get_scenario
from memguard.config.loader import load_config
from memguard.monitor.memory import read_system_memory, read_top_processes
from memguard.monitor.pdh import PdhSampler
from memguard.monitor.pressure import PressureScorer
from memguard.monitor.responsiveness import ResponsivenessMonitor
from memguard.runner import RunTickSummary, run_manager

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
def run(
    active: Annotated[
        bool,
        typer.Option(
            "--active/--dry-run",
            help="Opt in to active Win32 throttling; default is safe --dry-run.",
        ),
    ] = False,
    duration: Annotated[
        int, typer.Option("--duration", "-d", help="Duration in seconds (0 = run until Ctrl+C).")
    ] = 0,
    interval: Annotated[
        float | None, typer.Option("--interval", "-i", help="Control loop interval in seconds.")
    ] = None,
    config_path: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to TOML config file.")
    ] = None,
    log_dir: Annotated[
        Path | None, typer.Option("--log-dir", help="Directory for JSONL decision logs.")
    ] = None,
    browser_discard: Annotated[
        bool,
        typer.Option(
            "--browser-discard/--no-browser-discard",
            help="Allow Step 4 browser tab discarding via Native Messaging.",
        ),
    ] = True,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit JSON status lines.")
    ] = False,
) -> None:
    """Run the adaptive memory-pressure manager (defaults to --dry-run)."""
    cfg = load_config(config_path)
    dry_run = not active

    if not json_output:
        badge = "[yellow]DRY-RUN (safe)[/yellow]" if dry_run else "[bold red]ACTIVE[/bold red]"
        console.print(
            f"[bold cyan]MemGuard Manager[/bold cyan] mode={badge} (Ctrl+C to restore & exit)"
        )

    def _on_tick(tick: RunTickSummary) -> None:
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "step": tick.step,
                        "ts": tick.timestamp_iso,
                        "level": tick.level,
                        "pressure": tick.pressure.ewma_score,
                        "avail_mb": tick.avail_mb,
                        "commit_pct": tick.commit_pct,
                        "pages_input_sec": tick.pages_input_sec,
                        "throttled_pids": tick.active_throttled_pids,
                        "events": [e.to_dict() for e in tick.events],
                    }
                )
            )
            return

        if tick.step == 1 or tick.step % 10 == 0 or tick.events:
            console.print(
                f"[{tick.step:>4}] {tick.level:<8} P={tick.pressure.ewma_score:5.1f} | "
                f"Avail={tick.avail_mb:6.0f}MB Commit={tick.commit_pct:5.1f}% | "
                f"Throttled={tick.active_throttled_pids} | "
                f"Self={tick.self_rss_mb:.1f}MB/{tick.self_cpu_pct:.2f}%"
            )
            for ev in tick.events:
                prefix = "DRY-RUN" if ev.dry_run else "ACTIVE"
                console.print(
                    f"   -> [{prefix}] {ev.action} pid={ev.pid} ({ev.name}): "
                    f"{ev.detail} [{ev.reason}]"
                )

    summary = run_manager(
        cfg,
        dry_run=dry_run,
        duration_sec=duration,
        interval_sec=interval,
        log_dir=log_dir,
        enable_browser_discard=browser_discard,
        on_tick=_on_tick,
    )
    if not json_output:
        console.print(
            f"[green]Manager stopped.[/green] Samples={summary.samples}, "
            f"Events={summary.actions_logged}, RestoredOnExit={summary.restored_on_exit}, "
            f"MaxRSS={summary.rss_mb_max:.1f}MB, MeanCPU={summary.cpu_pct_mean:.3f}%"
        )
        console.print(f"[green]Decision log:[/green] {summary.log_path}")


@app.command("restore-all")
def restore_all(
    config_path: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to TOML config file.")
    ] = None,
    log_dir: Annotated[
        Path | None, typer.Option("--log-dir", help="Directory containing active_state.json.")
    ] = None,
    verify: Annotated[
        bool,
        typer.Option(
            "--verify",
            help="Verify all accessible user processes have normal memory priority and no EcoQoS.",
        ),
    ] = False,
) -> None:
    """Undo all active throttles or suspends recorded in active_state.json."""
    cfg = load_config(config_path)
    target_dir = log_dir if log_dir is not None else Path(cfg.logging.log_dir)
    state_file = target_dir / "active_state.json"
    results = ActionLedger.restore_from_state_file(state_file)
    if not results:
        console.print("[green]No pending active throttles found to restore.[/green]")
    else:
        for res in results:
            status = "[green]OK[/green]" if res.ok else f"[red]ERR ({res.error})[/red]"
            console.print(f"  {status} pid={res.pid} ({res.name}) {res.action}: {res.detail}")

    if verify:
        from memguard.activity.tracker import ActivityTracker
        from memguard.actuators.eco_qos import get_power_throttling
        from memguard.actuators.memory_priority import get_memory_priority

        if state_file.exists():
            console.print(f"[red]Verification failed: {state_file} still exists.[/red]")
            raise typer.Exit(code=1)

        # Check the most recent active decision log (if any) to confirm every PID
        # touched by MemGuard is either exited or back at its pre-throttle priority.
        recent_logs = sorted(target_dir.glob("decisions_active_*.jsonl"))
        if not recent_logs:
            recent_logs = sorted(Path("benchmarks").rglob("*_active_*_decisions.jsonl"))

        touched_pids: dict[int, tuple[str, set[str]]] = {}
        if recent_logs:
            latest = recent_logs[-1]
            for line in latest.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                pid_val = int(rec.get("pid", 0))
                act = str(rec.get("action", ""))
                detail = str(rec.get("detail", ""))
                if pid_val > 4 and act in ("memory_priority", "eco_qos"):
                    if detail.startswith("already_"):
                        continue
                    pname, acts = touched_pids.get(pid_val, (str(rec.get("name", "")), set()))
                    acts.add(act)
                    touched_pids[pid_val] = (pname, acts)

        live_pids = {p.pid for p in ActivityTracker().sample().processes if p.accessible}
        still_throttled: list[str] = []
        for pid_val, (pname, acts) in touched_pids.items():
            if pid_val not in live_pids:
                continue
            if "memory_priority" in acts:
                prio = get_memory_priority(pid_val)
                if prio is not None and prio < 5:
                    still_throttled.append(f"pid={pid_val}({pname}) mem_prio={prio}")
            if "eco_qos" in acts and pname.lower() not in {
                "browser.exe",
                "chrome.exe",
                "msedge.exe",
                "steamwebhelper.exe",
            }:
                qos = get_power_throttling(pid_val)
                if qos == (1, 1):
                    still_throttled.append(f"pid={pid_val}({pname}) eco_qos={qos}")

        if still_throttled:
            console.print(f"[yellow]Residual throttled PIDs ({len(still_throttled)}):[/yellow]")
            for item in still_throttled[:15]:
                console.print(f"  - {item}")
        else:
            console.print(
                f"[green]Verification passed: state file absent and 0/{len(touched_pids)} "
                "recently touched PIDs remain throttled by MemGuard.[/green]"
            )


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
    mode: Annotated[
        Literal["off", "dry-run", "active"],
        typer.Option(
            "--mode", "-m", help="Controller mode during benchmark: off, dry-run, active."
        ),
    ] = "off",
    browser_discard: Annotated[
        bool,
        typer.Option(
            "--browser-discard/--no-browser-discard",
            help="Enable Step 4 browser tab discard when controller is active/dry-run.",
        ),
    ] = True,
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
        f"{spec.description} Duration={run_duration}s, Controller={mode}"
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
        controller_mode=mode,
        enable_browser_discard=browser_discard,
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
    if result.decision_log_path is not None:
        console.print(f"[green]Decision log saved:[/green] {result.decision_log_path}")
    for cp in chart_paths:
        console.print(f"[green]Chart saved:[/green] {cp}")


@app.command()
def compare(
    before: Annotated[Path, typer.Option("--before", help="Baseline summary JSON file.")],
    after: Annotated[Path, typer.Option("--after", help="After-optimization summary JSON file.")],
) -> None:
    """Compare before/after benchmark summary JSON files."""
    before_data = load_summary(before)
    after_data = load_summary(after)
    rows = compare_summaries(before_data, after_data)

    table = Table(title="MemGuard Before vs After Comparison")
    table.add_column("Metric", style="cyan")
    table.add_column("Before", justify="right")
    table.add_column("After", justify="right")
    table.add_column("Delta", justify="right")
    table.add_column("% Change", justify="right")

    for row in rows:
        pct_str = f"{row.pct_change:+.1f}%" if row.pct_change is not None else "n/a"
        table.add_row(
            row.metric,
            f"{row.before} {row.unit}",
            f"{row.after} {row.unit}",
            f"{row.delta:+} {row.unit}",
            pct_str,
        )
    console.print(table)


@app.command("bench-multi")
def bench_multi(
    scenario: Annotated[
        str, typer.Option("--scenario", "-s", help="Scenario code: A, B, or C.")
    ] = "B",
    runs: Annotated[int, typer.Option("--runs", "-r", help="Repeated runs count.")] = 3,
    duration: Annotated[
        int | None, typer.Option("--duration", "-d", help="Duration per run in seconds.")
    ] = None,
    cooldown: Annotated[
        int, typer.Option("--cooldown", help="Seconds to wait between repeated runs.")
    ] = 10,
    output_dir: Annotated[
        Path | None, typer.Option("--out", "-o", help="Output directory for repeated runs.")
    ] = None,
    config_path: Annotated[
        Path | None, typer.Option("--config", "-c", help="Path to TOML config file.")
    ] = None,
    mode: Annotated[
        Literal["off", "dry-run", "active"],
        typer.Option("--mode", "-m", help="Controller mode: off, dry-run, active."),
    ] = "off",
    browser_discard: Annotated[
        bool,
        typer.Option(
            "--browser-discard/--no-browser-discard",
            help="Enable Step 4 browser tab discard when controller is active/dry-run.",
        ),
    ] = True,
) -> None:
    """Run a scenario multiple times under identical conditions for mean & spread analysis."""
    cfg = load_config(config_path)
    spec = get_scenario(scenario)
    run_duration = duration if duration is not None else spec.default_duration_sec
    target_dir = output_dir if output_dir is not None else Path(cfg.bench.output_dir)
    harness = BenchmarkHarness(cfg)

    for idx in range(1, runs + 1):
        console.print(
            f"[bold cyan]Run {idx}/{runs}[/bold cyan] — Scenario {spec.code} "
            f"(mode={mode}, browser_discard={browser_discard}, duration={run_duration}s)"
        )
        res = harness.run(
            scenario=spec.code,
            duration_sec=run_duration,
            output_dir=target_dir,
            controller_mode=mode,
            enable_browser_discard=browser_discard,
        )
        generate_benchmark_charts(
            res.csv_path,
            output_dir=target_dir,
            stutter_threshold_ms=cfg.monitor.stutter_threshold_ms,
        )
        console.print(f"  Saved {res.summary_path.name}")
        if idx < runs and cooldown > 0:
            console.print(f"  Cooling down {cooldown}s before next run...")
            time.sleep(cooldown)


@app.command("compare-multi")
def compare_multi(
    before_dir: Annotated[Path, typer.Option("--before-dir", help="Baseline summaries dir.")],
    after_dir: Annotated[Path, typer.Option("--after-dir", help="Active summaries dir.")],
    pattern: Annotated[
        str, typer.Option("--pattern", help="Glob pattern for summary JSON files.")
    ] = "*_summary.json",
) -> None:
    """Compare repeated benchmark runs using mean, min..max spread, and overlap checks."""
    before_files = sorted(before_dir.glob(pattern))
    after_files = sorted(after_dir.glob(pattern))
    if not before_files or not after_files:
        console.print("[red]Missing summary JSON files in one or both directories.[/red]")
        raise typer.Exit(code=1)

    rows = compare_multi_runs(
        [load_summary(p) for p in before_files],
        [load_summary(p) for p in after_files],
    )
    table = Table(
        title=f"Multi-Run Comparison (before n={len(before_files)} vs after n={len(after_files)})"
    )
    table.add_column("Metric", style="cyan")
    table.add_column("Before mean [min..max]", justify="right")
    table.add_column("After mean [min..max]", justify="right")
    table.add_column("Mean Delta", justify="right")
    table.add_column("Verdict", style="yellow")

    for r in rows:
        pct = f" ({r.pct_change:+.1f}%)" if r.pct_change is not None else ""
        table.add_row(
            r.metric,
            f"{r.before.mean} [{r.before.minimum}..{r.before.maximum}] {r.unit}",
            f"{r.after.mean} [{r.after.minimum}..{r.after.maximum}] {r.unit}",
            f"{r.mean_delta:+}{pct}",
            r.verdict,
        )
    console.print(table)


@app.command("browser-status")
def browser_status(
    wait_sec: Annotated[
        int, typer.Option("--wait", "-w", help="Seconds to listen on the Named Pipe.")
    ] = 8,
) -> None:
    """Listen on the MemGuard Named Pipe to verify extension Native Messaging connectivity."""
    from memguard.browser_bridge.bridge import BrowserBridgeServer

    console.print(
        f"[cyan]Listening on Named Pipe for {wait_sec}s (no network ports opened)...[/cyan]"
    )
    with BrowserBridgeServer() as bridge:
        console.print(f"Pipe: {bridge.pipe_name}")
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            if bridge.connected_clients_count() > 0:
                tabs = bridge.get_tabs()
                console.print(
                    f"[green]Connected![/green] Clients={bridge.connected_clients_count()}, "
                    f"Tabs reported={len(tabs)}, "
                    f"Discarded={sum(1 for t in tabs if t.discarded)}"
                )
                return
            time.sleep(0.5)
    console.print(
        "[yellow]No browser extension connected within timeout. "
        "Ensure the MV3 extension is loaded and Native Host is registered.[/yellow]"
    )


@app.command()
def report(
    csv_path: Annotated[
        Path | None, typer.Option("--csv", help="Single benchmark CSV file to summarize and plot.")
    ] = None,
    bench_dir: Annotated[
        Path | None,
        typer.Option(
            "--bench-dir",
            help="Multi-config benchmark folder (c1_baseline_off / c2 / c3).",
        ),
    ] = None,
    output_dir: Annotated[
        Path | None, typer.Option("--out", "-o", help="Directory for generated charts/report.")
    ] = None,
    html_out: Annotated[
        Path | None, typer.Option("--html", help="Explicit output path for the HTML report.")
    ] = None,
    baseline_fixed: Annotated[
        Path | None,
        typer.Option("--baseline-fixed", help="Optional fixed-pagefile tier directory."),
    ] = Path("benchmarks/baseline/fixed_pagefile"),
    baseline_managed: Annotated[
        Path | None,
        typer.Option("--baseline-managed", help="Optional system-managed tier directory."),
    ] = Path("benchmarks/baseline/system_managed"),
) -> None:
    """Generate a single-file HTML portfolio report and PNG charts from benchmark outputs."""
    target_bench = bench_dir
    if target_bench is None and csv_path is None:
        default_phase3 = Path("benchmarks/phase3_final")
        if (default_phase3 / "c1_baseline_off").exists():
            target_bench = default_phase3

    if target_bench is not None:
        out_html = html_out or ((output_dir or target_bench) / "memguard_report.html")
        fixed = baseline_fixed if (baseline_fixed and baseline_fixed.exists()) else None
        managed = baseline_managed if (baseline_managed and baseline_managed.exists()) else None
        report_path = generate_multi_config_html_report(
            target_bench,
            out_html,
            baseline_fixed_dir=fixed,
            baseline_managed_dir=managed,
        )
        console.print(f"[green]HTML portfolio report generated:[/green] {report_path}")
        return

    target_csv = csv_path
    if target_csv is None:
        candidates = sorted(Path("benchmarks/baseline").rglob("*.csv"))
        if not candidates:
            candidates = sorted(Path("samples").rglob("*.csv"))
        if not candidates:
            console.print("[red]No CSV files found under benchmarks/ or samples/.[/red]")
            raise typer.Exit(code=1)
        target_csv = candidates[-1]

    summary = summarize_csv(target_csv)
    charts = generate_benchmark_charts(target_csv, output_dir=output_dir)
    out_html = html_out or ((output_dir or target_csv.parent) / f"{target_csv.stem}_report.html")
    report_path = generate_single_csv_html_report(target_csv, summary, charts, out_html)
    _print_summary_table(summary)
    for cp in charts:
        console.print(f"[green]Chart generated:[/green] {cp}")
    console.print(f"[green]HTML report generated:[/green] {report_path}")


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
    if "policy_actions" in summary:
        table.add_row("Policy Actions", json.dumps(summary["policy_actions"]))
    console.print(table)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
