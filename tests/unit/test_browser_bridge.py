"""Unit tests for Phase 3 Native Messaging framing, tab filtering, and bridge policy."""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path

from memguard.activity.tracker import ActivityFrame
from memguard.actuators.ledger import ActionLedger
from memguard.browser_bridge.protocol import (
    TabInfo,
    encode_native_message,
    parse_tabs_report,
    read_native_message,
    write_native_message,
)
from memguard.config.schema import BrowserConfig, MemGuardConfig, PolicyConfig
from memguard.policy.engine import RulePolicyEngine
from memguard.policy.tabs import select_discard_candidates


def _tab(
    tab_id: int,
    *,
    idle_s: float = 300.0,
    now_ms: float = 1_000_000.0,
    scheme: str = "https",
    host: str = "example.com",
    pinned: bool = False,
    audible: bool = False,
    active: bool = False,
    discarded: bool = False,
    dirty: bool = False,
    protected_url: bool = False,
) -> TabInfo:
    return TabInfo(
        tab_id=tab_id,
        window_id=1,
        browser="chrome",
        client_id="c1",
        scheme=scheme,
        host=host,
        is_protected_url=protected_url,
        last_accessed_ms=int(now_ms - idle_s * 1000.0),
        audible=audible,
        pinned=pinned,
        active=active,
        discarded=discarded,
        has_unsaved_form=dirty,
    )


def test_native_messaging_length_prefix_roundtrip() -> None:
    buf = io.BytesIO()
    payload = {"type": "discard_tabs", "tabIds": [10, 20], "minIdleMs": 120000}
    write_native_message(buf, payload)
    buf.seek(0)
    decoded = read_native_message(buf)
    assert decoded == payload
    assert read_native_message(buf) is None
    assert len(encode_native_message(payload)) > 4


def test_parse_tabs_report() -> None:
    tabs = parse_tabs_report(
        {
            "type": "tabs_report",
            "browser": "coccoc",
            "tabs": [
                {
                    "id": 7,
                    "windowId": 2,
                    "scheme": "https",
                    "host": "chat.zalo.me",
                    "isProtectedUrl": False,
                    "lastAccessed": 500000,
                    "audible": False,
                    "pinned": True,
                    "active": False,
                    "discarded": False,
                    "hasUnsavedForm": True,
                }
            ],
        },
        client_id="cli1",
    )
    assert len(tabs) == 1
    assert tabs[0].browser == "coccoc"
    assert tabs[0].pinned is True
    assert tabs[0].has_unsaved_form is True
    assert tabs[0].client_id == "cli1"


def test_select_discard_candidates_respects_all_safety_guards() -> None:
    now_ms = 1_000_000.0
    cfg = BrowserConfig(
        tab_idle_sec=120.0,
        max_discards_per_tick=2,
        protected_domains=["zalo.me"],
    )
    tabs = [
        _tab(1, idle_s=600.0, now_ms=now_ms, pinned=True),
        _tab(2, idle_s=600.0, now_ms=now_ms, audible=True),
        _tab(3, idle_s=600.0, now_ms=now_ms, active=True),
        _tab(4, idle_s=600.0, now_ms=now_ms, discarded=True),
        _tab(5, idle_s=600.0, now_ms=now_ms, dirty=True),
        _tab(6, idle_s=600.0, now_ms=now_ms, scheme="chrome", host="settings", protected_url=True),
        _tab(7, idle_s=600.0, now_ms=now_ms, host="chat.zalo.me"),
        _tab(8, idle_s=60.0, now_ms=now_ms),  # recently used
        _tab(9, idle_s=200.0, now_ms=now_ms, host="docs.python.org"),
        _tab(10, idle_s=450.0, now_ms=now_ms, host="en.wikipedia.org"),
        _tab(11, idle_s=300.0, now_ms=now_ms, host="github.com"),
    ]
    selected = select_discard_candidates(tabs, cfg, now_ms=now_ms)
    # Only tabs 9, 10, 11 are eligible; sorted stalest first -> 10 (450s), 11 (300s)
    assert [t.tab_id for t in selected] == [10, 11]


class _FakeBridge:
    def __init__(self) -> None:
        self.requests: list[tuple[str, list[int], int]] = []

    def request_discard(
        self, client_id: str, tab_ids: list[int], *, min_idle_ms: int
    ) -> str | None:
        self.requests.append((client_id, tab_ids, min_idle_ms))
        return "req1"


