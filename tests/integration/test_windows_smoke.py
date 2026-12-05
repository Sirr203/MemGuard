"""Windows live API integration smoke tests."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from memguard.activity.tracker import ActivityTracker
from memguard.actuators.eco_qos import get_power_throttling
from memguard.actuators.ledger import ActionLedger
from memguard.actuators.memory_priority import MEMORY_PRIORITY_LOW, get_memory_priority
from memguard.monitor.memory import read_system_memory, read_top_processes
from memguard.monitor.pdh import PdhSampler
from memguard.monitor.responsiveness import ResponsivenessMonitor

pytestmark = [
    pytest.mark.windows_integration,
    pytest.mark.skipif(sys.platform != "win32", reason="Windows-only smoke test"),
]


def test_system_memory_and_top_processes_live() -> None:
    mem = read_system_memory()
    assert mem.total_usable_mb > 1024.0
    assert mem.avail_mb > 0.0
    assert mem.commit_limit_mb >= mem.total_usable_mb

    top = read_top_processes(limit=10)
    assert len(top) > 0
    assert all(
        top[i].working_set_mb >= top[i + 1].working_set_mb for i in range(len(top) - 1)
    )


def test_responsiveness_and_pdh_smoke() -> None:
    with (
        PdhSampler() as pdh,
        ResponsivenessMonitor(timer_interval_ms=100.0, stutter_threshold_ms=200.0) as resp,
    ):
        time.sleep(0.35)
        pdh_snap = pdh.sample()
        resp_snap = resp.sample()
        assert pdh_snap.pages_input_sec >= 0.0
        assert pdh_snap.pagefile_pct >= 0.0
        assert resp_snap.ui_latency_ms >= 0.0


def test_activity_tracker_and_reversible_actuators_on_child_process(tmp_path: Path) -> None:
    tracker = ActivityTracker(terminal_hosts=["powershell.exe"], io_busy_bytes_per_sec=1_000_000.0)
    frame = tracker.sample()
    assert len(frame.processes) > 0

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    try:
        orig_prio = get_memory_priority(proc.pid)
        orig_qos = get_power_throttling(proc.pid)
        assert orig_prio is not None
        assert orig_qos is not None

        ledger = ActionLedger(dry_run=False, state_file=tmp_path / "active_state.json")
        res_prio = ledger.apply_memory_priority(proc.pid, "python.exe", MEMORY_PRIORITY_LOW)
        res_qos = ledger.apply_eco_qos(proc.pid, "python.exe")
        res_trim = ledger.apply_trim_working_set(
            proc.pid, "python.exe", now_mono=10.0, cooldown_sec=60.0
        )

        assert res_prio.ok and get_memory_priority(proc.pid) == MEMORY_PRIORITY_LOW
        assert res_qos.ok and get_power_throttling(proc.pid) == (1, 1)
        assert res_trim.ok

        restored = ledger.restore_all()
        assert len(restored) == 2
        assert all(r.ok for r in restored)
        assert get_memory_priority(proc.pid) == orig_prio
        assert get_power_throttling(proc.pid) == orig_qos
    finally:
        proc.terminate()
        proc.wait(timeout=5)
