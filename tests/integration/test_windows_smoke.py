"""Windows live API integration smoke tests."""

from __future__ import annotations

import sys
import time

import pytest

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
