"""Chromium Native Messaging host connecting stdin/stdout to MemGuard Named Pipe."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time

from memguard.browser_bridge.pipe_ipc import connect_named_pipe, default_pipe_name
from memguard.browser_bridge.protocol import read_native_message, write_native_message


def _enable_windows_binary_stdio() -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)


def run_native_host(*, pipe_name: str | None = None) -> int:
    """Relay Chrome/Edge Native Messaging frames to and from MemGuard's Named Pipe."""
    _enable_windows_binary_stdio()
    target_pipe = pipe_name or default_pipe_name()

    stop_event = threading.Event()
    stdout_lock = threading.Lock()
    state_lock = threading.Lock()
    latest_report: dict[str, object] | None = None
    outbound_queue: list[dict[str, object]] = []

    def pipe_relay_loop() -> None:
        import win32file  # type: ignore[import-untyped]
        import win32pipe  # type: ignore[import-untyped]

        while not stop_event.is_set():
            handle = connect_named_pipe(target_pipe, timeout_ms=500)
            if handle is None:
                stop_event.wait(1.0)
                continue

            buf = b""
            sent_initial = False
            try:
                while not stop_event.is_set():
                    with state_lock:
                        to_send = list(outbound_queue)
                        outbound_queue.clear()
                        if not sent_initial and latest_report is not None:
                            to_send.insert(0, latest_report)
                            sent_initial = True

                    for item in to_send:
                        raw = (json.dumps(item, separators=(",", ":")) + "\n").encode("utf-8")
                        win32file.WriteFile(handle, raw)

                    _, avail, _ = win32pipe.PeekNamedPipe(handle, 0)
                    if avail > 0:
                        _, chunk = win32file.ReadFile(handle, min(avail, 65536))
                        if not chunk:
                            break
                        buf += chunk
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            if not line.strip():
                                continue
                            cmd = json.loads(line.decode("utf-8"))
                            if isinstance(cmd, dict):
                                with stdout_lock:
                                    write_native_message(sys.stdout.buffer, cmd)
                    else:
                        time.sleep(0.05)
            except Exception:
                pass
            finally:
                with contextlib.suppress(Exception):
                    win32file.CloseHandle(handle)
                if not stop_event.is_set():
                    stop_event.wait(0.5)

    relay_thread = threading.Thread(target=pipe_relay_loop, daemon=True)
    relay_thread.start()

    try:
        while not stop_event.is_set():
            msg = read_native_message(sys.stdin.buffer)
            if msg is None:
                break
            with state_lock:
                if msg.get("type") == "tabs_report":
                    latest_report = msg
                outbound_queue.append(msg)
    except (EOFError, OSError, ValueError):
        pass
    finally:
        stop_event.set()
        relay_thread.join(timeout=1.5)

    return 0


def main() -> None:
    raise SystemExit(run_native_host())


if __name__ == "__main__":
    main()
