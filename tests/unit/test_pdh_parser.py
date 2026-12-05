"""Unit tests for PDH Process V2 instance name parsing."""

from __future__ import annotations

from memguard.monitor.pdh import parse_process_v2_instance


def test_parse_valid_process_v2_instances() -> None:
    assert parse_process_v2_instance("Code:10184") == ("Code", 10184)
    assert parse_process_v2_instance("Memory Compression:3192") == (
        "Memory Compression",
        3192,
    )
    assert parse_process_v2_instance("foo:bar:42") == ("foo:bar", 42)


def test_parse_ignores_pseudo_and_invalid_instances() -> None:
    assert parse_process_v2_instance("_Total:0") is None
    assert parse_process_v2_instance("Idle:0") is None
    assert parse_process_v2_instance("NoPidHere") is None
    assert parse_process_v2_instance("BadPid:abc") is None
    assert parse_process_v2_instance("ZeroPid:0") is None
