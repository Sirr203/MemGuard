"""Control loop runner for ``memguard run`` (dry-run by default, opt-in active)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psutil

from memguard.activity.tracker import ActivityTracker
from memguard.actuators.ledger import ActionLedger
from memguard.browser_bridge.bridge import BrowserBridgeServer
from memguard.config.schema import MemGuardConfig
from memguard.monitor.memory import read_system_memory
from memguard.monitor.pdh import PdhSampler
from memguard.monitor.pressure import PressureBreakdown, PressureScorer
from memguard.policy.engine import PolicyEvent, RulePolicyEngine


@dataclass(frozen=True, slots=True)
class RunTickSummary:
    """Telemetry and policy events emitted on a single runner tick."""

    step: int
    timestamp_iso: str
    pressure: PressureBreakdown
    level: str
    avail_mb: float
    commit_pct: float
    pages_input_sec: float
    pagefile_pct: float
    pdh_available: bool
    active_throttled_pids: int
    self_rss_mb: float
    self_cpu_pct: float
    events: list[PolicyEvent]


@dataclass(frozen=True, slots=True)
class ManagerRunSummary:
    """Final statistics returned when ``run_manager`` exits."""

    dry_run: bool
    samples: int
    log_path: Path
    actions_logged: int
    restored_on_exit: int
    rss_mb_max: float
    cpu_pct_mean: float


def run_manager(
    config: MemGuardConfig,
    *,
    dry_run: bool = True,
    duration_sec: int = 0,
    interval_sec: float | None = None,
    log_dir: Path | None = None,
    enable_browser_discard: bool = True,
    on_tick: Callable[[RunTickSummary], None] | None = None,
) -> ManagerRunSummary:
    """Execute the adaptive memory-pressure control loop with guaranteed restore on exit."""
    target_log_dir = log_dir if log_dir is not None else Path(config.logging.log_dir)
    target_log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    mode_tag = "dryrun" if dry_run else "active"
    log_path = target_log_dir / f"decisions_{mode_tag}_{stamp}.jsonl"
    state_file = target_log_dir / "active_state.json"

    step_sec = interval_sec if interval_sec is not None else config.monitor.sample_interval_sec
    self_pid = os.getpid()
    proc = psutil.Process(self_pid)
    logical_cpus = psutil.cpu_count(logical=True) or 1
    proc.cpu_percent(interval=None)

    scorer = PressureScorer(config.pressure)
    tracker = ActivityTracker(
        terminal_hosts=config.safety.terminal_hosts,
        io_busy_bytes_per_sec=config.activity.io_busy_bytes_per_sec,
        self_pid=self_pid,
    )
    ledger = ActionLedger(dry_run=dry_run, state_file=state_file)
    engine = RulePolicyEngine(config, self_pid=self_pid)

    samples = 0
    actions_logged = 0
    rss_samples: list[float] = []
    cpu_samples: list[float] = []
    restored_count = 0

    bridge: BrowserBridgeServer | None = (
        BrowserBridgeServer()
        if (enable_browser_discard and config.browser.enable_tab_discard)
        else None
    )

    with (
        PdhSampler() as pdh,
        log_path.open("a", encoding="utf-8") as log_handle,
    ):
        if bridge is not None:
            bridge.start()
        try:
            start_mono = time.monotonic()
            next_tick = start_mono + step_sec
            max_steps = int(round(duration_sec / step_sec)) if duration_sec > 0 else 0

            while max_steps <= 0 or samples < max_steps:
                sleep_for = next_tick - time.monotonic()
                if sleep_for > 0:
                    time.sleep(sleep_for)
                next_tick += step_sec
                samples += 1

                now_mono = time.monotonic()
                ts_iso = datetime.now(UTC).isoformat(timespec="seconds")
                mem = read_system_memory()
                pdh_snap = pdh.sample()
                pressure_bd = scorer.score(
                    avail_mb=mem.avail_mb,
                    commit_ratio=mem.commit_ratio,
                    pages_input_sec=pdh_snap.pages_input_sec,
                    pagefile_pct=pdh_snap.pagefile_pct,
                    pages_output_sec=pdh_snap.pages_output_sec,
                )
                frame = tracker.sample(now_mono=now_mono)
                live_tabs = bridge.get_tabs() if bridge is not None else None
                events = engine.step(
                    pressure_score=pressure_bd.ewma_score,
                    frame=frame,
                    ledger=ledger,
                    commit_pct=mem.commit_pct,
                    tabs=live_tabs,
                    browser_bridge=bridge,
                    enable_browser_discard=enable_browser_discard,
                )

                for ev in events:
                    actions_logged += 1
                    record = {"ts": ts_iso, **ev.to_dict()}
                    log_handle.write(json.dumps(record) + "\n")
                if bridge is not None:
                    for outcome in bridge.pop_discard_results():
                        actions_logged += 1
                        log_handle.write(
                            json.dumps({"ts": ts_iso, "action": "browser_discard_ack", **outcome})
                            + "\n"
                        )
                if events:
                    log_handle.flush()

                rss_mb = round(proc.memory_info().rss / (1024.0 * 1024.0), 2)
                cpu_pct = round(proc.cpu_percent(interval=None) / logical_cpus, 3)
                rss_samples.append(rss_mb)
                cpu_samples.append(cpu_pct)

                if on_tick is not None:
                    on_tick(
                        RunTickSummary(
                            step=samples,
                            timestamp_iso=ts_iso,
                            pressure=pressure_bd,
                            level=engine.level.name,
                            avail_mb=mem.avail_mb,
                            commit_pct=mem.commit_pct,
                            pages_input_sec=round(pdh_snap.pages_input_sec, 2),
                            pagefile_pct=round(pdh_snap.pagefile_pct, 2),
                            pdh_available=pdh_snap.available,
                            active_throttled_pids=len(ledger.active_pids),
                            self_rss_mb=rss_mb,
                            self_cpu_pct=cpu_pct,
                            events=events,
                        )
                    )
        except KeyboardInterrupt:
            pass
        finally:
            restored = ledger.restore_all()
            restored_count = len(restored)
            if restored:
                ts_iso = datetime.now(UTC).isoformat(timespec="seconds")
                for res in restored:
                    actions_logged += 1
                    log_handle.write(
                        json.dumps(
                            {
                                "ts": ts_iso,
                                "level": engine.level.name,
                                "pressure_score": 0.0,
                                "action": res.action,
                                "pid": res.pid,
                                "name": res.name,
                                "detail": res.detail,
                                "reason": "shutdown_restore_all",
                                "dry_run": res.dry_run,
                                "ok": res.ok,
                                "error": res.error,
                            }
                        )
                        + "\n"
                    )
                log_handle.flush()
            if bridge is not None:
                bridge.stop()

    return ManagerRunSummary(
        dry_run=dry_run,
        samples=samples,
        log_path=log_path,
        actions_logged=actions_logged,
        restored_on_exit=restored_count,
        rss_mb_max=max(rss_samples) if rss_samples else 0.0,
        cpu_pct_mean=round(sum(cpu_samples) / len(cpu_samples), 3) if cpu_samples else 0.0,
    )
