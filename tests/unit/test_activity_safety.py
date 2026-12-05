"""Unit tests for safety exclusions, activity tree building, and process idle tracking."""

from __future__ import annotations

from memguard.activity.tracker import ActivityTracker, ProcessActivity, _RawProcEntry
from memguard.config.schema import ActivityConfig, SafetyConfig
from memguard.policy.safety import evaluate_safety


def _make_proc(
    *,
    pid: int = 1234,
    ppid: int = 100,
    name: str = "chrome.exe",
    exe_path: str = r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ws_mb: float = 200.0,
    io_rate: float = 0.0,
    idle_sec: float = 120.0,
    fg: bool = False,
    audio: bool = False,
    term: bool = False,
    accessible: bool = True,
) -> ProcessActivity:
    return ProcessActivity(
        pid=pid,
        ppid=ppid,
        name=name,
        exe_path=exe_path,
        working_set_mb=ws_mb,
        private_mb=ws_mb,
        io_bytes_per_sec=io_rate,
        idle_seconds=idle_sec,
        is_foreground_tree=fg,
        is_audio_active=audio,
        is_terminal_active=term,
        accessible=accessible,
    )


def test_safety_blocks_all_protected_categories() -> None:
    safety_cfg = SafetyConfig()
    act_cfg = ActivityConfig(io_busy_bytes_per_sec=1000.0)

    assert evaluate_safety(
        _make_proc(pid=4, name="System"), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "kernel_or_self"
    assert evaluate_safety(
        _make_proc(pid=9999), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "kernel_or_self"
    assert evaluate_safety(
        _make_proc(name="MsMpEng.exe"), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "whitelisted"
    assert evaluate_safety(
        _make_proc(name="helper.exe", exe_path=r"C:\Windows\System32\helper.exe"),
        self_pid=9999,
        safety_cfg=safety_cfg,
        activity_cfg=act_cfg,
    ).reason == "windows_core_or_av"
    assert evaluate_safety(
        _make_proc(fg=True), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "foreground_tree"
    assert evaluate_safety(
        _make_proc(audio=True), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "active_audio"
    assert evaluate_safety(
        _make_proc(io_rate=2000.0), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "active_io"
    assert evaluate_safety(
        _make_proc(term=True), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "active_terminal_command"

    assert evaluate_safety(
        _make_proc(name="agy.exe"), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "whitelisted"
    assert evaluate_safety(
        _make_proc(name="steam.exe"), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    ).reason == "whitelisted"
    assert evaluate_safety(
        _make_proc(name="WindowsTerminal.exe"),
        self_pid=9999,
        safety_cfg=safety_cfg,
        activity_cfg=act_cfg,
    ).reason == "whitelisted"
    assert evaluate_safety(
        _make_proc(name="OpenConsole.exe"),
        self_pid=9999,
        safety_cfg=safety_cfg,
        activity_cfg=act_cfg,
    ).reason == "whitelisted"
    assert evaluate_safety(
        _make_proc(name="ShellExperienceHost.exe"),
        self_pid=9999,
        safety_cfg=safety_cfg,
        activity_cfg=act_cfg,
    ).reason == "whitelisted"

    eligible = evaluate_safety(
        _make_proc(), self_pid=9999, safety_cfg=safety_cfg, activity_cfg=act_cfg
    )
    assert eligible.eligible is True


def test_self_ancestor_shell_is_protected_without_protecting_editor() -> None:
    tracker = ActivityTracker(
        terminal_hosts=["powershell.exe", "WindowsTerminal.exe"],
        io_busy_bytes_per_sec=100_000.0,
        self_pid=502,
    )
    raw = [
        _RawProcEntry(100, 1, "explorer.exe", "", 100.0, 90.0, 0, True),
        _RawProcEntry(500, 100, "Code.exe", "", 300.0, 280.0, 0, True),
        _RawProcEntry(501, 500, "powershell.exe", "", 60.0, 50.0, 0, True),
        _RawProcEntry(502, 501, "memguard.exe", "", 40.0, 35.0, 0, True),
    ]
    frame = tracker.build_frame(
        now_mono=10.0, fg_pid=100, user_idle_sec=0.0, audio_pids=set(), raw_procs=raw
    )
    by_pid = {p.pid: p for p in frame.processes}
    assert by_pid[501].is_terminal_active is True
    assert by_pid[502].is_terminal_active is True
    assert by_pid[500].is_terminal_active is False


def test_activity_tracker_protects_terminal_with_child_command_and_ignores_conhost() -> None:
    tracker = ActivityTracker(
        terminal_hosts=["powershell.exe", "WindowsTerminal.exe"],
        io_busy_bytes_per_sec=100_000.0,
    )

    raw = [
        _RawProcEntry(100, 1, "explorer.exe", "", 100.0, 90.0, 0, True),
        # Idle shell that only has conhost.exe
        _RawProcEntry(200, 100, "powershell.exe", "", 50.0, 40.0, 0, True),
        _RawProcEntry(201, 200, "conhost.exe", "", 10.0, 8.0, 0, True),
        # Busy shell running pytest.exe
        _RawProcEntry(300, 100, "powershell.exe", "", 60.0, 50.0, 0, True),
        _RawProcEntry(301, 300, "pytest.exe", "", 120.0, 110.0, 0, True),
        # Background chrome tab
        _RawProcEntry(400, 100, "chrome.exe", "", 300.0, 280.0, 1000, True),
    ]

    frame1 = tracker.build_frame(
        now_mono=10.0, fg_pid=400, user_idle_sec=0.0, audio_pids=set(), raw_procs=raw
    )
    by_pid = {p.pid: p for p in frame1.processes}
    assert by_pid[200].is_terminal_active is False
    assert by_pid[300].is_terminal_active is True
    assert by_pid[301].is_terminal_active is True
    assert by_pid[400].is_foreground_tree is True

    # Switch focus away from chrome and check idle time accumulation
    frame2 = tracker.build_frame(
        now_mono=50.0, fg_pid=100, user_idle_sec=5.0, audio_pids=set(), raw_procs=raw
    )
    by_pid2 = {p.pid: p for p in frame2.processes}
    assert by_pid2[400].is_foreground_tree is False
    assert by_pid2[400].idle_seconds == 40.0
    assert by_pid2[301].idle_seconds == 0.0
