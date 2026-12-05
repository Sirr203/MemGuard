"""Shared actuator interfaces, result types, and Win32 handle helpers."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from dataclasses import dataclass, field
from typing import Protocol

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_INFORMATION = 0x0200
PROCESS_SET_QUOTA = 0x0100
PROCESS_SUSPEND_RESUME = 0x0800

_WIN32_ACTUATOR_DLLS: tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL] | None = None


def get_actuator_dlls() -> tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL]:
    """Return configured kernel32, psapi, and ntdll handles for Win64 safety."""
    global _WIN32_ACTUATOR_DLLS
    if _WIN32_ACTUATOR_DLLS is not None:
        return _WIN32_ACTUATOR_DLLS

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll", use_last_error=False)

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetProcessInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.GetProcessInformation.restype = wintypes.BOOL
    kernel32.SetProcessInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.SetProcessInformation.restype = wintypes.BOOL

    psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
    psapi.EmptyWorkingSet.restype = wintypes.BOOL

    ntdll.NtSuspendProcess.argtypes = [wintypes.HANDLE]
    ntdll.NtSuspendProcess.restype = ctypes.c_long
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    ntdll.NtResumeProcess.restype = ctypes.c_long

    _WIN32_ACTUATOR_DLLS = (kernel32, psapi, ntdll)
    return _WIN32_ACTUATOR_DLLS


@dataclass(frozen=True, slots=True)
class ActionResult:
    """Outcome of a single actuator apply or restore operation."""

    ok: bool
    dry_run: bool
    pid: int
    name: str
    action: str
    detail: str
    error: str | None = None


@dataclass(slots=True)
class AppliedProcessState:
    """Reversible per-PID state snapshot stored while a process is throttled."""

    pid: int
    name: str
    original_memory_priority: int | None = None
    original_power_control_mask: int | None = None
    original_power_state_mask: int | None = None
    memory_priority_applied: bool = False
    eco_qos_applied: bool = False
    skip_memory_priority: bool = False
    skip_eco_qos: bool = False
    suspended: bool = False
    last_trim_mono: float | None = None
    actions_taken: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, object]:
        return {
            "pid": self.pid,
            "name": self.name,
            "original_memory_priority": self.original_memory_priority,
            "original_power_control_mask": self.original_power_control_mask,
            "original_power_state_mask": self.original_power_state_mask,
            "memory_priority_applied": self.memory_priority_applied,
            "eco_qos_applied": self.eco_qos_applied,
            "suspended": self.suspended,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> AppliedProcessState:
        return cls(
            pid=int(data["pid"]),  # type: ignore[arg-type]
            name=str(data.get("name", "")),
            original_memory_priority=(
                int(data["original_memory_priority"])  # type: ignore[arg-type]
                if data.get("original_memory_priority") is not None
                else None
            ),
            original_power_control_mask=(
                int(data["original_power_control_mask"])  # type: ignore[arg-type]
                if data.get("original_power_control_mask") is not None
                else None
            ),
            original_power_state_mask=(
                int(data["original_power_state_mask"])  # type: ignore[arg-type]
                if data.get("original_power_state_mask") is not None
                else None
            ),
            memory_priority_applied=bool(data.get("memory_priority_applied", False)),
            eco_qos_applied=bool(data.get("eco_qos_applied", False)),
            suspended=bool(data.get("suspended", False)),
        )


class ActuatorBackend(Protocol):
    """Protocol abstracting Win32 actuator calls so policy/ledger are fully unit-testable."""

    def get_memory_priority(self, pid: int) -> int | None: ...

    def set_memory_priority(self, pid: int, priority: int) -> tuple[bool, str | None]: ...

    def get_power_throttling(self, pid: int) -> tuple[int, int] | None: ...

    def set_power_throttling(
        self, pid: int, control_mask: int, state_mask: int
    ) -> tuple[bool, str | None]: ...

    def trim_working_set(self, pid: int) -> tuple[bool, str | None]: ...

    def suspend_process(self, pid: int) -> tuple[bool, str | None]: ...

    def resume_process(self, pid: int) -> tuple[bool, str | None]: ...
