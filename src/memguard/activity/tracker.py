"""Low-overhead per-process activity, I/O rate, and process-tree tracking."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import sys
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from memguard.activity.audio import get_active_audio_pids
from memguard.activity.foreground import get_foreground_pid
from memguard.activity.idle import get_user_idle_seconds

_MB = 1024.0 * 1024.0
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
_TERMINAL_HELPER_NAMES = frozenset({"conhost.exe", "openconsole.exe"})
_STOP_ANCESTOR_NAMES = frozenset({"explorer.exe", "services.exe", "wininit.exe", "system"})
_WIN32_TRACK_APIS: tuple[ctypes.WinDLL, ctypes.WinDLL] | None = None


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _ProcessMemoryCountersEx(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


def _get_win32_track_apis() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    global _WIN32_TRACK_APIS
    if _WIN32_TRACK_APIS is not None:
        return _WIN32_TRACK_APIS

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)

    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetProcessIoCounters.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.GetProcessIoCounters.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    _WIN32_TRACK_APIS = (kernel32, psapi)
    return _WIN32_TRACK_APIS


@dataclass(frozen=True, slots=True)
class ProcessActivity:
    """Snapshot of an active or background process for policy evaluation."""

    pid: int
    ppid: int
    name: str
    exe_path: str
    working_set_mb: float
    private_mb: float
    io_bytes_per_sec: float
    idle_seconds: float
    is_foreground_tree: bool
    is_audio_active: bool
    is_terminal_active: bool
    accessible: bool


@dataclass(frozen=True, slots=True)
class ActivityFrame:
    """Complete activity telemetry for one control tick."""

    timestamp_mono: float
    foreground_pid: int | None
    user_idle_sec: float
    audio_pids: frozenset[int]
    processes: list[ProcessActivity]


@dataclass(frozen=True, slots=True)
class _RawProcEntry:
    pid: int
    ppid: int
    name: str
    exe_path: str
    working_set_mb: float
    private_mb: float
    io_total_bytes: int
    accessible: bool


def expand_descendants(roots: set[int], children_map: dict[int, list[int]]) -> set[int]:
    """Traverse parent->child edges outward from ``roots``."""
    visited = set(roots)
    queue = deque(roots)
    while queue:
        cur = queue.popleft()
        for child in children_map.get(cur, ()):
            if child not in visited:
                visited.add(child)
                queue.append(child)
    return visited


def expand_ancestors(
    pids: set[int], parent_map: dict[int, int], name_map: dict[int, str]
) -> set[int]:
    """Walk up parent pointers without crossing desktop/service roots."""
    visited = set(pids)
    for pid in pids:
        cur = pid
        for _ in range(16):
            parent = parent_map.get(cur)
            if parent is None or parent <= 4 or parent in visited:
                break
            pname = name_map.get(parent, "").lower()
            if pname in _STOP_ANCESTOR_NAMES:
                break
            visited.add(parent)
            cur = parent
    return visited


def find_active_terminal_trees(
    name_map: dict[int, str],
    children_map: dict[int, list[int]],
    terminal_hosts: frozenset[str],
) -> set[int]:
    """Return PIDs of terminal hosts that currently have non-helper child commands."""
    active_roots: set[int] = set()
    for pid, name in name_map.items():
        if name.lower() not in terminal_hosts:
            continue
        children = children_map.get(pid, ())
        has_real_child = any(
            name_map.get(child_pid, "").lower() not in _TERMINAL_HELPER_NAMES
            for child_pid in children
        )
        if has_real_child:
            active_roots.add(pid)
    return expand_descendants(active_roots, children_map)


class ActivityTracker:
    """Stateful tracker computing per-process idle duration and delta I/O rates."""

    def __init__(
        self,
        *,
        terminal_hosts: list[str] | tuple[str, ...] = (),
        io_busy_bytes_per_sec: float = 524288.0,
        self_pid: int | None = None,
    ) -> None:
        self._terminal_hosts = frozenset(h.lower() for h in terminal_hosts)
        self._io_busy_threshold = io_busy_bytes_per_sec
        self._self_pid = os.getpid() if self_pid is None else self_pid
        self._prev_io: dict[int, tuple[float, int]] = {}
        self._last_active_mono: dict[int, float] = {}
        self._exe_cache: dict[tuple[int, str], str] = {}

    def sample(self, *, now_mono: float | None = None) -> ActivityFrame:
        """Collect foreground, user idle, audio sessions, and per-process activity."""
        now = time.monotonic() if now_mono is None else now_mono
        fg_pid = get_foreground_pid()
        user_idle = get_user_idle_seconds()
        audio_pids = get_active_audio_pids()
        raw_procs = self._read_raw_processes()

        return self.build_frame(
            now_mono=now,
            fg_pid=fg_pid,
            user_idle_sec=user_idle,
            audio_pids=audio_pids,
            raw_procs=raw_procs,
        )

    def build_frame(
        self,
        *,
        now_mono: float,
        fg_pid: int | None,
        user_idle_sec: float,
        audio_pids: set[int],
        raw_procs: list[_RawProcEntry],
    ) -> ActivityFrame:
        """Pure state update from raw process metrics (separately unit-testable)."""
        parent_map: dict[int, int] = {}
        name_map: dict[int, str] = {}
        children_map: dict[int, list[int]] = defaultdict(list)

        for raw in raw_procs:
            parent_map[raw.pid] = raw.ppid
            name_map[raw.pid] = raw.name
            if raw.ppid > 0 and raw.ppid != raw.pid:
                children_map[raw.ppid].append(raw.pid)

        fg_roots = {fg_pid} if fg_pid and fg_pid in name_map else set()
        # Never expand descendants from desktop/session roots (e.g. explorer.exe spawns
        # nearly all user apps, so clicking the taskbar must not mark every app foreground).
        fg_expand_roots = {
            pid for pid in fg_roots if name_map.get(pid, "").lower() not in _STOP_ANCESTOR_NAMES
        }
        fg_tree = (
            fg_roots
            | expand_descendants(fg_expand_roots, children_map)
            | expand_ancestors(fg_expand_roots, parent_map, name_map)
        )
        audio_tree = expand_ancestors(
            {p for p in audio_pids if p in name_map}, parent_map, name_map
        )
        terminal_tree = find_active_terminal_trees(name_map, children_map, self._terminal_hosts)
        if self._self_pid in name_map:
            self_ancestors = expand_ancestors({self._self_pid}, parent_map, name_map)
            terminal_tree |= {
                pid
                for pid in self_ancestors
                if pid == self._self_pid
                or name_map.get(pid, "").lower() in self._terminal_hosts
                or name_map.get(pid, "").lower() in {"python.exe", "memguard.exe"}
            }

        live_pids = {raw.pid for raw in raw_procs}
        for stale in list(self._prev_io):
            if stale not in live_pids:
                del self._prev_io[stale]
                self._last_active_mono.pop(stale, None)

        processes: list[ProcessActivity] = []
        for raw in raw_procs:
            io_rate = 0.0
            if raw.accessible:
                prev = self._prev_io.get(raw.pid)
                if prev is not None:
                    dt = now_mono - prev[0]
                    if dt > 0.05 and raw.io_total_bytes >= prev[1]:
                        io_rate = (raw.io_total_bytes - prev[1]) / dt
                self._prev_io[raw.pid] = (now_mono, raw.io_total_bytes)

            is_fg = raw.pid in fg_tree
            is_audio = raw.pid in audio_tree
            is_term = raw.pid in terminal_tree
            is_io_busy = io_rate >= self._io_busy_threshold

            if is_fg or is_audio or is_term or is_io_busy or raw.pid not in self._last_active_mono:
                # Newly discovered processes start their idle clock at 0s so we never
                # treat a brand-new process as long-idle on its first sample.
                self._last_active_mono[raw.pid] = now_mono

            idle_sec = max(0.0, now_mono - self._last_active_mono[raw.pid])
            processes.append(
                ProcessActivity(
                    pid=raw.pid,
                    ppid=raw.ppid,
                    name=raw.name,
                    exe_path=raw.exe_path,
                    working_set_mb=raw.working_set_mb,
                    private_mb=raw.private_mb,
                    io_bytes_per_sec=round(io_rate, 1),
                    idle_seconds=round(idle_sec, 1),
                    is_foreground_tree=is_fg,
                    is_audio_active=is_audio,
                    is_terminal_active=is_term,
                    accessible=raw.accessible,
                )
            )

        return ActivityFrame(
            timestamp_mono=now_mono,
            foreground_pid=fg_pid,
            user_idle_sec=user_idle_sec,
            audio_pids=frozenset(audio_tree),
            processes=processes,
        )

    def _read_raw_processes(self) -> list[_RawProcEntry]:
        if sys.platform != "win32":
            return []

        kernel32, psapi = _get_win32_track_apis()
        snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE_VALUE:
            return []

        entries: list[_RawProcEntry] = []
        pe = _ProcessEntry32W()
        pe.dwSize = ctypes.sizeof(_ProcessEntry32W)
        pmc = _ProcessMemoryCountersEx()
        pmc.cb = ctypes.sizeof(_ProcessMemoryCountersEx)
        ioc = _IoCounters()
        path_buf = ctypes.create_unicode_buffer(512)

        try:
            ok = kernel32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                pid = int(pe.th32ProcessID)
                ppid = int(pe.th32ParentProcessID)
                name = str(pe.szExeFile)
                if pid > 0:
                    ws_mb = 0.0
                    priv_mb = 0.0
                    io_total = 0
                    exe_path = ""
                    accessible = False

                    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                    if handle:
                        try:
                            accessible = True
                            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                                ws_mb = round(pmc.WorkingSetSize / _MB, 2)
                                priv_mb = round(pmc.PrivateUsage / _MB, 2)
                            if kernel32.GetProcessIoCounters(handle, ctypes.byref(ioc)):
                                io_total = int(ioc.ReadTransferCount + ioc.WriteTransferCount)
                            cache_key = (pid, name)
                            cached = self._exe_cache.get(cache_key)
                            if cached is not None:
                                exe_path = cached
                            else:
                                size = wintypes.DWORD(512)
                                if kernel32.QueryFullProcessImageNameW(
                                    handle, 0, path_buf, ctypes.byref(size)
                                ):
                                    exe_path = path_buf.value
                                    self._exe_cache[cache_key] = exe_path
                        finally:
                            kernel32.CloseHandle(handle)

                    entries.append(
                        _RawProcEntry(
                            pid=pid,
                            ppid=ppid,
                            name=name,
                            exe_path=exe_path,
                            working_set_mb=ws_mb,
                            private_mb=priv_mb,
                            io_total_bytes=io_total,
                            accessible=accessible,
                        )
                    )
                ok = kernel32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            kernel32.CloseHandle(snap)

        return entries
