"""Unit tests for policy hysteresis, escalation ladder, restore path, and mock ledger."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from memguard.activity.tracker import ActivityFrame, ProcessActivity
from memguard.actuators.ledger import ActionLedger
from memguard.config.schema import ActivityConfig, ExperimentalConfig, MemGuardConfig, PolicyConfig
from memguard.policy.engine import HysteresisStateMachine, PressureLevel, RulePolicyEngine


class FakeActuatorBackend:
    """In-memory actuator backend with call log for pure-logic policy tests."""

    def __init__(self) -> None:
        self.priorities: dict[int, int] = {}
        self.power_masks: dict[int, tuple[int, int]] = {}
        self.calls: list[tuple[str, int, tuple[object, ...]]] = []

    def get_memory_priority(self, pid: int) -> int | None:
        return self.priorities.get(pid, 5)

    def set_memory_priority(self, pid: int, priority: int) -> tuple[bool, str | None]:
        self.priorities[pid] = priority
        self.calls.append(("set_memory_priority", pid, (priority,)))
        return True, None

    def get_power_throttling(self, pid: int) -> tuple[int, int] | None:
        return self.power_masks.get(pid, (0, 0))

    def set_power_throttling(
        self, pid: int, control_mask: int, state_mask: int
    ) -> tuple[bool, str | None]:
        self.power_masks[pid] = (control_mask, state_mask)
        self.calls.append(("set_power_throttling", pid, (control_mask, state_mask)))
        return True, None

    def trim_working_set(self, pid: int) -> tuple[bool, str | None]:
        self.calls.append(("trim_working_set", pid, ()))
        return True, None

    def suspend_process(self, pid: int) -> tuple[bool, str | None]:
        self.calls.append(("suspend_process", pid, ()))
        return True, None

    def resume_process(self, pid: int) -> tuple[bool, str | None]:
        self.calls.append(("resume_process", pid, ()))
        return True, None


def _frame(
    now_mono: float,
    procs: list[ProcessActivity],
    fg_pid: int | None = 100,
) -> ActivityFrame:
    return ActivityFrame(
        timestamp_mono=now_mono,
        foreground_pid=fg_pid,
        user_idle_sec=0.0,
        audio_pids=frozenset(),
        processes=procs,
    )


def _bg_proc(pid: int = 200, name: str = "chrome.exe", ws: float = 250.0, idle: float = 200.0):
    return ProcessActivity(
        pid=pid,
        ppid=100,
        name=name,
        exe_path=rf"C:\Apps\{name}",
        working_set_mb=ws,
        private_mb=ws,
        io_bytes_per_sec=0.0,
        idle_seconds=idle,
        is_foreground_tree=False,
        is_audio_active=False,
        is_terminal_active=False,
        accessible=True,
    )


def test_hysteresis_prevents_flapping_across_boundaries() -> None:
    cfg = MemGuardConfig(
        policy=PolicyConfig(
            elevated_enter=55.0,
            elevated_exit=45.0,
            high_enter=70.0,
            high_exit=60.0,
            critical_enter=85.0,
            critical_exit=75.0,
            enter_dwell_sec=3.0,
            exit_dwell_sec=5.0,
        )
    )
    sm = HysteresisStateMachine(cfg)

    # Brief 1s spike above 55 must not transition immediately
    assert sm.update(60.0, 0.0) == PressureLevel.NORMAL
    assert sm.update(60.0, 2.0) == PressureLevel.NORMAL
    assert sm.update(60.0, 3.0) == PressureLevel.ELEVATED

    # Oscillation inside hysteresis band [45, 55) stays ELEVATED without flapping
    for t, score in [(4.0, 48.0), (10.0, 52.0), (15.0, 46.0)]:
        assert sm.update(score, t) == PressureLevel.ELEVATED

    # Drops below exit=45 -> needs full exit_dwell_sec=5s
    assert sm.update(40.0, 20.0) == PressureLevel.ELEVATED
    assert sm.update(40.0, 24.0) == PressureLevel.ELEVATED
    assert sm.update(40.0, 25.0) == PressureLevel.NORMAL


def test_escalation_ladder_and_immediate_restore_on_foreground_return(tmp_path: Path) -> None:
    cfg = MemGuardConfig(
        policy=PolicyConfig(enter_dwell_sec=0.0, exit_dwell_sec=0.0, target_memory_priority=2),
        activity=ActivityConfig(
            process_idle_grace_sec=30.0,
            trim_idle_sec=120.0,
            trim_min_working_set_mb=80.0,
            trim_cooldown_sec=180.0,
        ),
    )
    backend = FakeActuatorBackend()
    state_file = tmp_path / "active_state.json"
    ledger = ActionLedger(dry_run=False, backend=backend, state_file=state_file)
    engine = RulePolicyEngine(cfg, self_pid=9999)

    proc = _bg_proc(pid=500, name="Code.exe", ws=300.0, idle=200.0)

    # Step 1: ELEVATED -> MemoryPriority only
    ev1 = engine.step(pressure_score=60.0, frame=_frame(1.0, [proc]), ledger=ledger)
    assert any(e.action == "memory_priority" for e in ev1)
    assert not any(e.action == "eco_qos" for e in ev1)
    assert backend.priorities[500] == 2

    # Step 2: HIGH -> EcoQoS added
    ev2 = engine.step(pressure_score=75.0, frame=_frame(2.0, [proc]), ledger=ledger)
    assert any(e.action == "eco_qos" for e in ev2)
    assert backend.power_masks[500] == (1, 1)

    # Step 3: CRITICAL -> Trim working set once, then respects cooldown
    ev3 = engine.step(pressure_score=90.0, frame=_frame(3.0, [proc]), ledger=ledger)
    assert any(e.action == "trim_working_set" for e in ev3)
    ev3_repeat = engine.step(pressure_score=90.0, frame=_frame(10.0, [proc]), ledger=ledger)
    assert not any(e.action == "trim_working_set" for e in ev3_repeat)

    # State file exists while throttled and supports crash-recovery restore
    assert state_file.exists()

    # User returns to Code.exe (foreground=True) -> immediate quiet restore
    fg_proc = replace(
        _bg_proc(pid=500, name="Code.exe", ws=300.0, idle=0.0), is_foreground_tree=True
    )
    ev4 = engine.step(pressure_score=90.0, frame=_frame(11.0, [fg_proc], fg_pid=500), ledger=ledger)
    actions = {e.action for e in ev4}
    assert {"restore_eco_qos", "restore_memory_priority"} <= actions
    assert backend.priorities[500] == 5
    assert backend.power_masks[500] == (0, 0)
    assert not state_file.exists()


def test_experimental_suspend_requires_opt_in_and_whitelist() -> None:
    backend = FakeActuatorBackend()
    ledger = ActionLedger(dry_run=True, backend=backend)
    cfg = MemGuardConfig(
        policy=PolicyConfig(enter_dwell_sec=0.0, exit_dwell_sec=0.0),
        activity=ActivityConfig(suspend_idle_sec=300.0),
        experimental=ExperimentalConfig(
            enable_process_suspend=False, suspend_whitelist=["foo.exe"]
        ),
    )
    engine = RulePolicyEngine(cfg, self_pid=9999)
    proc = _bg_proc(pid=700, name="foo.exe", ws=200.0, idle=500.0)
    events = engine.step(pressure_score=95.0, frame=_frame(1.0, [proc]), ledger=ledger)
    assert not any(e.action == "suspend" for e in events)

    cfg_optin = MemGuardConfig(
        policy=PolicyConfig(enter_dwell_sec=0.0, exit_dwell_sec=0.0),
        activity=ActivityConfig(suspend_idle_sec=300.0),
        experimental=ExperimentalConfig(enable_process_suspend=True, suspend_whitelist=["foo.exe"]),
    )
    engine2 = RulePolicyEngine(cfg_optin, self_pid=9999)
    ledger2 = ActionLedger(dry_run=True, backend=backend)
    events2 = engine2.step(pressure_score=95.0, frame=_frame(1.0, [proc]), ledger=ledger2)
    assert any(e.action == "suspend" and e.dry_run is True for e in events2)


def test_restore_from_state_file_recovers_after_crash(tmp_path: Path) -> None:
    backend = FakeActuatorBackend()
    state_file = tmp_path / "active_state.json"
    ledger = ActionLedger(dry_run=False, backend=backend, state_file=state_file)
    ledger.apply_memory_priority(800, "test.exe", 2)
    ledger.apply_eco_qos(800, "test.exe")
    assert state_file.exists()

    # Simulate fresh process restoring from persisted state
    backend2 = FakeActuatorBackend()
    backend2.priorities[800] = 2
    backend2.power_masks[800] = (1, 1)
    restored = ActionLedger.restore_from_state_file(state_file, backend=backend2)
    assert len(restored) == 2
    assert backend2.priorities[800] == 5
    assert backend2.power_masks[800] == (0, 0)
    assert not state_file.exists()


def test_min_ws_zalo_mem_prio_only_and_code_idle_150s() -> None:
    cfg = MemGuardConfig(
        policy=PolicyConfig(enter_dwell_sec=0.0, exit_dwell_sec=0.0),
        activity=ActivityConfig(
            min_throttle_working_set_mb=40.0,
            process_idle_grace_sec=30.0,
            per_app_idle_grace_sec={"Code.exe": 150.0},
            trim_idle_sec=180.0,
        ),
    )
    backend = FakeActuatorBackend()
    ledger = ActionLedger(dry_run=False, backend=backend)
    engine = RulePolicyEngine(cfg, self_pid=9999)

    tiny = _bg_proc(pid=101, name="WidgetService.exe", ws=22.0, idle=500.0)
    zalo = _bg_proc(pid=102, name="Zalo.exe", ws=180.0, idle=300.0)
    code_early = _bg_proc(pid=103, name="Code.exe", ws=260.0, idle=100.0)
    browser = _bg_proc(pid=104, name="browser.exe", ws=300.0, idle=45.0)

    ev1 = engine.step(
        pressure_score=90.0,
        frame=_frame(1.0, [tiny, zalo, code_early, browser]),
        ledger=ledger,
    )
    acted_by_pid: dict[int, set[str]] = {}
    for ev in ev1:
        acted_by_pid.setdefault(ev.pid, set()).add(ev.action)

    # Tiny <40MB skipped; Code.exe <150s skipped; Zalo gets memory_priority ONLY; browser gets both
    assert 101 not in acted_by_pid
    assert 103 not in acted_by_pid
    assert acted_by_pid[102] == {"memory_priority"}
    assert acted_by_pid[104] == {"memory_priority", "eco_qos"}

    # Once Code.exe reaches 150s idle, it becomes eligible
    code_late = _bg_proc(pid=103, name="Code.exe", ws=260.0, idle=150.0)
    ev2 = engine.step(
        pressure_score=90.0,
        frame=_frame(2.0, [tiny, zalo, code_late, browser]),
        ledger=ledger,
    )
    code_actions = {e.action for e in ev2 if e.pid == 103}
    assert code_actions == {"memory_priority", "eco_qos"}
