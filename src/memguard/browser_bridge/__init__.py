"""Native Messaging bridge and Named Pipe IPC for Chromium tab discarding."""

from memguard.browser_bridge.bridge import BrowserBridgeServer
from memguard.browser_bridge.pipe_ipc import NamedPipeServer, default_pipe_name
from memguard.browser_bridge.protocol import (
    TabInfo,
    encode_native_message,
    parse_tabs_report,
    read_native_message,
    write_native_message,
)

__all__ = [
    "BrowserBridgeServer",
    "NamedPipeServer",
    "TabInfo",
    "default_pipe_name",
    "encode_native_message",
    "parse_tabs_report",
    "read_native_message",
    "write_native_message",
]
