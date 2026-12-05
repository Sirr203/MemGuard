"""Foreground window PID detection via Win32 User32."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys

_USER32: ctypes.WinDLL | None = None


def _get_user32() -> ctypes.WinDLL:
    global _USER32
    if _USER32 is not None:
        return _USER32
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _USER32 = user32
    return _USER32


def get_foreground_pid() -> int | None:
    """Return the PID owning the current foreground window, or None if unavailable."""
    if sys.platform != "win32":
        return None
    user32 = _get_user32()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value) if pid.value > 0 else None
