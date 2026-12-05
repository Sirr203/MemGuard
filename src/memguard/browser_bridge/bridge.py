"""In-process browser bridge server coordinating connected MV3 Native Hosts."""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque

from memguard.browser_bridge.pipe_ipc import NamedPipeServer
from memguard.browser_bridge.protocol import TabInfo, parse_tabs_report


class BrowserBridgeServer:
    """Tracks live tab reports from Chromium extensions over Windows Named Pipe."""

    def __init__(self, *, pipe_name: str | None = None, stale_after_sec: float = 30.0) -> None:
        self._stale_after_sec = stale_after_sec
        self._lock = threading.Lock()
        self._tabs_by_client: dict[str, tuple[float, list[TabInfo]]] = {}
        self._discard_results: deque[dict[str, object]] = deque(maxlen=200)
        self._pipe = NamedPipeServer(
            pipe_name=pipe_name,
            on_message=self._handle_message,
            on_disconnect=self._handle_disconnect,
        )

    @property
    def pipe_name(self) -> str:
        return self._pipe.pipe_name

    def start(self) -> None:
        self._pipe.start()

    def stop(self) -> None:
        self._pipe.stop()

    def __enter__(self) -> BrowserBridgeServer:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    def connected_clients_count(self) -> int:
        now = time.monotonic()
        with self._lock:
            return sum(
                1 for ts, _ in self._tabs_by_client.values() if (now - ts) <= self._stale_after_sec
            )

    def get_tabs(self) -> list[TabInfo]:
        """Return fresh tab metadata aggregated across connected Chromium browsers."""
        now = time.monotonic()
        with self._lock:
            tabs: list[TabInfo] = []
            for ts, client_tabs in self._tabs_by_client.values():
                if (now - ts) <= self._stale_after_sec:
                    tabs.extend(client_tabs)
            return tabs

    def request_discard(
        self, client_id: str, tab_ids: list[int], *, min_idle_ms: int
    ) -> str | None:
        """Send a ``discard_tabs`` command to the Native Host owning ``client_id``."""
        if not tab_ids:
            return None
        request_id = uuid.uuid4().hex[:8]
        ok = self._pipe.send_to_client(
            client_id,
            {
                "type": "discard_tabs",
                "requestId": request_id,
                "tabIds": tab_ids,
                "minIdleMs": min_idle_ms,
            },
        )
        return request_id if ok else None

    def pop_discard_results(self) -> list[dict[str, object]]:
        """Consume any ``discard_result`` acknowledgements returned by extensions."""
        with self._lock:
            items = list(self._discard_results)
            self._discard_results.clear()
            return items

    def _handle_message(self, client_id: str, payload: dict[str, object]) -> None:
        msg_type = payload.get("type")
        if msg_type == "tabs_report":
            parsed = parse_tabs_report(payload, client_id=client_id)
            with self._lock:
                self._tabs_by_client[client_id] = (time.monotonic(), parsed)
        elif msg_type == "discard_result":
            with self._lock:
                self._discard_results.append(payload)

    def _handle_disconnect(self, client_id: str) -> None:
        with self._lock:
            self._tabs_by_client.pop(client_id, None)
