"""System user idle time detection via Win32 GetLastInputInfo."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


_APIS: tuple[ctypes.WinDLL, ctypes.WinDLL] | None = None


def _get_apis() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    global _APIS
    if _APIS is not None:
        return _APIS
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32.GetTickCount.argtypes = []
    kernel32.GetTickCount.restype = wintypes.DWORD
    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LastInputInfo)]
    user32.GetLastInputInfo.restype = wintypes.BOOL
    _APIS = (kernel32, user32)
    return _APIS


def get_user_idle_seconds() -> float:
    """Return seconds elapsed since the last keyboard or mouse input event."""
    if sys.platform != "win32":
        return 0.0
    kernel32, user32 = _get_apis()
    info = _LastInputInfo(cbSize=ctypes.sizeof(_LastInputInfo), dwTime=0)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    # Both GetTickCount and dwTime are 32-bit unsigned millisecond counters.
    elapsed_ms = (int(kernel32.GetTickCount()) - int(info.dwTime)) & 0xFFFFFFFF
    return round(elapsed_ms / 1000.0, 2)
