"""1 Hz benchmark sampling harness, CSV logger, and summary statistics."""

from __future__ import annotations

import csv
import json
import os
import statistics
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import psutil

from memguard.activity.tracker import ActivityTracker
from memguard.actuators.ledger import ActionLedger
from memguard.browser_bridge.bridge import BrowserBridgeServer
from memguard.config.schema import MemGuardConfig
from memguard.monitor.memory import (
    ProcessMemInfo,
    SystemMemorySnapshot,
    read_system_memory,
    read_top_processes,
)
from memguard.monitor.pdh import PdhSampler, PdhSnapshot
from memguard.monitor.pressure import PressureBreakdown, PressureScorer
from memguard.monitor.responsiveness import ResponsivenessMonitor, ResponsivenessSnapshot
from memguard.policy.engine import RulePolicyEngine

CSV_COLUMNS: tuple[str, ...] = (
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
)


@dataclass(frozen=True, slots=True)
class SampleRecord:
    """Single 1 Hz observation collected by MemGuard."""

    timestamp_iso: str
    elapsed_s: int
    scenario: str
    pressure: PressureBreakdown
    memory: SystemMemorySnapshot
    pdh: PdhSnapshot
    responsiveness: ResponsivenessSnapshot
    self_rss_mb: float
    self_cpu_pct: float
    top_processes: list[ProcessMemInfo]

    def to_csv_row(self) -> dict[str, object]:
        top_json = json.dumps(
            [
                {
                    "pid": p.pid,
                    "name": p.name,
                    "ws_mb": p.working_set_mb,
                    "priv_mb": p.private_mb,
                }
                for p in self.top_processes
            ],
            separators=(",", ":"),
        )
        return {
            "timestamp_iso": self.timestamp_iso,
            "elapsed_s": self.elapsed_s,
            "scenario": self.scenario,
            "pressure_score": self.pressure.ewma_score,
            "pressure_raw": self.pressure.raw_score,
            "avail_mb": self.memory.avail_mb,
            "total_usable_mb": self.memory.total_usable_mb,
            "commit_mb": self.memory.commit_mb,
            "commit_limit_mb": self.memory.commit_limit_mb,
            "commit_pct": self.memory.commit_pct,
            "pages_input_sec": round(self.pdh.pages_input_sec, 2),
            "pages_output_sec": round(self.pdh.pages_output_sec, 2),
            "pagefile_pct": round(self.pdh.pagefile_pct, 2),
            "pdh_available": self.pdh.available,
            "sched_delay_ms": self.responsiveness.sched_delay_ms,
            "msg_roundtrip_ms": self.responsiveness.msg_roundtrip_ms,
            "ui_latency_ms": self.responsiveness.ui_latency_ms,
            "stutter_event": int(self.responsiveness.stutter_event),
            "self_rss_mb": self.self_rss_mb,
            "self_cpu_pct": self.self_cpu_pct,
            "top10_processes_json": top_json,
        }


def percentile(values: list[float], p: float) -> float:
    """Compute linear-interpolated percentile ``p`` in ``[0, 100]`` without external deps."""
    if not values:
        return 0.0
    if p <= 0.0:
        return min(values)
    if p >= 100.0:
        return max(values)
    ordered = sorted(values)
    pos = (len(ordered) - 1) * (p / 100.0)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    frac = pos - low
    return ordered[low] * (1.0 - frac) + ordered[high] * frac


