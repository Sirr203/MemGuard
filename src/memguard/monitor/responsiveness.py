"""UI and scheduler responsiveness probes (zero external dependencies)."""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wintypes
import sys
import threading
import time
from dataclasses import dataclass

_WM_NULL = 0x0000
_WM_CLOSE = 0x0010
_SMTO_BLOCK = 0x0001
_SMTO_ABORTIFHUNG = 0x0002
_HWND_MESSAGE = wintypes.HWND(-3)

_WIN32_APIS: tuple[ctypes.WinDLL, ctypes.WinDLL] | None = None


def _get_win32_dlls() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    """Load and prototype Win32 DLL functions safely for 64-bit Windows."""
    global _WIN32_APIS
    if _WIN32_APIS is not None:
        return _WIN32_APIS

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t

    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL

    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    _WIN32_APIS = (kernel32, user32)
    return _WIN32_APIS


@dataclass(frozen=True, slots=True)
class ResponsivenessSnapshot:
    """Latency measurement over the latest sampling window."""

    sched_delay_ms: float
    msg_roundtrip_ms: float
    ui_latency_ms: float
    stutter_event: bool
    window_probe_available: bool


class TimerJitterProbe:
    """Measure OS thread scheduling delay via a periodic high-resolution timer."""

    def __init__(self, interval_ms: float = 200.0) -> None:
        self._interval_sec = interval_ms / 1000.0
        self._expected_ms = interval_ms
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._max_delay_ms = 0.0
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="memguard-timer-probe", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            t0 = time.perf_counter_ns()
            self._stop_event.wait(self._interval_sec)
            if self._stop_event.is_set():
                break
            elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
            delay_ms = max(0.0, elapsed_ms - self._expected_ms)
            with self._lock:
                if delay_ms > self._max_delay_ms:
                    self._max_delay_ms = delay_ms

    def consume_max_delay_ms(self) -> float:
        """Return and reset the peak scheduling delay observed since the last call."""
        with self._lock:
            val = self._max_delay_ms
            self._max_delay_ms = 0.0
            return round(val, 2)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None


class WindowMessageProbe:
    """Measure Win32 message-pump round-trip latency against a hidden message-only HWND."""

    def __init__(self, timeout_ms: int = 2000) -> None:
        self._timeout_ms = timeout_ms
        self._ready_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._available = False

    @property
    def available(self) -> bool:
        return self._available

    def start(self) -> None:
        if sys.platform != "win32":
            self._available = False
            self._ready_event.set()
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready_event.clear()
        self._thread = threading.Thread(
            target=self._pump_loop, name="memguard-hwnd-probe", daemon=True
        )
        self._thread.start()
        self._ready_event.wait(timeout=2.0)

    def _pump_loop(self) -> None:
        kernel32, user32 = _get_win32_dlls()

        hinst = kernel32.GetModuleHandleW(None)
        hwnd = user32.CreateWindowExW(
            0,
            "STATIC",
            "MemGuardMessageProbe",
            0,
            0,
            0,
            0,
            0,
            _HWND_MESSAGE,
            None,
            hinst,
            None,
        )
        if not hwnd:
            self._available = False
            self._ready_event.set()
            return

        self._hwnd = int(hwnd)
        self._available = True
        self._ready_event.set()

        msg = wintypes.MSG()
        while True:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            if msg.message == _WM_CLOSE:
                user32.DestroyWindow(wintypes.HWND(hwnd))
                user32.PostQuitMessage(0)
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if user32.IsWindow(wintypes.HWND(hwnd)):
            user32.DestroyWindow(wintypes.HWND(hwnd))
        self._hwnd = None

    def measure_roundtrip_ms(self) -> float:
        """Send a synchronous WM_NULL message to the hidden message pump and time completion."""
        if sys.platform != "win32" or not self._available or self._hwnd is None:
            return 0.0

        _, user32 = _get_win32_dlls()
        result = ctypes.c_size_t(0)
        t0 = time.perf_counter_ns()
        ok = user32.SendMessageTimeoutW(
            wintypes.HWND(self._hwnd),
            _WM_NULL,
            0,
            0,
            _SMTO_BLOCK | _SMTO_ABORTIFHUNG,
            self._timeout_ms,
            ctypes.byref(result),
        )
        elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
        if ok == 0:
            return float(self._timeout_ms)
        return round(elapsed_ms, 2)

    def stop(self) -> None:
        if sys.platform == "win32" and self._hwnd is not None:
            with contextlib.suppress(Exception):
                _, user32 = _get_win32_dlls()
                user32.PostMessageW(wintypes.HWND(self._hwnd), _WM_CLOSE, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        self._available = False


class ResponsivenessMonitor:
    """Combines scheduling jitter and Win32 message-pump round-trip latency."""

    def __init__(
        self,
        *,
        timer_interval_ms: float = 200.0,
        stutter_threshold_ms: float = 200.0,
        msg_timeout_ms: int = 2000,
    ) -> None:
        self._stutter_threshold_ms = stutter_threshold_ms
        self._timer_probe = TimerJitterProbe(interval_ms=timer_interval_ms)
        self._window_probe = WindowMessageProbe(timeout_ms=msg_timeout_ms)

    def start(self) -> None:
        self._timer_probe.start()
        self._window_probe.start()

    def sample(self) -> ResponsivenessSnapshot:
        sched_ms = self._timer_probe.consume_max_delay_ms()
        msg_ms = self._window_probe.measure_roundtrip_ms()
        ui_ms = round(max(sched_ms, msg_ms), 2)
        return ResponsivenessSnapshot(
            sched_delay_ms=sched_ms,
            msg_roundtrip_ms=msg_ms,
            ui_latency_ms=ui_ms,
            stutter_event=ui_ms > self._stutter_threshold_ms,
            window_probe_available=self._window_probe.available,
        )

    def stop(self) -> None:
        self._timer_probe.stop()
        self._window_probe.stop()

    def __enter__(self) -> ResponsivenessMonitor:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
