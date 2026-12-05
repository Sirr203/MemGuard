"""Cached PDH sampler for Windows memory, pagefile, and Process V2 counters."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Any

from memguard.monitor.memory import ProcessMemInfo

_MB = 1024.0 * 1024.0


@dataclass(frozen=True, slots=True)
class PdhSnapshot:
    """Paging and pagefile metrics collected from Windows PDH."""

    pages_input_sec: float
    pages_output_sec: float
    pagefile_pct: float
    available: bool
    error: str | None = None


def parse_process_v2_instance(instance_key: str) -> tuple[str, int] | None:
    """Parse a Windows 11 Process V2 instance key like ``'Code:10184'``."""
    if not instance_key or instance_key.startswith(("_Total", "Idle")):
        return None
    if ":" not in instance_key:
        return None
    name, pid_str = instance_key.rsplit(":", 1)
    try:
        pid = int(pid_str)
    except ValueError:
        return None
    if pid <= 0:
        return None
    return name, pid


class PdhSampler:
    """Persistent PDH query handle for low-overhead 1 Hz sampling.

    Uses ``AddEnglishCounter`` so counter paths work regardless of Windows UI
    display language. Degrades safely with ``available=False`` when PDH access
    is blocked (for example, inside restricted sandboxes).
    """

    COUNTER_PAGES_INPUT = r"\Memory\Pages Input/sec"
    COUNTER_PAGES_OUTPUT = r"\Memory\Pages Output/sec"
    COUNTER_PAGEFILE_PCT = r"\Paging File(_Total)\% Usage"
    COUNTER_PROC_WS = r"\Process V2(*)\Working Set"
    COUNTER_PROC_PRIV = r"\Process V2(*)\Working Set - Private"

    def __init__(self) -> None:
        self._win32pdh: Any | None = None
        self._query: Any | None = None
        self._counters: dict[str, Any] = {}
        self._proc_counters: dict[str, Any] = {}
        self._initialized = False
        self._primed = False
        self._available = False
        self._proc_v2_available = False
        self._error: str | None = None

    @property
    def proc_v2_available(self) -> bool:
        """Whether Windows 11 Process V2 counters are active on this sampler."""
        return self._proc_v2_available

    def open(self) -> None:
        """Open and prime the PDH query if possible."""
        if self._initialized:
            return
        self._initialized = True
        try:
            import win32pdh  # type: ignore[import-untyped]

            self._win32pdh = win32pdh
            self._query = win32pdh.OpenQuery()
            self._counters = {
                "pages_in": win32pdh.AddEnglishCounter(self._query, self.COUNTER_PAGES_INPUT),
                "pages_out": win32pdh.AddEnglishCounter(self._query, self.COUNTER_PAGES_OUTPUT),
                "pagefile_pct": win32pdh.AddEnglishCounter(self._query, self.COUNTER_PAGEFILE_PCT),
            }

            # Process V2 is available on Windows 11 and lets us sample all processes
            # (including protected ones like Memory Compression) in ~3.5 ms.
            try:
                ws_c = win32pdh.AddEnglishCounter(self._query, self.COUNTER_PROC_WS)
                priv_c = win32pdh.AddEnglishCounter(self._query, self.COUNTER_PROC_PRIV)
                self._proc_counters = {"ws": ws_c, "priv": priv_c}
                self._proc_v2_available = True
            except Exception:
                self._proc_counters = {}
                self._proc_v2_available = False

            # Prime rate counters (Pages Input/Output per sec need two samples).
            win32pdh.CollectQueryData(self._query)
            self._primed = True
            self._available = True
            self._error = None
        except Exception as exc:
            self._available = False
            self._proc_v2_available = False
            self._error = f"{type(exc).__name__}: {exc}"
            self.close()

    def sample(self) -> PdhSnapshot:
        """Collect formatted values for the active PDH query."""
        if not self._initialized:
            self.open()

        if not self._available or self._query is None or self._win32pdh is None:
            return PdhSnapshot(
                pages_input_sec=0.0,
                pages_output_sec=0.0,
                pagefile_pct=0.0,
                available=False,
                error=self._error,
            )

        try:
            self._win32pdh.CollectQueryData(self._query)
            if not self._primed:
                self._primed = True
                return PdhSnapshot(0.0, 0.0, 0.0, available=True)

            pages_in = self._read_counter("pages_in")
            pages_out = self._read_counter("pages_out")
            pagefile_pct = self._read_counter("pagefile_pct")
            return PdhSnapshot(
                pages_input_sec=max(0.0, pages_in),
                pages_output_sec=max(0.0, pages_out),
                pagefile_pct=max(0.0, min(100.0, pagefile_pct)),
                available=True,
            )
        except Exception as exc:
            self._error = f"{type(exc).__name__}: {exc}"
            return PdhSnapshot(0.0, 0.0, 0.0, available=False, error=self._error)

    def read_top_processes(self, limit: int = 10) -> list[ProcessMemInfo] | None:
        """Read top processes from Process V2 counters collected during ``sample()``."""
        if (
            not self._available
            or not self._proc_v2_available
            or self._query is None
            or self._win32pdh is None
        ):
            return None

        try:
            ws_map = self._win32pdh.GetFormattedCounterArray(
                self._proc_counters["ws"], self._win32pdh.PDH_FMT_LARGE
            )
            priv_map = self._win32pdh.GetFormattedCounterArray(
                self._proc_counters["priv"], self._win32pdh.PDH_FMT_LARGE
            )
        except Exception:
            return None

        entries: list[ProcessMemInfo] = []
        for instance_key, ws_bytes in ws_map.items():
            parsed = parse_process_v2_instance(instance_key)
            if parsed is None:
                continue
            name, pid = parsed
            priv_bytes = priv_map.get(instance_key, 0)
            entries.append(
                ProcessMemInfo(
                    pid=pid,
                    name=name,
                    working_set_mb=round(float(ws_bytes) / _MB, 2),
                    private_mb=round(float(priv_bytes) / _MB, 2),
                )
            )

        entries.sort(key=lambda item: item.working_set_mb, reverse=True)
        return entries[:limit]

    def _read_counter(self, key: str) -> float:
        assert self._win32pdh is not None
        try:
            _, value = self._win32pdh.GetFormattedCounterValue(
                self._counters[key], self._win32pdh.PDH_FMT_DOUBLE
            )
            return float(value)
        except Exception:
            return 0.0

    def close(self) -> None:
        """Release the underlying PDH query handle."""
        if self._query is not None and self._win32pdh is not None:
            with contextlib.suppress(Exception):
                self._win32pdh.CloseQuery(self._query)
        self._query = None
        self._counters.clear()
        self._proc_counters.clear()

    def __enter__(self) -> PdhSampler:
        self.open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
