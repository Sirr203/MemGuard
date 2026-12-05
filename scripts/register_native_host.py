"""Generate Native Messaging manifest & HKCU registration commands for Chromium browsers."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

HOST_NAME = "com.memguard.bridge"
HKCU_REGISTRY_KEYS: dict[str, str] = {
    "chrome": rf"HKCU\Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}",
    "edge": rf"HKCU\Software\Microsoft\Edge\NativeMessagingHosts\{HOST_NAME}",
    "coccoc": rf"HKCU\Software\CocCoc\Browser\NativeMessagingHosts\{HOST_NAME}",
}


def build_manifest(*, wrapper_bat_path: Path, extension_ids: list[str]) -> dict[str, object]:
    """Build Chromium Native Messaging host manifest JSON."""
    origins = [
        f"chrome-extension://{ext_id.strip()}/" for ext_id in extension_ids if ext_id.strip()
    ]
    return {
        "name": HOST_NAME,
        "description": "MemGuard Native Messaging host (Named Pipe bridge, zero open ports)",
        "path": str(wrapper_bat_path.resolve()),
        "type": "stdio",
        "allowed_origins": origins,
    }


def build_reg_commands(manifest_path: Path, browsers: list[str]) -> list[list[str]]:
    """Build HKCU ``reg add`` commands (no elevation required)."""
    resolved = str(manifest_path.resolve())
    commands: list[list[str]] = []
    for key in browsers:
        reg_path = HKCU_REGISTRY_KEYS[key]
        commands.append(["reg", "add", reg_path, "/ve", "/t", "REG_SZ", "/d", resolved, "/f"])
    return commands


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate Native Messaging manifest and HKCU registration command."
    )
    parser.add_argument(
        "--extension-id",
        action="append",
        required=True,
        help="32-char unpacked extension ID from chrome://extensions (repeatable).",
    )
    parser.add_argument(
        "--browser",
        choices=("chrome", "edge", "coccoc", "all"),
        default="chrome",
        help="Target Chromium browser registry root (default: chrome).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the HKCU registry key(s). Without --apply, prints the exact commands only.",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    python_exe = (repo_root / ".venv" / "Scripts" / "python.exe").resolve()
    if not python_exe.exists():
        python_exe = Path(sys.executable).resolve()

    bat_path = repo_root / "scripts" / "memguard_native_host.bat"
    bat_content = (
        "@echo off\r\n"
        f'"{python_exe}" -m memguard.browser_bridge.native_host %*\r\n'
    )
    bat_path.write_text(bat_content, encoding="utf-8")

    manifest_path = repo_root / "extension" / f"{HOST_NAME}.json"
    manifest = build_manifest(wrapper_bat_path=bat_path, extension_ids=args.extension_id)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    targets = ["chrome", "edge", "coccoc"] if args.browser == "all" else [args.browser]
    reg_cmds = build_reg_commands(manifest_path, targets)

    print(f"Generated wrapper:  {bat_path}")
    print(f"Generated manifest: {manifest_path}")
    print("\nHKCU Registry commands (no Admin required):")
    for cmd in reg_cmds:
        print(" ", subprocess.list2cmdline(cmd))

    if not args.apply:
        print("\nDry-run only. Re-run with --apply to register the HKCU key(s).")
        return 0

    for cmd in reg_cmds:
        res = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if res.returncode != 0:
            print(f"Failed: {res.stderr.strip()}")
            return res.returncode
    print("\nRegistered Native Messaging host in HKCU successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
