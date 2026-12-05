"""Unit tests for the Scenario B launcher script."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_launcher_module():
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "launch_scenario_b.py"
    spec = importlib.util.spec_from_file_location("launch_scenario_b", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_launch_commands_structure(tmp_path: Path) -> None:
    launcher = _load_launcher_module()
    browser = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    cmds = launcher.build_launch_commands(
        browser_exe=browser,
        vscode_exe="code",
        workspace_path=tmp_path,
        urls=("https://a.example", "https://b.example", "https://c.example"),
        open_vscode=True,
    )
    assert cmds[0] == ["code", "--new-window", str(tmp_path)]
    assert cmds[1] == [str(browser), "--new-window", "https://a.example"]
    assert cmds[2] == [str(browser), "https://b.example"]
    assert cmds[3] == [str(browser), "https://c.example"]
