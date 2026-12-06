"""Hysteresis state machine and rule-based escalation ladder."""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol

from memguard.activity.tracker import ActivityFrame, ProcessActivity
from memguard.actuators.base import ActionResult
from memguard.actuators.ledger import ActionLedger
from memguard.browser_bridge.protocol import TabInfo
from memguard.config.schema import MemGuardConfig
from memguard.policy.safety import evaluate_safety
from memguard.policy.tabs import select_discard_candidates


class BrowserBridgeProtocol(Protocol):
    """Minimal bridge interface needed by RulePolicyEngine for Step 4."""

    def request_discard(
        self, client_id: str, tab_ids: list[int], *, min_idle_ms: int
    ) -> str | None: ...


class PressureLevel(IntEnum):
    """Discrete policy escalation tiers ordered by severity."""

    NORMAL = 0
    ELEVATED = 1
    HIGH = 2
    CRITICAL = 3


@dataclass(frozen=True, slots=True)
class PolicyEvent:
    """Structured audit record emitted whenever policy changes or acts on a PID."""

    timestamp_mono: float
    level: str
    pressure_score: float
    action: str
    pid: int
    name: str
    detail: str
    reason: str
    dry_run: bool
    ok: bool
    working_set_mb: float
    idle_seconds: float
    error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "timestamp_mono": round(self.timestamp_mono, 3),
            "level": self.level,
            "pressure_score": self.pressure_score,
            "action": self.action,
            "pid": self.pid,
            "name": self.name,
            "detail": self.detail,
            "reason": self.reason,
            "dry_run": self.dry_run,
            "ok": self.ok,
            "working_set_mb": self.working_set_mb,
            "idle_seconds": self.idle_seconds,
            "error": self.error,
        }


class HysteresisStateMachine:
    """Anti-flapping level tracker with separate enter/exit thresholds and dwell timers."""

    def __init__(self, config: MemGuardConfig) -> None:
        self._cfg = config.policy
        self._level = PressureLevel.NORMAL
        self._pending_target: PressureLevel | None = None
        self._pending_since: float | None = None

    @property
    def level(self) -> PressureLevel:
        return self._level

    def update(self, score: float, now_mono: float) -> PressureLevel:
        """Advance state machine given latest EWMA pressure score and monotonic timestamp."""
        desired = self._compute_desired_level(score)
        if desired == self._level:
            self._pending_target = None
            self._pending_since = None
            return self._level

        dwell = (
            self._cfg.enter_dwell_sec
            if desired > self._level
            else self._cfg.exit_dwell_sec
        )
        if self._pending_target != desired:
            self._pending_target = desired
            self._pending_since = now_mono

        assert self._pending_since is not None
        if (now_mono - self._pending_since) >= dwell:
            self._level = desired
            self._pending_target = None
            self._pending_since = None
        return self._level

    def _compute_desired_level(self, score: float) -> PressureLevel:
        c = self._cfg
        # Check upward transitions first
        if score >= c.critical_enter and self._level < PressureLevel.CRITICAL:
            return PressureLevel.CRITICAL
        if score >= c.high_enter and self._level < PressureLevel.HIGH:
            return PressureLevel.HIGH
        if score >= c.elevated_enter and self._level < PressureLevel.ELEVATED:
            return PressureLevel.ELEVATED

        # Check downward transitions using lower exit bounds
        if self._level == PressureLevel.CRITICAL and score < c.critical_exit:
            if score < c.elevated_exit:
                return PressureLevel.NORMAL
            if score < c.high_exit:
                return PressureLevel.ELEVATED
            return PressureLevel.HIGH

        if self._level == PressureLevel.HIGH and score < c.high_exit:
            if score < c.elevated_exit:
                return PressureLevel.NORMAL
            return PressureLevel.ELEVATED

        if self._level == PressureLevel.ELEVATED and score < c.elevated_exit:
            return PressureLevel.NORMAL

        return self._level