def summarize_samples(records: list[SampleRecord], *, scenario: str) -> dict[str, object]:
    """Compute honest summary statistics across collected samples."""
    if not records:
        return {"scenario": scenario, "samples": 0}

    latencies = [r.responsiveness.ui_latency_ms for r in records]
    sched_delays = [r.responsiveness.sched_delay_ms for r in records]
    msg_rtts = [r.responsiveness.msg_roundtrip_ms for r in records]
    pressures = [r.pressure.ewma_score for r in records]
    avail_mbs = [r.memory.avail_mb for r in records]
    commit_pcts = [r.memory.commit_pct for r in records]
    pages_in = [r.pdh.pages_input_sec for r in records]
    pagefile_pcts = [r.pdh.pagefile_pct for r in records]
    rss_mbs = [r.self_rss_mb for r in records]
    cpu_pcts = [r.self_cpu_pct for r in records]

    proc_peaks: dict[str, float] = defaultdict(float)
    proc_samples: dict[str, list[float]] = defaultdict(list)
    for rec in records:
        for proc in rec.top_processes:
            proc_samples[proc.name].append(proc.working_set_mb)
            if proc.working_set_mb > proc_peaks[proc.name]:
                proc_peaks[proc.name] = proc.working_set_mb

    top_process_summary = sorted(
        (
            {
                "name": name,
                "median_ws_mb": round(statistics.median(ws_list), 2),
                "peak_ws_mb": round(proc_peaks[name], 2),
            }
            for name, ws_list in proc_samples.items()
        ),
        key=lambda item: item["peak_ws_mb"],
        reverse=True,
    )[:10]

    return {
        "scenario": scenario,
        "samples": len(records),
        "duration_sec": records[-1].elapsed_s,
        "pdh_available_samples": sum(1 for r in records if r.pdh.available),
        "pressure_score": {
            "median": round(statistics.median(pressures), 2),
            "p95": round(percentile(pressures, 95), 2),
            "max": round(max(pressures), 2),
        },
        "available_mb": {
            "min": round(min(avail_mbs), 2),
            "median": round(statistics.median(avail_mbs), 2),
            "max": round(max(avail_mbs), 2),
        },
        "commit_pct": {
            "median": round(statistics.median(commit_pcts), 2),
            "max": round(max(commit_pcts), 2),
        },
        "pages_input_sec": {
            "median": round(statistics.median(pages_in), 2),
            "p95": round(percentile(pages_in, 95), 2),
            "max": round(max(pages_in), 2),
        },
        "pagefile_pct": {
            "median": round(statistics.median(pagefile_pcts), 2),
            "max": round(max(pagefile_pcts), 2),
        },
        "ui_latency_ms": {
            "median": round(statistics.median(latencies), 2),
            "p95": round(percentile(latencies, 95), 2),
            "max": round(max(latencies), 2),
            "sched_delay_p95": round(percentile(sched_delays, 95), 2),
            "msg_roundtrip_p95": round(percentile(msg_rtts, 95), 2),
        },
        "stutter_events": sum(1 for r in records if r.responsiveness.stutter_event),
        "self_overhead": {
            "rss_mb_median": round(statistics.median(rss_mbs), 2),
            "rss_mb_max": round(max(rss_mbs), 2),
            "cpu_pct_mean": round(statistics.mean(cpu_pcts), 3),
            "cpu_pct_max": round(max(cpu_pcts), 3),
        },
        "top_processes_peak": top_process_summary,
    }


def summarize_csv(csv_path: Path, *, scenario: str | None = None) -> dict[str, object]:
    """Read an existing benchmark CSV file and return summary statistics."""
    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            rows.append(row)

    if not rows:
        return {"scenario": scenario or "unknown", "samples": 0}

    resolved_scenario = scenario or rows[0].get("scenario", "unknown")
    latencies = [float(r["ui_latency_ms"]) for r in rows]
    sched_delays = [float(r["sched_delay_ms"]) for r in rows]
    msg_rtts = [float(r["msg_roundtrip_ms"]) for r in rows]
    pressures = [float(r["pressure_score"]) for r in rows]
    avail_mbs = [float(r["avail_mb"]) for r in rows]
    commit_pcts = [float(r["commit_pct"]) for r in rows]
    pages_in = [float(r["pages_input_sec"]) for r in rows]
    pagefile_pcts = [float(r["pagefile_pct"]) for r in rows]
    rss_mbs = [float(r["self_rss_mb"]) for r in rows]
    cpu_pcts = [float(r["self_cpu_pct"]) for r in rows]

    proc_peaks: dict[str, float] = defaultdict(float)
    proc_samples: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        for proc in json.loads(row["top10_processes_json"]):
            name = str(proc["name"])
            ws_mb = float(proc["ws_mb"])
            proc_samples[name].append(ws_mb)
            if ws_mb > proc_peaks[name]:
                proc_peaks[name] = ws_mb

    top_process_summary = sorted(
        (
            {
                "name": name,
                "median_ws_mb": round(statistics.median(ws_list), 2),
                "peak_ws_mb": round(proc_peaks[name], 2),
            }
            for name, ws_list in proc_samples.items()
        ),
        key=lambda item: item["peak_ws_mb"],
        reverse=True,
    )[:10]

    return {
        "scenario": resolved_scenario,
        "samples": len(rows),
        "duration_sec": int(float(rows[-1]["elapsed_s"])),
        "pdh_available_samples": sum(1 for r in rows if r["pdh_available"].lower() == "true"),
        "pressure_score": {
            "median": round(statistics.median(pressures), 2),
            "p95": round(percentile(pressures, 95), 2),
            "max": round(max(pressures), 2),
        },
        "available_mb": {
            "min": round(min(avail_mbs), 2),
            "median": round(statistics.median(avail_mbs), 2),
            "max": round(max(avail_mbs), 2),
        },
        "commit_pct": {
            "median": round(statistics.median(commit_pcts), 2),
            "max": round(max(commit_pcts), 2),
        },
        "pages_input_sec": {
            "median": round(statistics.median(pages_in), 2),
            "p95": round(percentile(pages_in, 95), 2),
            "max": round(max(pages_in), 2),
        },
        "pagefile_pct": {
            "median": round(statistics.median(pagefile_pcts), 2),
            "max": round(max(pagefile_pcts), 2),
        },
        "ui_latency_ms": {
            "median": round(statistics.median(latencies), 2),
            "p95": round(percentile(latencies, 95), 2),
            "max": round(max(latencies), 2),
            "sched_delay_p95": round(percentile(sched_delays, 95), 2),
            "msg_roundtrip_p95": round(percentile(msg_rtts, 95), 2),
        },
        "stutter_events": sum(int(float(r["stutter_event"])) for r in rows),
        "self_overhead": {
            "rss_mb_median": round(statistics.median(rss_mbs), 2),
            "rss_mb_max": round(max(rss_mbs), 2),
            "cpu_pct_mean": round(statistics.mean(cpu_pcts), 3),
            "cpu_pct_max": round(max(cpu_pcts), 3),
        },
        "top_processes_peak": top_process_summary,
    }


