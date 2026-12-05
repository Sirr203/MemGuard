"""Reversible state ledger for MemGuard actuators and restore-all recovery."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

from memguard.actuators.base import ActionResult, ActuatorBackend, AppliedProcessState
from memguard.actuators.eco_qos import get_power_throttling, set_eco_qos, set_power_throttling
from memguard.actuators.memory_priority import (
    MEMORY_PRIORITY_NORMAL,
    get_memory_priority,
    set_memory_priority,
)
from memguard.actuators.suspend import resume_process, suspend_process
from memguard.actuators.working_set import trim_working_set


class Win32ActuatorBackend:
    """Default production backend calling official Win32 APIs."""

    def get_memory_priority(self, pid: int) -> int | None:
        return get_memory_priority(pid)

    def set_memory_priority(self, pid: int, priority: int) -> tuple[bool, str | None]:
        return set_memory_priority(pid, priority)

    def get_power_throttling(self, pid: int) -> tuple[int, int] | None:
        return get_power_throttling(pid)

    def set_power_throttling(
        self, pid: int, control_mask: int, state_mask: int
    ) -> tuple[bool, str | None]:
        return set_power_throttling(pid, control_mask, state_mask)

    def trim_working_set(self, pid: int) -> tuple[bool, str | None]:
        return trim_working_set(pid)

    def suspend_process(self, pid: int) -> tuple[bool, str | None]:
        return suspend_process(pid)

    def resume_process(self, pid: int) -> tuple[bool, str | None]:
        return resume_process(pid)


class ActionLedger:
    """Tracks all modified PIDs and guarantees reversible undo/restore-all."""

    def __init__(
        self,
        *,
        dry_run: bool = True,
        backend: ActuatorBackend | None = None,
        state_file: Path | None = None,
    ) -> None:
        self.dry_run = dry_run
        self._backend: ActuatorBackend = backend or Win32ActuatorBackend()
        self._state_file = state_file
        self._states: dict[int, AppliedProcessState] = {}

    @property
    def active_pids(self) -> set[int]:
        return set(self._states.keys())

    def get_state(self, pid: int) -> AppliedProcessState | None:
        return self._states.get(pid)

    def apply_memory_priority(self, pid: int, name: str, target_priority: int) -> ActionResult:
        state = self._states.get(pid)
        if state is not None and (state.memory_priority_applied or state.skip_memory_priority):
            return ActionResult(True, self.dry_run, pid, name, "memory_priority", "already_applied")

        if self.dry_run:
            entry = self._ensure_state(pid, name)
            entry.memory_priority_applied = True
            return ActionResult(
                True, True, pid, name, "memory_priority", f"would_set_priority={target_priority}"
            )

        orig = self._backend.get_memory_priority(pid)
        if orig is not None and orig <= target_priority:
            entry = self._ensure_state(pid, name)
            entry.skip_memory_priority = True
            return ActionResult(
                True,
                False,
                pid,
                name,
                "memory_priority",
                f"already_at_or_below({orig})",
            )
        ok, err = self._backend.set_memory_priority(pid, target_priority)
        if not ok:
            return ActionResult(False, False, pid, name, "memory_priority", "failed", error=err)

        entry = self._ensure_state(pid, name)
        if entry.original_memory_priority is None:
            entry.original_memory_priority = orig if orig is not None else MEMORY_PRIORITY_NORMAL
        entry.memory_priority_applied = True
        self._persist()
        return ActionResult(
            True,
            False,
            pid,
            name,
            "memory_priority",
            f"priority {entry.original_memory_priority}->{target_priority}",
        )

    def apply_eco_qos(self, pid: int, name: str) -> ActionResult:
        state = self._states.get(pid)
        if state is not None and (state.eco_qos_applied or state.skip_eco_qos):
            return ActionResult(True, self.dry_run, pid, name, "eco_qos", "already_applied")

        if self.dry_run:
            entry = self._ensure_state(pid, name)
            entry.eco_qos_applied = True
            return ActionResult(True, True, pid, name, "eco_qos", "would_enable_eco_qos")

        orig_masks = self._backend.get_power_throttling(pid)
        if orig_masks is not None and (orig_masks[0] & 0x1) and (orig_masks[1] & 0x1):
            entry = self._ensure_state(pid, name)
            entry.skip_eco_qos = True
            return ActionResult(
                True,
                False,
                pid,
                name,
                "eco_qos",
                "already_native_eco_qos",
            )
        ok, err = (
            set_eco_qos(pid, True)
            if isinstance(self._backend, Win32ActuatorBackend)
            else self._backend.set_power_throttling(pid, 1, 1)
        )
        if not ok:
            return ActionResult(False, False, pid, name, "eco_qos", "failed", error=err)

        entry = self._ensure_state(pid, name)
        if entry.original_power_control_mask is None:
            ctrl, st = orig_masks if orig_masks is not None else (0, 0)
            entry.original_power_control_mask = ctrl
            entry.original_power_state_mask = st
        entry.eco_qos_applied = True
        self._persist()
        return ActionResult(True, False, pid, name, "eco_qos", "enabled")

    def apply_trim_working_set(
        self, pid: int, name: str, *, now_mono: float, cooldown_sec: float
    ) -> ActionResult:
        state = self._states.get(pid)
        if (
            state is not None
            and state.last_trim_mono is not None
            and (now_mono - state.last_trim_mono) < cooldown_sec
        ):
            return ActionResult(True, self.dry_run, pid, name, "trim_working_set", "cooldown")

        if self.dry_run:
            entry = self._ensure_state(pid, name)
            entry.last_trim_mono = now_mono
            return ActionResult(
                True, True, pid, name, "trim_working_set", "would_empty_working_set"
            )

        ok, err = self._backend.trim_working_set(pid)
        if not ok:
            return ActionResult(False, False, pid, name, "trim_working_set", "failed", error=err)

        entry = self._ensure_state(pid, name)
        entry.last_trim_mono = now_mono
        self._persist()
        return ActionResult(True, False, pid, name, "trim_working_set", "trimmed")

    def apply_suspend(self, pid: int, name: str) -> ActionResult:
        state = self._states.get(pid)
        if state is not None and state.suspended:
            return ActionResult(True, self.dry_run, pid, name, "suspend", "already_suspended")

        if self.dry_run:
            entry = self._ensure_state(pid, name)
            entry.suspended = True
            return ActionResult(True, True, pid, name, "suspend", "would_suspend_process")

        ok, err = self._backend.suspend_process(pid)
        if not ok:
            return ActionResult(False, False, pid, name, "suspend", "failed", error=err)

        entry = self._ensure_state(pid, name)
        entry.suspended = True
        self._persist()
        return ActionResult(True, False, pid, name, "suspend", "suspended")

    def restore_pid(self, pid: int) -> list[ActionResult]:
        """Undo any reversible actuators applied to ``pid``."""
        entry = self._states.pop(pid, None)
        if entry is None:
            return []

        results: list[ActionResult] = []
        if self.dry_run:
            if entry.suspended:
                results.append(
                    ActionResult(True, True, pid, entry.name, "restore_resume", "would_resume")
                )
            if entry.eco_qos_applied:
                results.append(
                    ActionResult(True, True, pid, entry.name, "restore_eco_qos", "would_disable")
                )
            if entry.memory_priority_applied:
                results.append(
                    ActionResult(
                        True, True, pid, entry.name, "restore_memory_priority", "would_restore"
                    )
                )
            return results

        if entry.suspended:
            ok, err = self._backend.resume_process(pid)
            results.append(
                ActionResult(
                    ok, False, pid, entry.name, "restore_resume", "resumed" if ok else "failed", err
                )
            )

        if entry.eco_qos_applied:
            ctrl = entry.original_power_control_mask or 0
            st = entry.original_power_state_mask or 0
            ok, err = self._backend.set_power_throttling(pid, ctrl, st)
            results.append(
                ActionResult(
                    ok,
                    False,
                    pid,
                    entry.name,
                    "restore_eco_qos",
                    f"restored->({ctrl},{st})" if ok else "failed",
                    err,
                )
            )

        if entry.memory_priority_applied:
            orig_prio = entry.original_memory_priority or MEMORY_PRIORITY_NORMAL
            ok, err = self._backend.set_memory_priority(pid, orig_prio)
            results.append(
                ActionResult(
                    ok,
                    False,
                    pid,
                    entry.name,
                    "restore_memory_priority",
                    f"restored->{orig_prio}" if ok else "failed",
                    err,
                )
            )

        self._persist()
        return results

    def restore_all(self) -> list[ActionResult]:
        """Undo all currently tracked throttles/suspends across every PID."""
        results: list[ActionResult] = []
        for pid in list(self._states):
            results.extend(self.restore_pid(pid))
        if not self.dry_run and self._state_file is not None and self._state_file.exists():
            with contextlib.suppress(OSError):
                self._state_file.unlink()
        return results

    @classmethod
    def restore_from_state_file(
        cls, state_file: Path, *, backend: ActuatorBackend | None = None
    ) -> list[ActionResult]:
        """Recover and undo any throttled processes recorded by an earlier active run."""
        if not state_file.exists():
            return []
        raw = json.loads(state_file.read_text(encoding="utf-8"))
        ledger = cls(dry_run=False, backend=backend, state_file=state_file)
        for item in raw.get("processes", []):
            state = AppliedProcessState.from_dict(item)
            ledger._states[state.pid] = state
        return ledger.restore_all()

    def _ensure_state(self, pid: int, name: str) -> AppliedProcessState:
        entry = self._states.get(pid)
        if entry is None:
            entry = AppliedProcessState(pid=pid, name=name)
            self._states[pid] = entry
        return entry

    def _persist(self) -> None:
        if self.dry_run or self._state_file is None:
            return
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        serializable = [
            s.to_dict()
            for s in self._states.values()
            if s.memory_priority_applied or s.eco_qos_applied or s.suspended
        ]
        if not serializable:
            if self._state_file.exists():
                with contextlib.suppress(OSError):
                    self._state_file.unlink()
            return
        payload = {"processes": serializable}
        self._state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
