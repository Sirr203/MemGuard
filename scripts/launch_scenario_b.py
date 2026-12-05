"""Repeatable launcher for Scenario B (VS Code + 15 neutral browser tabs)."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import time
from pathlib import Path

from memguard.bench.scenarios import SCENARIO_B_URLS

BROWSER_CANDIDATES: dict[str, list[Path]] = {
    "edge": [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ],
    "chrome": [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ],
}


def find_browser_executable(preferred: str = "chrome") -> Path | None:
    """Locate Chrome or Edge executable on Windows."""
    order = [preferred] + [k for k in ("chrome", "edge") if k != preferred]
    for key in order:
        for candidate in BROWSER_CANDIDATES.get(key, []):
            if candidate.exists():
                return candidate
        which_name = "chrome" if key == "chrome" else "msedge"
        found = shutil.which(which_name)
        if found:
            return Path(found)
    return None


def find_vscode_executable() -> str | None:
    """Locate VS Code CLI/executable."""
    for candidate in (
        Path.home() / "AppData/Local/Programs/Microsoft VS Code/Code.exe",
        Path(r"C:\Program Files\Microsoft VS Code\Code.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    return shutil.which("code")


def build_launch_commands(
    *,
    browser_exe: Path,
    vscode_exe: str | None,
    workspace_path: Path,
    urls: tuple[str, ...] = SCENARIO_B_URLS,
    open_vscode: bool = True,
) -> list[list[str]]:
    """Build deterministic commands for VS Code + 15 browser tabs."""
    commands: list[list[str]] = []
    if open_vscode and vscode_exe:
        commands.append([vscode_exe, "--new-window", str(workspace_path)])

    if urls:
        # Open the first URL in a new window, then append remaining URLs as tabs.
        commands.append([str(browser_exe), "--new-window", urls[0]])
        for url in urls[1:]:
            commands.append([str(browser_exe), url])
    return commands


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Launch VS Code + 15 neutral browser tabs for MemGuard Scenarios B & C."
    )
    parser.add_argument(
        "--browser",
        choices=("chrome", "edge"),
        default="chrome",
        help="Chromium browser to launch (default: chrome).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Seconds between opening each browser tab (default: 0.5s).",
    )
    parser.add_argument(
        "--no-vscode",
        action="store_true",
        help="Skip launching VS Code (if it is already open).",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path.cwd(),
        help="Folder to open in VS Code (default: current directory).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print URLs and commands without launching applications.",
    )
    args = parser.parse_args()

    browser_exe = find_browser_executable(args.browser)
    if browser_exe is None:
        print("Error: Neither Chrome nor Edge executable was found.")
        return 1

    vscode_exe = None if args.no_vscode else find_vscode_executable()
    commands = build_launch_commands(
        browser_exe=browser_exe,
        vscode_exe=vscode_exe,
        workspace_path=args.workspace,
        open_vscode=not args.no_vscode,
    )

    if args.dry_run:
        print(f"Browser: {browser_exe}")
        print(f"VS Code: {vscode_exe or 'skipped/not found'}")
        print(f"Tabs ({len(SCENARIO_B_URLS)}):")
        for idx, url in enumerate(SCENARIO_B_URLS, start=1):
            print(f"  {idx:2d}. {url}")
        return 0

    for idx, cmd in enumerate(commands):
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if idx > 0:
            time.sleep(max(0.0, args.delay))

    print(
        f"Launched {len(SCENARIO_B_URLS)} tabs in {browser_exe.name}"
        + (" + VS Code" if (not args.no_vscode and vscode_exe) else "")
        + "."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
