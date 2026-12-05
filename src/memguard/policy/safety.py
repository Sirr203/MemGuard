"""Hard safety exclusion rules protecting OS, foreground, audio, I/O, and active shells."""

from __future__ import annotations

from dataclasses import dataclass

from memguard.activity.tracker import ProcessActivity
from memguard.config.schema import ActivityConfig, SafetyConfig

_PROTECTED_PATH_SEGMENTS = (
    "\\windows\\system32\\",
    "\\windows\\syswow64\\",
    "\\windows\\winsxs\\",
    "\\windows defender\\",
)


@dataclass(frozen=True, slots=True)
class SafetyVerdict:
    """Result of evaluating whether MemGuard may touch a process."""

    eligible: bool
    reason: str


def evaluate_safety(
    proc: ProcessActivity,
    *,
    self_pid: int,
    safety_cfg: SafetyConfig,
    activity_cfg: ActivityConfig,
) -> SafetyVerdict:
    """Return ``SafetyVerdict(True, 'eligible')`` only when all safety gates pass."""
    if proc.pid <= 4 or proc.pid == self_pid:
        return SafetyVerdict(False, "kernel_or_self")

    if not proc.accessible:
        return SafetyVerdict(False, "access_denied")

    whitelist_lower = {item.lower() for item in safety_cfg.whitelist}
    if proc.name.lower() in whitelist_lower:
        return SafetyVerdict(False, "whitelisted")

    exe_lower = proc.exe_path.lower()
    if exe_lower and any(seg in exe_lower for seg in _PROTECTED_PATH_SEGMENTS):
        return SafetyVerdict(False, "windows_core_or_av")

    if proc.is_foreground_tree:
        return SafetyVerdict(False, "foreground_tree")

    if proc.is_audio_active:
        return SafetyVerdict(False, "active_audio")

    if proc.io_bytes_per_sec >= activity_cfg.io_busy_bytes_per_sec:
        return SafetyVerdict(False, "active_io")

    if proc.is_terminal_active:
        return SafetyVerdict(False, "active_terminal_command")

    return SafetyVerdict(True, "eligible")
