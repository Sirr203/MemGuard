"""System and per-process memory telemetry using official Win32 APIs and psutil."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys
from dataclasses import dataclass

import psutil

_MB = 1024.0 * 1024.0
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
_WIN32_MEM_APIS: tuple[ctypes.WinDLL, ctypes.WinDLL] | None = None


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _PerformanceInformation(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", wintypes.DWORD),
        ("ProcessCount", wintypes.DWORD),
        ("ThreadCount", wintypes.DWORD),
    ]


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


def _get_win32_mem_dlls() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    global _WIN32_MEM_APIS
    if _WIN32_MEM_APIS is not None:
        return _WIN32_MEM_APIS

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)

    kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.c_void_p]
    kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL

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

    psapi.GetPerformanceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    psapi.GetPerformanceInfo.restype = wintypes.BOOL

    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    _WIN32_MEM_APIS = (kernel32, psapi)
    return _WIN32_MEM_APIS


@dataclass(frozen=True, slots=True)
class SystemMemorySnapshot:
    """System-wide physical and virtual commit memory state."""

    total_usable_mb: float
    avail_mb: float
    memory_load_pct: float
    commit_mb: float
    commit_limit_mb: float
    commit_ratio: float
    commit_pct: float
    system_cache_mb: float


@dataclass(frozen=True, slots=True)
class ProcessMemInfo:
    """Per-process working set and private bytes summary."""

    pid: int
    name: str
    working_set_mb: float
    private_mb: float


def read_system_memory() -> SystemMemorySnapshot:
    """Read physical RAM and commit charge via Win32 GlobalMemoryStatusEx + GetPerformanceInfo."""
    if sys.platform != "win32":
        vm = psutil.virtual_memory()
        total_mb = vm.total / _MB
        avail_mb = vm.available / _MB
        used_mb = (vm.total - vm.available) / _MB
        ratio = used_mb / total_mb if total_mb > 0 else 0.0
        return SystemMemorySnapshot(
            total_usable_mb=round(total_mb, 2),
            avail_mb=round(avail_mb, 2),
            memory_load_pct=round(vm.percent, 2),
            commit_mb=round(used_mb, 2),
            commit_limit_mb=round(total_mb, 2),
            commit_ratio=round(ratio, 4),
            commit_pct=round(ratio * 100.0, 2),
            system_cache_mb=0.0,
        )

    kernel32, psapi = _get_win32_mem_dlls()
    mem_status = _MemoryStatusEx()
    mem_status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not kernel32.GlobalMemoryStatusEx(ctypes.byref(mem_status)):
        raise ctypes.WinError(ctypes.get_last_error())

    perf_info = _PerformanceInformation()
    perf_info.cb = ctypes.sizeof(_PerformanceInformation)
    if not psapi.GetPerformanceInfo(
        ctypes.byref(perf_info), ctypes.sizeof(_PerformanceInformation)
    ):
        raise ctypes.WinError(ctypes.get_last_error())

    page_size = int(perf_info.PageSize)
    total_usable_mb = mem_status.ullTotalPhys / _MB
    avail_mb = mem_status.ullAvailPhys / _MB
    commit_mb = (perf_info.CommitTotal * page_size) / _MB
    commit_limit_mb = (perf_info.CommitLimit * page_size) / _MB
    commit_ratio = commit_mb / commit_limit_mb if commit_limit_mb > 0 else 0.0
    system_cache_mb = (perf_info.SystemCache * page_size) / _MB

    return SystemMemorySnapshot(
        total_usable_mb=round(total_usable_mb, 2),
        avail_mb=round(avail_mb, 2),
        memory_load_pct=float(mem_status.dwMemoryLoad),
        commit_mb=round(commit_mb, 2),
        commit_limit_mb=round(commit_limit_mb, 2),
        commit_ratio=round(commit_ratio, 4),
        commit_pct=round(commit_ratio * 100.0, 2),
        system_cache_mb=round(system_cache_mb, 2),
    )


def _read_top_processes_win32_toolhelp(limit: int) -> list[ProcessMemInfo]:
    """Fast ~8 ms Win32 fallback enumerating accessible user processes via Toolhelp32."""
    kernel32, psapi = _get_win32_mem_dlls()
    snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return []

    entries: list[ProcessMemInfo] = []
    entry = _ProcessEntry32W()
    entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
    pmc = _ProcessMemoryCountersEx()
    pmc.cb = ctypes.sizeof(_ProcessMemoryCountersEx)

    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            if pid > 0:
                handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if handle:
                    try:
                        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                            entries.append(
                                ProcessMemInfo(
                                    pid=pid,
                                    name=entry.szExeFile,
                                    working_set_mb=round(pmc.WorkingSetSize / _MB, 2),
                                    private_mb=round(pmc.PrivateUsage / _MB, 2),
                                )
                            )
                    finally:
                        kernel32.CloseHandle(handle)
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)

    entries.sort(key=lambda item: item.working_set_mb, reverse=True)
    return entries[:limit]


def read_top_processes(limit: int = 10) -> list[ProcessMemInfo]:
    """Return top ``limit`` processes sorted by Working Set descending."""
    if sys.platform == "win32":
        return _read_top_processes_win32_toolhelp(limit)

    entries: list[ProcessMemInfo] = []
    for proc in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            info = proc.info
            pid = int(info["pid"])
            if pid == 0:
                continue
            mem = info.get("memory_info")
            if mem is None:
                continue
            ws_mb = mem.rss / _MB
            priv_raw = getattr(mem, "private", None)
            priv_mb = (priv_raw if priv_raw is not None else mem.vms) / _MB
            entries.append(
                ProcessMemInfo(
                    pid=pid,
                    name=info.get("name") or f"pid-{pid}",
                    working_set_mb=round(ws_mb, 2),
                    private_mb=round(priv_mb, 2),
                )
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    entries.sort(key=lambda item: item.working_set_mb, reverse=True)
    return entries[:limit]