@dataclass(frozen=True, slots=True)
class BenchmarkRunResult:
    """Artifacts produced by a single benchmark run."""

    csv_path: Path
    summary_path: Path
    summary: dict[str, object]
    decision_log_path: Path | None = None


class BenchmarkHarness:
    """Runs 1 Hz baseline/comparison telemetry capture to CSV and JSON summary."""

    def __init__(self, config: MemGuardConfig) -> None:
        self._config = config
        self._scorer = PressureScorer(config.pressure)
        self._proc = psutil.Process(os.getpid())
        self._logical_cpus = psutil.cpu_count(logical=True) or 1
        # Prime psutil CPU counter so the first 1s sample reflects real usage.
        self._proc.cpu_percent(interval=None)

    def run(
        self,
        *,
        scenario: str,
        duration_sec: int,
        output_dir: Path,
        controller_mode: Literal["off", "dry-run", "active"] = "off",
        enable_browser_discard: bool = True,
        on_sample: Callable[[SampleRecord], None] | None = None,
    ) -> BenchmarkRunResult:
        """Execute a benchmark capture loop at ``sample_interval_sec`` resolution."""
        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        safe_scenario = scenario.lower().replace(" ", "_")
        mode_suffix = "" if controller_mode == "off" else f"_{controller_mode.replace('-', '')}"
        csv_path = output_dir / f"scenario_{safe_scenario}{mode_suffix}_{stamp}.csv"
        summary_path = output_dir / f"scenario_{safe_scenario}{mode_suffix}_{stamp}_summary.json"
        decision_log_path = (
            output_dir / f"scenario_{safe_scenario}{mode_suffix}_{stamp}_decisions.jsonl"
            if controller_mode != "off"
            else None
        )

        interval = self._config.monitor.sample_interval_sec
        flush_every = self._config.bench.flush_every_samples
        records: list[SampleRecord] = []

        self._scorer.reset()

        tracker: ActivityTracker | None = None
        ledger: ActionLedger | None = None
        engine: RulePolicyEngine | None = None
        bridge: BrowserBridgeServer | None = None
        action_counts: Counter[str] = Counter()

        if controller_mode != "off":
            tracker = ActivityTracker(
                terminal_hosts=self._config.safety.terminal_hosts,
                io_busy_bytes_per_sec=self._config.activity.io_busy_bytes_per_sec,
                self_pid=os.getpid(),
            )
            ledger = ActionLedger(
                dry_run=(controller_mode == "dry-run"),
                state_file=Path(self._config.logging.log_dir) / "active_state.json",
            )
            engine = RulePolicyEngine(self._config, self_pid=os.getpid())
            if enable_browser_discard and self._config.browser.enable_tab_discard:
                bridge = BrowserBridgeServer()
                bridge.start()

        log_handle = (
            decision_log_path.open("w", encoding="utf-8") if decision_log_path is not None else None
        )

        try:
            with (
                PdhSampler() as pdh_sampler,
                ResponsivenessMonitor(
                    timer_interval_ms=self._config.monitor.timer_probe_interval_ms,
                    stutter_threshold_ms=self._config.monitor.stutter_threshold_ms,
                ) as resp_monitor,
                csv_path.open("w", encoding="utf-8", newline="") as handle,
            ):
                writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
                writer.writeheader()

                start_mono = time.monotonic()
                next_tick = start_mono + interval
                total_steps = max(1, int(round(duration_sec / interval)))

                for step in range(1, total_steps + 1):
                    now_mono = time.monotonic()
                    sleep_for = next_tick - now_mono
                    if sleep_for > 0:
                        time.sleep(sleep_for)
                    next_tick += interval

                    ts_iso = datetime.now(UTC).isoformat(timespec="seconds")
                    mem_snap = read_system_memory()
                    pdh_snap = pdh_sampler.sample()
                    resp_snap = resp_monitor.sample()
                    top_procs = pdh_sampler.read_top_processes(
                        limit=self._config.monitor.top_processes_count
                    )
                    if top_procs is None:
                        top_procs = read_top_processes(
                            limit=self._config.monitor.top_processes_count
                        )
                    pressure_bd = self._scorer.score(
                        avail_mb=mem_snap.avail_mb,
                        commit_ratio=mem_snap.commit_ratio,
                        pages_input_sec=pdh_snap.pages_input_sec,
                        pagefile_pct=pdh_snap.pagefile_pct,
                        pages_output_sec=pdh_snap.pages_output_sec,
                    )

                    if tracker is not None and engine is not None and ledger is not None:
                        frame = tracker.sample(now_mono=time.monotonic())
                        live_tabs = bridge.get_tabs() if bridge is not None else None
                        events = engine.step(
                            pressure_score=pressure_bd.ewma_score,
                            frame=frame,
                            ledger=ledger,
                            commit_pct=mem_snap.commit_pct,
                            tabs=live_tabs,
                            browser_bridge=bridge,
                            enable_browser_discard=enable_browser_discard,
                        )
                        for ev in events:
                            action_counts[ev.action] += 1
                            if log_handle is not None:
                                log_handle.write(json.dumps({"ts": ts_iso, **ev.to_dict()}) + "\n")
                        if bridge is not None:
                            for outcome in bridge.pop_discard_results():
                                for item in outcome.get("results", []):  # type: ignore[union-attr]
                                    if isinstance(item, dict) and item.get("ok"):
                                        action_counts["browser_tab_discarded"] += 1
                                if log_handle is not None:
                                    ack = {
                                        "ts": ts_iso,
                                        "action": "browser_discard_ack",
                                        **outcome,
                                    }
                                    log_handle.write(json.dumps(ack) + "\n")
                        if events and log_handle is not None:
                            log_handle.flush()

                    rss_mb = round(self._proc.memory_info().rss / (1024.0 * 1024.0), 2)
                    raw_cpu = self._proc.cpu_percent(interval=None)
                    cpu_pct = round(raw_cpu / self._logical_cpus, 3)

                    record = SampleRecord(
                        timestamp_iso=ts_iso,
                        elapsed_s=step,
                        scenario=scenario,
                        pressure=pressure_bd,
                        memory=mem_snap,
                        pdh=pdh_snap,
                        responsiveness=resp_snap,
                        self_rss_mb=rss_mb,
                        self_cpu_pct=cpu_pct,
                        top_processes=top_procs,
                    )
                    records.append(record)
                    writer.writerow(record.to_csv_row())

                    if step % flush_every == 0:
                        handle.flush()
                    if on_sample is not None:
                        on_sample(record)

                handle.flush()
        finally:
            if ledger is not None:
                restored = ledger.restore_all()
                for res in restored:
                    action_counts[res.action] += 1
                    if log_handle is not None:
                        log_handle.write(
                            json.dumps(
                                {
                                    "ts": datetime.now(UTC).isoformat(timespec="seconds"),
                                    "level": engine.level.name if engine is not None else "EXIT",
                                    "pressure_score": 0.0,
                                    "action": res.action,
                                    "pid": res.pid,
                                    "name": res.name,
                                    "detail": res.detail,
                                    "reason": "bench_exit_restore_all",
                                    "dry_run": res.dry_run,
                                    "ok": res.ok,
                                    "error": res.error,
                                }
                            )
                            + "\n"
                        )
            if log_handle is not None:
                log_handle.close()
            if bridge is not None:
                bridge.stop()

        summary = summarize_samples(records, scenario=scenario)
        summary["controller_mode"] = controller_mode
        summary["browser_discard_enabled"] = bool(
            controller_mode != "off"
            and enable_browser_discard
            and self._config.browser.enable_tab_discard
        )
        if controller_mode != "off":
            summary["policy_actions"] = dict(action_counts)
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return BenchmarkRunResult(
            csv_path=csv_path,
            summary_path=summary_path,
            summary=summary,
            decision_log_path=decision_log_path,
        )
