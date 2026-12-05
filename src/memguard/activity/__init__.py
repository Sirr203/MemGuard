"""Process activity, foreground, idle, audio, and tree-protection tracking."""

from memguard.activity.audio import get_active_audio_pids
from memguard.activity.foreground import get_foreground_pid
from memguard.activity.idle import get_user_idle_seconds
from memguard.activity.tracker import (
    ActivityFrame,
    ActivityTracker,
    ProcessActivity,
    expand_ancestors,
    expand_descendants,
    find_active_terminal_trees,
)

__all__ = [
    "ActivityFrame",
    "ActivityTracker",
    "ProcessActivity",
    "expand_ancestors",
    "expand_descendants",
    "find_active_terminal_trees",
    "get_active_audio_pids",
    "get_foreground_pid",
    "get_user_idle_seconds",
]
