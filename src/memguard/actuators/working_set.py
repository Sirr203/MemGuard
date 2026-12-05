"""Win32 EmptyWorkingSet wrapper."""

from __future__ import annotations

import ctypes
import sys

from memguard.actuators.base import (
    PROCESS_QUERY_LIMITED_INFORMATION,
    PROCESS_SET_QUOTA,
    get_actuator_dlls,
)


def trim_working_set(pid: int) -> tuple[bool, str | None]:
    """Call psapi.EmptyWorkingSet on ``pid`` to move idle pages to standby/pagefile."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    kernel32, psapi, _ = get_actuator_dlls()
    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA, False, pid
    )
    if not handle:
        return False, f"OpenProcess failed (winerr={ctypes.get_last_error()})"
    try:
        ok = psapi.EmptyWorkingSet(handle)
        if not ok:
            return False, f"EmptyWorkingSet failed (winerr={ctypes.get_last_error()})"
        return True, None
    finally:
        kernel32.CloseHandle(handle)
