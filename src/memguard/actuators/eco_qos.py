"""Win32 SetProcessInformation(ProcessPowerThrottling / EcoQoS) actuator."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys

from memguard.actuators.base import (
    PROCESS_QUERY_LIMITED_INFORMATION,
    PROCESS_SET_INFORMATION,
    get_actuator_dlls,
)

_PROCESS_POWER_THROTTLING = 4
_POWER_THROTTLING_VERSION = 1
EXECUTION_SPEED_FLAG = 0x1


class _PowerThrottlingState(ctypes.Structure):
    _fields_ = [
        ("Version", wintypes.ULONG),
        ("ControlMask", wintypes.ULONG),
        ("StateMask", wintypes.ULONG),
    ]


def get_power_throttling(pid: int) -> tuple[int, int] | None:
    """Read ``(ControlMask, StateMask)`` for EcoQoS power throttling."""
    if sys.platform != "win32":
        return None
    kernel32, _, _ = get_actuator_dlls()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        state = _PowerThrottlingState(Version=_POWER_THROTTLING_VERSION)
        ok = kernel32.GetProcessInformation(
            handle, _PROCESS_POWER_THROTTLING, ctypes.byref(state), ctypes.sizeof(state)
        )
        if not ok:
            return None
        return int(state.ControlMask), int(state.StateMask)
    finally:
        kernel32.CloseHandle(handle)


def set_power_throttling(pid: int, control_mask: int, state_mask: int) -> tuple[bool, str | None]:
    """Apply explicit Win32 power throttling masks to ``pid``."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    kernel32, _, _ = get_actuator_dlls()
    handle = kernel32.OpenProcess(PROCESS_SET_INFORMATION, False, pid)
    if not handle:
        return False, f"OpenProcess failed (winerr={ctypes.get_last_error()})"
    try:
        state = _PowerThrottlingState(
            Version=_POWER_THROTTLING_VERSION,
            ControlMask=control_mask,
            StateMask=state_mask,
        )
        ok = kernel32.SetProcessInformation(
            handle, _PROCESS_POWER_THROTTLING, ctypes.byref(state), ctypes.sizeof(state)
        )
        if not ok:
            return False, f"SetProcessInformation failed (winerr={ctypes.get_last_error()})"
        return True, None
    finally:
        kernel32.CloseHandle(handle)


def set_eco_qos(pid: int, enabled: bool) -> tuple[bool, str | None]:
    """Enable EcoQoS efficiency mode (1, 1) or return control to OS (0, 0)."""
    if enabled:
        return set_power_throttling(pid, EXECUTION_SPEED_FLAG, EXECUTION_SPEED_FLAG)
    return set_power_throttling(pid, 0, 0)
