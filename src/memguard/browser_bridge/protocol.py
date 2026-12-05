"""Chrome/Edge Native Messaging framing and sanitized tab metadata schema."""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import BinaryIO

MAX_NATIVE_MESSAGE_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class TabInfo:
    """Sanitized browser tab state reported by the MemGuard MV3 extension."""

    tab_id: int
    window_id: int
    browser: str
    client_id: str
    scheme: str
    host: str
    is_protected_url: bool
    last_accessed_ms: int
    audible: bool
    pinned: bool
    active: bool
    discarded: bool
    has_unsaved_form: bool

    def idle_seconds(self, now_ms: float) -> float:
        """Return seconds elapsed since the tab was last accessed."""
        if self.last_accessed_ms <= 0:
            return 0.0
        return max(0.0, (now_ms - self.last_accessed_ms) / 1000.0)


def encode_native_message(payload: dict[str, object]) -> bytes:
    """Encode a JSON object as a Chrome Native Messaging length-prefixed frame."""
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_NATIVE_MESSAGE_BYTES:
        raise ValueError(f"Native message exceeds 1 MiB limit ({len(raw)} bytes)")
    return struct.pack("<I", len(raw)) + raw


def read_native_message(stream: BinaryIO) -> dict[str, object] | None:
    """Read one length-prefixed JSON frame from ``stream``, returning None on EOF."""
    header = stream.read(4)
    if not header:
        return None
    if len(header) < 4:
        raise EOFError("Truncated Native Messaging length header")
    (length,) = struct.unpack("<I", header)
    if length == 0:
        return {}
    if length > MAX_NATIVE_MESSAGE_BYTES:
        raise ValueError(f"Native message frame too large: {length} bytes")
    body = stream.read(length)
    if len(body) < length:
        raise EOFError("Truncated Native Messaging payload")
    parsed = json.loads(body.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("Native Messaging payload must be a JSON object")
    return parsed


def write_native_message(stream: BinaryIO, payload: dict[str, object]) -> None:
    """Write and flush a Native Messaging frame to ``stream``."""
    stream.write(encode_native_message(payload))
    stream.flush()


def parse_tabs_report(
    payload: dict[str, object], *, client_id: str = "default"
) -> list[TabInfo]:
    """Convert a ``tabs_report`` message into typed ``TabInfo`` records."""
    browser = str(payload.get("browser", "chromium"))
    raw_tabs = payload.get("tabs", [])
    if not isinstance(raw_tabs, list):
        return []

    tabs: list[TabInfo] = []
    for item in raw_tabs:
        if not isinstance(item, dict):
            continue
        tab_id = item.get("id")
        if not isinstance(tab_id, int):
            continue
        tabs.append(
            TabInfo(
                tab_id=tab_id,
                window_id=int(item.get("windowId", 0) or 0),
                browser=browser,
                client_id=client_id,
                scheme=str(item.get("scheme", "")),
                host=str(item.get("host", "")),
                is_protected_url=bool(item.get("isProtectedUrl", False)),
                last_accessed_ms=int(item.get("lastAccessed", 0) or 0),
                audible=bool(item.get("audible", False)),
                pinned=bool(item.get("pinned", False)),
                active=bool(item.get("active", False)),
                discarded=bool(item.get("discarded", False)),
                has_unsaved_form=bool(item.get("hasUnsavedForm", False)),
            )
        )
    return tabs
