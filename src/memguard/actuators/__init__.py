"""Win32 actuators and reversible action ledger."""

from memguard.actuators.base import ActionResult, ActuatorBackend, AppliedProcessState
from memguard.actuators.eco_qos import get_power_throttling, set_eco_qos, set_power_throttling
from memguard.actuators.ledger import ActionLedger, Win32ActuatorBackend
from memguard.actuators.memory_priority import (
    MEMORY_PRIORITY_LOW,
    MEMORY_PRIORITY_NORMAL,
    MEMORY_PRIORITY_VERY_LOW,
    get_memory_priority,
    set_memory_priority,
)
from memguard.actuators.suspend import resume_process, suspend_process
from memguard.actuators.working_set import trim_working_set

__all__ = [
    "ActionLedger",
    "ActionResult",
    "ActuatorBackend",
    "AppliedProcessState",
    "MEMORY_PRIORITY_LOW",
    "MEMORY_PRIORITY_NORMAL",
    "MEMORY_PRIORITY_VERY_LOW",
    "Win32ActuatorBackend",
    "get_memory_priority",
    "get_power_throttling",
    "resume_process",
    "set_eco_qos",
    "set_memory_priority",
    "set_power_throttling",
    "suspend_process",
    "trim_working_set",
]