class RulePolicyEngine:
    """Evaluates memory pressure + process activity and issues reversible actuator commands."""

    def __init__(self, config: MemGuardConfig, *, self_pid: int) -> None:
        self._config = config
        self._self_pid = self_pid
        self._state_machine = HysteresisStateMachine(config)
        self._last_discard_mono: float = -1e9

    @property
    def level(self) -> PressureLevel:
        return self._state_machine.level

    def step(
        self,
        *,
        pressure_score: float,
        frame: ActivityFrame,
        ledger: ActionLedger,
        commit_pct: float = 0.0,
        tabs: list[TabInfo] | None = None,
        browser_bridge: BrowserBridgeProtocol | None = None,
        now_epoch_ms: float | None = None,
        enable_browser_discard: bool = True,
    ) -> list[PolicyEvent]:
        """Run one policy evaluation tick and return emitted events."""
        prev_level = self._state_machine.level
        level = self._state_machine.update(pressure_score, frame.timestamp_mono)
        events: list[PolicyEvent] = []

        if level != prev_level:
            events.append(
                PolicyEvent(
                    timestamp_mono=frame.timestamp_mono,
                    level=level.name,
                    pressure_score=pressure_score,
                    action="level_change",
                    pid=0,
                    name="system",
                    detail=f"{prev_level.name}->{level.name}",
                    reason="hysteresis_transition",
                    dry_run=ledger.dry_run,
                    ok=True,
                    working_set_mb=0.0,
                    idle_seconds=frame.user_idle_sec,
                )
            )

        proc_by_pid = {p.pid: p for p in frame.processes}
        verdicts = {
            p.pid: evaluate_safety(
                p,
                self_pid=self._self_pid,
                safety_cfg=self._config.safety,
                activity_cfg=self._config.activity,
            )
            for p in frame.processes
        }

        # 1. Restore path: undo throttling for processes that exited, became active,
        # or when system pressure drops back to NORMAL.
        for pid in list(ledger.active_pids):
            proc = proc_by_pid.get(pid)
            if proc is None:
                ledger.restore_pid(pid)
                continue
            verdict = verdicts[pid]
            if level == PressureLevel.NORMAL:
                for res in ledger.restore_pid(pid):
                    events.append(
                        self._event_from_result(
                            res,
                            level,
                            pressure_score,
                            frame.timestamp_mono,
                            proc,
                            "pressure_normal",
                        )
                    )
            elif not verdict.eligible:
                for res in ledger.restore_pid(pid):
                    events.append(
                        self._event_from_result(
                            res,
                            level,
                            pressure_score,
                            frame.timestamp_mono,
                            proc,
                            f"restored:{verdict.reason}",
                        )
                    )

        if level == PressureLevel.NORMAL:
            events.extend(
                self._maybe_discard_tabs(
                    level=level,
                    pressure_score=pressure_score,
                    frame=frame,
                    ledger=ledger,
                    commit_pct=commit_pct,
                    tabs=tabs,
                    browser_bridge=browser_bridge,
                    now_epoch_ms=now_epoch_ms,
                    enable_browser_discard=enable_browser_discard,
                )
            )
            return events

        # 2. Escalation path: sort eligible background processes by Working Set descending.
        act_cfg = self._config.activity
        pol_cfg = self._config.policy
        exp_cfg = self._config.experimental
        blacklist_lower = {n.lower() for n in self._config.safety.blacklist}
        mem_prio_only_lower = {n.lower() for n in self._config.safety.memory_priority_only}
        per_app_idle_lower = {
            k.lower(): float(v) for k, v in act_cfg.per_app_idle_grace_sec.items()
        }
        suspend_wl = {n.lower() for n in exp_cfg.suspend_whitelist}

        candidates: list[ProcessActivity] = []
        for proc in frame.processes:
            if not verdicts[proc.pid].eligible:
                continue
            name_lower = proc.name.lower()
            is_blacklisted = name_lower in blacklist_lower
            if not is_blacklisted and proc.working_set_mb < act_cfg.min_throttle_working_set_mb:
                continue
            idle_req = (
                0.0
                if is_blacklisted
                else per_app_idle_lower.get(name_lower, act_cfg.process_idle_grace_sec)
            )
            if proc.idle_seconds >= idle_req:
                candidates.append(proc)

        candidates.sort(key=lambda p: p.working_set_mb, reverse=True)

        trims_this_tick = 0
        for proc in candidates:
            state = ledger.get_state(proc.pid)
            name_lower = proc.name.lower()
            prio_only = name_lower in mem_prio_only_lower

            # Step 1: Lower memory priority (ELEVATED+)
            if level >= PressureLevel.ELEVATED and (
                state is None
                or (not state.memory_priority_applied and not state.skip_memory_priority)
            ):
                res = ledger.apply_memory_priority(
                    proc.pid, proc.name, pol_cfg.target_memory_priority
                )
                if not res.detail.startswith("already_"):
                    reason_tag = "mem_prio_only " if prio_only else ""
                    reason_str = (
                        f"{reason_tag}idle={proc.idle_seconds:.0f}s "
                        f"ws={proc.working_set_mb:.0f}MB"
                    )
                    events.append(
                        self._event_from_result(
                            res,
                            level,
                            pressure_score,
                            frame.timestamp_mono,
                            proc,
                            reason_str,
                        )
                    )

            if prio_only:
                continue

            # Step 2: Enable EcoQoS (HIGH+)
            state = ledger.get_state(proc.pid)
            if level >= PressureLevel.HIGH and (
                state is None or (not state.eco_qos_applied and not state.skip_eco_qos)
            ):
                res = ledger.apply_eco_qos(proc.pid, proc.name)
                if not res.detail.startswith("already_"):
                    events.append(
                        self._event_from_result(
                            res,
                            level,
                            pressure_score,
                            frame.timestamp_mono,
                            proc,
                            f"idle={proc.idle_seconds:.0f}s ws={proc.working_set_mb:.0f}MB",
                        )
                    )

            # Step 3: Working set trim for long-idle high-memory background processes (CRITICAL)
            if (
                level >= PressureLevel.CRITICAL
                and trims_this_tick < act_cfg.max_trims_per_tick
                and proc.idle_seconds >= act_cfg.trim_idle_sec
                and proc.working_set_mb >= act_cfg.trim_min_working_set_mb
            ):
                res = ledger.apply_trim_working_set(
                    proc.pid,
                    proc.name,
                    now_mono=frame.timestamp_mono,
                    cooldown_sec=act_cfg.trim_cooldown_sec,
                )
                if res.detail != "cooldown":
                    trims_this_tick += 1
                    events.append(
                        self._event_from_result(
                            res,
                            level,
                            pressure_score,
                            frame.timestamp_mono,
                            proc,
                            f"long_idle={proc.idle_seconds:.0f}s ws={proc.working_set_mb:.0f}MB",
                        )
                    )

            # Step 5 (Optional experimental opt-in): Suspend whitelisted long-idle processes
            state = ledger.get_state(proc.pid)
            if (
                exp_cfg.enable_process_suspend
                and level >= PressureLevel.CRITICAL
                and proc.name.lower() in suspend_wl
                and proc.idle_seconds >= act_cfg.suspend_idle_sec
                and (state is None or not state.suspended)
            ):
                res = ledger.apply_suspend(proc.pid, proc.name)
                events.append(
                    self._event_from_result(
                        res,
                        level,
                        pressure_score,
                        frame.timestamp_mono,
                        proc,
                        f"experimental_suspend idle={proc.idle_seconds:.0f}s",
                    )
                )

        events.extend(
            self._maybe_discard_tabs(
                level=level,
                pressure_score=pressure_score,
                frame=frame,
                ledger=ledger,
                commit_pct=commit_pct,
                tabs=tabs,
                browser_bridge=browser_bridge,
                now_epoch_ms=now_epoch_ms,
                enable_browser_discard=enable_browser_discard,
            )
        )
        return events

    def _maybe_discard_tabs(
        self,
        *,
        level: PressureLevel,
        pressure_score: float,
        frame: ActivityFrame,
        ledger: ActionLedger,
        commit_pct: float,
        tabs: list[TabInfo] | None,
        browser_bridge: BrowserBridgeProtocol | None,
        now_epoch_ms: float | None,
        enable_browser_discard: bool,
    ) -> list[PolicyEvent]:
        """Step 4: Request browser tab discard on HIGH+ pressure or sustained high commit."""
        browser_cfg = self._config.browser
        # Tab discarding directly relieves commit exhaustion, so allow it even at NORMAL
        # paging pressure whenever commit stays above discard_min_commit_pct.
        discard_pressure_met = (
            level >= PressureLevel.HIGH or commit_pct >= browser_cfg.discard_min_commit_pct
        )
        if not (
            enable_browser_discard
            and browser_cfg.enable_tab_discard
            and discard_pressure_met
            and tabs
            and (frame.timestamp_mono - self._last_discard_mono) >= browser_cfg.discard_cooldown_sec
        ):
            return []

        epoch_ms = (time.time() * 1000.0) if now_epoch_ms is None else now_epoch_ms
        selected = select_discard_candidates(tabs, browser_cfg, now_ms=epoch_ms)
        if not selected:
            return []

        self._last_discard_mono = frame.timestamp_mono
        by_client: dict[str, list[TabInfo]] = {}
        for tab in selected:
            by_client.setdefault(tab.client_id, []).append(tab)

        events: list[PolicyEvent] = []
        min_idle_ms = int(browser_cfg.tab_idle_sec * 1000)
        for client_id, client_tabs in by_client.items():
            tab_ids = [t.tab_id for t in client_tabs]
            req_id: str | None = None
            if not ledger.dry_run and browser_bridge is not None:
                req_id = browser_bridge.request_discard(
                    client_id, tab_ids, min_idle_ms=min_idle_ms
                )
            for tab in client_tabs:
                idle_s = tab.idle_seconds(epoch_ms)
                detail = (
                    f"would_discard tab={tab.tab_id} host={tab.host or tab.scheme}"
                    if ledger.dry_run
                    else f"discard_requested tab={tab.tab_id} req={req_id}"
                )
                events.append(
                    PolicyEvent(
                        timestamp_mono=frame.timestamp_mono,
                        level=level.name,
                        pressure_score=pressure_score,
                        action="browser_discard_tab",
                        pid=tab.tab_id,
                        name=tab.browser,
                        detail=detail,
                        reason=f"idle={idle_s:.0f}s host={tab.host or tab.scheme}",
                        dry_run=ledger.dry_run,
                        ok=ledger.dry_run or (req_id is not None),
                        working_set_mb=0.0,
                        idle_seconds=round(idle_s, 1),
                    )
                )
        return events

    @staticmethod
    def _event_from_result(
        res: ActionResult,
        level: PressureLevel,
        pressure_score: float,
        now_mono: float,
        proc: ProcessActivity,
        reason: str,
    ) -> PolicyEvent:
        return PolicyEvent(
            timestamp_mono=now_mono,
            level=level.name,
            pressure_score=pressure_score,
            action=res.action,
            pid=res.pid,
            name=res.name,
            detail=res.detail,
            reason=reason,
            dry_run=res.dry_run,
            ok=res.ok,
            working_set_mb=proc.working_set_mb,
            idle_seconds=proc.idle_seconds,
            error=res.error,
        )
