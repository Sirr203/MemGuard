"""Opt-in experimental NtSuspendProcess / NtResumeProcess wrapper."""

from __future__ import annotations

import ctypes
import sys

from memguard.actuators.base import PROCESS_SUSPEND_RESUME, get_actuator_dlls


def suspend_process(pid: int) -> tuple[bool, str | None]:
    """Suspend all threads of ``pid`` via ntdll.NtSuspendProcess (experimental)."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    kernel32, _, ntdll = get_actuator_dlls()
    handle = kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
    if not handle:
        return False, f"OpenProcess failed (winerr={ctypes.get_last_error()})"
    try:
        status = int(ntdll.NtSuspendProcess(handle))
        if status != 0:
            return False, f"NtSuspendProcess failed (ntstatus=0x{status & 0xFFFFFFFF:08X})"
        return True, None
    finally:
        kernel32.CloseHandle(handle)


def resume_process(pid: int) -> tuple[bool, str | None]:
    """Resume all threads of ``pid`` via ntdll.NtResumeProcess."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    kernel32, _, ntdll = get_actuator_dlls()
    handle = kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
    if not handle:
        return False, f"OpenProcess failed (winerr={ctypes.get_last_error()})"
    try:
        status = int(ntdll.NtResumeProcess(handle))
        if status != 0:
            return False, f"NtResumeProcess failed (ntstatus=0x{status & 0xFFFFFFFF:08X})"
        return True, None
    finally:
        kernel32.CloseHandle(handle)
