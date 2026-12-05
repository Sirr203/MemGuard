"""Local Windows Named Pipe IPC (zero network ports) for Native Messaging bridge."""

from __future__ import annotations

import contextlib
import getpass
import json
import sys
import threading
import time
import uuid
from collections.abc import Callable

_PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
_ERROR_PIPE_BUSY = 231
_ERROR_NO_DATA = 232
_ERROR_BROKEN_PIPE = 109


def default_pipe_name() -> str:
    """Return a user-scoped Windows Named Pipe path (no TCP/UDP port)."""
    safe_user = "".join(c if c.isalnum() or c in "-_" else "_" for c in getpass.getuser())
    return rf"\\.\pipe\memguard_bridge_{safe_user}"


class NamedPipeServer:
    """Multi-client local Windows Named Pipe server using newline-delimited JSON."""

    def __init__(
        self,
        *,
        pipe_name: str | None = None,
        on_message: Callable[[str, dict[str, object]], None] | None = None,
        on_disconnect: Callable[[str], None] | None = None,
    ) -> None:
        self.pipe_name = pipe_name or default_pipe_name()
        self._on_message = on_message
        self._on_disconnect = on_disconnect
        self._stop_event = threading.Event()
        self._accept_thread: threading.Thread | None = None
        self._clients: dict[str, object] = {}
        self._clients_lock = threading.Lock()

    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._accept_thread is not None and self._accept_thread.is_alive():
            return
        self._stop_event.clear()
        self._accept_thread = threading.Thread(
            target=self._accept_loop, name="memguard-pipe-accept", daemon=True
        )
        self._accept_thread.start()

    def send_to_client(self, client_id: str, payload: dict[str, object]) -> bool:
        """Send one JSON message line to a connected Native Host client."""
        if sys.platform != "win32":
            return False
        import win32file  # type: ignore[import-untyped]

        with self._clients_lock:
            handle = self._clients.get(client_id)
        if handle is None:
            return False
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            win32file.WriteFile(handle, data)
            return True
        except Exception:
            return False

    def stop(self) -> None:
        if sys.platform != "win32":
            return
        self._stop_event.set()
        # Wake a blocking ConnectNamedPipe call with a brief dummy client open.
        with contextlib.suppress(Exception):
            import win32file

            handle = win32file.CreateFile(
                self.pipe_name,
                win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,
                None,
            )
            win32file.CloseHandle(handle)

        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
            self._accept_thread = None

        with self._clients_lock:
            import win32file

            for handle in self._clients.values():
                with contextlib.suppress(Exception):
                    win32file.CloseHandle(handle)
            self._clients.clear()

    def _accept_loop(self) -> None:
        import win32file  # type: ignore[import-untyped]
        import win32pipe  # type: ignore[import-untyped]

        while not self._stop_event.is_set():
            pipe_handle = None
            try:
                pipe_handle = win32pipe.CreateNamedPipe(
                    self.pipe_name,
                    win32pipe.PIPE_ACCESS_DUPLEX,
                    win32pipe.PIPE_TYPE_BYTE
                    | win32pipe.PIPE_READMODE_BYTE
                    | win32pipe.PIPE_WAIT
                    | _PIPE_REJECT_REMOTE_CLIENTS,
                    win32pipe.PIPE_UNLIMITED_INSTANCES,
                    65536,
                    65536,
                    0,
                    None,
                )
                win32pipe.ConnectNamedPipe(pipe_handle, None)
                if self._stop_event.is_set():
                    win32file.CloseHandle(pipe_handle)
                    break
                client_id = uuid.uuid4().hex[:10]
                with self._clients_lock:
                    self._clients[client_id] = pipe_handle
                worker = threading.Thread(
                    target=self._client_loop,
                    args=(client_id, pipe_handle),
                    name=f"memguard-pipe-{client_id}",
                    daemon=True,
                )
                worker.start()
            except Exception:
                if pipe_handle is not None:
                    with contextlib.suppress(Exception):
                        win32file.CloseHandle(pipe_handle)
                if not self._stop_event.is_set():
                    time.sleep(0.2)

    def _client_loop(self, client_id: str, handle: object) -> None:
        import win32file  # type: ignore[import-untyped]
        import win32pipe  # type: ignore[import-untyped]

        buf = b""
        try:
            while not self._stop_event.is_set():
                try:
                    _, avail, _ = win32pipe.PeekNamedPipe(handle, 0)
                except Exception:
                    break
                if avail == 0:
                    time.sleep(0.05)
                    continue
                _, chunk = win32file.ReadFile(handle, min(avail, 65536))
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    with contextlib.suppress(Exception):
                        payload = json.loads(line.decode("utf-8"))
                        if isinstance(payload, dict) and self._on_message is not None:
                            self._on_message(client_id, payload)
        finally:
            with self._clients_lock:
                self._clients.pop(client_id, None)
            with contextlib.suppress(Exception):
                win32file.CloseHandle(handle)
            if self._on_disconnect is not None:
                with contextlib.suppress(Exception):
                    self._on_disconnect(client_id)


def connect_named_pipe(pipe_name: str, *, timeout_ms: int = 1000) -> object | None:
    """Open a client handle to an existing Windows Named Pipe server."""
    if sys.platform != "win32":
        return None
    import pywintypes  # type: ignore[import-untyped]
    import win32file  # type: ignore[import-untyped]
    import win32pipe  # type: ignore[import-untyped]

    try:
        return win32file.CreateFile(
            pipe_name,
            win32file.GENERIC_READ | win32file.GENERIC_WRITE,
            0,
            None,
            win32file.OPEN_EXISTING,
            0,
            None,
        )
    except pywintypes.error as exc:
        if exc.winerror == _ERROR_PIPE_BUSY:
            with contextlib.suppress(Exception):
                win32pipe.WaitNamedPipe(pipe_name, timeout_ms)
                return win32file.CreateFile(
                    pipe_name,
                    win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                    0,
                    None,
                    win32file.OPEN_EXISTING,
                    0,
                    None,
                )
        return None
