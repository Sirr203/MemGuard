"""Win32 SetProcessInformation(ProcessMemoryPriority) actuator."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys

from memguard.actuators.base import (
    PROCESS_QUERY_LIMITED_INFORMATION,
    PROCESS_SET_INFORMATION,
    get_actuator_dlls,
)

_PROCESS_MEMORY_PRIORITY = 0
MEMORY_PRIORITY_VERY_LOW = 1
MEMORY_PRIORITY_LOW = 2
MEMORY_PRIORITY_MEDIUM = 3
MEMORY_PRIORITY_BELOW_NORMAL = 4
MEMORY_PRIORITY_NORMAL = 5


class _MemoryPriorityInfo(ctypes.Structure):
    _fields_ = [("MemoryPriority", wintypes.ULONG)]


def get_memory_priority(pid: int) -> int | None:
    """Read current Win32 page memory priority for ``pid``."""
    if sys.platform != "win32":
        return None
    kernel32, _, _ = get_actuator_dlls()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        info = _MemoryPriorityInfo()
        ok = kernel32.GetProcessInformation(
            handle, _PROCESS_MEMORY_PRIORITY, ctypes.byref(info), ctypes.sizeof(info)
        )
        return int(info.MemoryPriority) if ok else None
    finally:
        kernel32.CloseHandle(handle)


def set_memory_priority(pid: int, priority: int) -> tuple[bool, str | None]:
    """Set Win32 memory priority (1=very low .. 5=normal) for ``pid``."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    kernel32, _, _ = get_actuator_dlls()
    handle = kernel32.OpenProcess(PROCESS_SET_INFORMATION, False, pid)
    if not handle:
        return False, f"OpenProcess failed (winerr={ctypes.get_last_error()})"
    try:
        info = _MemoryPriorityInfo(MemoryPriority=priority)
        ok = kernel32.SetProcessInformation(
            handle, _PROCESS_MEMORY_PRIORITY, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            return False, f"SetProcessInformation failed (winerr={ctypes.get_last_error()})"
        return True, None
    finally:
        kernel32.CloseHandle(handle)