def test_policy_step4_discards_with_cooldown_and_respects_disable_flag() -> None:
    now_ms = 1_000_000.0
    cfg = MemGuardConfig(
        policy=PolicyConfig(enter_dwell_sec=0.0, exit_dwell_sec=0.0),
        browser=BrowserConfig(
            enable_tab_discard=True, tab_idle_sec=120.0, discard_cooldown_sec=20.0
        ),
    )
    bridge = _FakeBridge()
    ledger = ActionLedger(dry_run=False)
    engine = RulePolicyEngine(cfg, self_pid=9999)
    frame = ActivityFrame(
        timestamp_mono=10.0,
        foreground_pid=100,
        user_idle_sec=0.0,
        audio_pids=frozenset(),
        processes=[],
    )
    tabs = [_tab(55, idle_s=250.0, now_ms=now_ms, host="react.dev")]

    # Disabled per-run -> no discard requested
    ev_off = engine.step(
        pressure_score=85.0,
        frame=frame,
        ledger=ledger,
        tabs=tabs,
        browser_bridge=bridge,
        now_epoch_ms=now_ms,
        enable_browser_discard=False,
    )
    assert not any(e.action == "browser_discard_tab" for e in ev_off)
    assert bridge.requests == []

    # Enabled -> discards tab 55 once, then respects 20s cooldown
    ev_on = engine.step(
        pressure_score=85.0,
        frame=frame,
        ledger=ledger,
        tabs=tabs,
        browser_bridge=bridge,
        now_epoch_ms=now_ms,
        enable_browser_discard=True,
    )
    assert len(bridge.requests) == 1
    assert bridge.requests[0] == ("c1", [55], 120000)
    assert any(e.action == "browser_discard_tab" and e.ok for e in ev_on)

    frame_soon = ActivityFrame(15.0, 100, 0.0, frozenset(), [])
    engine.step(
        pressure_score=85.0,
        frame=frame_soon,
        ledger=ledger,
        tabs=tabs,
        browser_bridge=bridge,
        now_epoch_ms=now_ms,
        enable_browser_discard=True,
    )
    assert len(bridge.requests) == 1


def test_policy_step4_triggers_at_elevated_only_when_commit_is_high() -> None:
    now_ms = 1_000_000.0
    cfg = MemGuardConfig(
        policy=PolicyConfig(enter_dwell_sec=0.0, exit_dwell_sec=0.0),
        browser=BrowserConfig(
            enable_tab_discard=True,
            tab_idle_sec=120.0,
            discard_cooldown_sec=20.0,
            discard_min_commit_pct=85.0,
        ),
    )
    bridge = _FakeBridge()
    ledger = ActionLedger(dry_run=False)
    engine = RulePolicyEngine(cfg, self_pid=9999)
    frame = ActivityFrame(10.0, 100, 0.0, frozenset(), [])
    tabs = [_tab(77, idle_s=250.0, now_ms=now_ms, host="github.com")]

    # ELEVATED (score=60) + commit_pct=75 (< 85) -> wait
    engine.step(
        pressure_score=60.0,
        frame=frame,
        ledger=ledger,
        commit_pct=75.0,
        tabs=tabs,
        browser_bridge=bridge,
        now_epoch_ms=now_ms,
    )
    assert bridge.requests == []

    # ELEVATED (score=60) + commit_pct=89 (>= 85) -> discard triggers
    ev = engine.step(
        pressure_score=60.0,
        frame=ActivityFrame(12.0, 100, 0.0, frozenset(), []),
        ledger=ledger,
        commit_pct=89.0,
        tabs=tabs,
        browser_bridge=bridge,
        now_epoch_ms=now_ms,
    )
    assert bridge.requests == [("c1", [77], 120000)]
    assert any(e.action == "browser_discard_tab" for e in ev)


def test_register_native_host_script_builders(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[2] / "scripts" / "register_native_host.py"
    spec = importlib.util.spec_from_file_location("register_native_host", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    manifest = mod.build_manifest(
        wrapper_bat_path=tmp_path / "host.bat", extension_ids=["a" * 32]
    )
    assert manifest["type"] == "stdio"
    assert manifest["allowed_origins"] == [f"chrome-extension://{'a' * 32}/"]
    cmds = mod.build_reg_commands(tmp_path / "m.json", ["chrome", "coccoc"])
    assert any("Google\\Chrome\\NativeMessagingHosts" in " ".join(c) for c in cmds)
    assert any("CocCoc\\Browser\\NativeMessagingHosts" in " ".join(c) for c in cmds)


def test_policy_step4_triggers_at_normal_when_commit_exceeds_85() -> None:
    now_ms = 1_000_000.0
    cfg = MemGuardConfig(
        policy=PolicyConfig(enter_dwell_sec=0.0, exit_dwell_sec=0.0),
        browser=BrowserConfig(
            enable_tab_discard=True,
            tab_idle_sec=120.0,
            discard_cooldown_sec=20.0,
            discard_min_commit_pct=85.0,
        ),
    )
    bridge = _FakeBridge()
    ledger = ActionLedger(dry_run=False)
    engine = RulePolicyEngine(cfg, self_pid=9999)
    frame = ActivityFrame(
        timestamp_mono=10.0,
        foreground_pid=100,
        user_idle_sec=0.0,
        audio_pids=frozenset(),
        processes=[],
    )
    tabs = [_tab(77, idle_s=240.0, now_ms=now_ms, host="docs.python.org")]

    ev_below = engine.step(
        pressure_score=43.0,
        frame=frame,
        ledger=ledger,
        commit_pct=84.0,
        tabs=tabs,
        browser_bridge=bridge,
        now_epoch_ms=now_ms,
    )
    assert not any(e.action == "browser_discard_tab" for e in ev_below)
    assert bridge.requests == []

    ev_above = engine.step(
        pressure_score=43.0,
        frame=frame,
        ledger=ledger,
        commit_pct=92.5,
        tabs=tabs,
        browser_bridge=bridge,
        now_epoch_ms=now_ms,
    )
    discard_events = [e for e in ev_above if e.action == "browser_discard_tab"]
    assert len(discard_events) == 1
    assert discard_events[0].level == "NORMAL"
    assert discard_events[0].pid == 77
    assert bridge.requests == [("c1", [77], 120000)]
