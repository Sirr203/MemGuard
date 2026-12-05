"""Repeatable benchmark scenarios and neutral URL list."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    """Metadata and default duration for a benchmark scenario."""

    code: str
    name: str
    description: str
    default_duration_sec: int


SCENARIO_B_URLS: tuple[str, ...] = (
    "https://docs.python.org/3/library/ctypes.html",
    "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Guide/Using_promises",
    "https://en.wikipedia.org/wiki/Virtual_memory",
    "https://en.wikipedia.org/wiki/Page_replacement_algorithm",
    "https://github.com/python/cpython",
    "https://github.com/microsoft/vscode",
    "https://react.dev/learn",
    "https://fastapi.tiangolo.com/",
    "https://docs.pydantic.dev/latest/",
    "https://www.sqlite.org/arch.html",
    "https://doc.rust-lang.org/book/ch04-01-what-is-ownership.html",
    "https://matplotlib.org/stable/gallery/index.html",
    "https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-setprocessinformation",
    "https://news.ycombinator.com/",
    "https://stackoverflow.com/questions/tagged/python",
)

SCENARIOS: dict[str, ScenarioSpec] = {
    "A": ScenarioSpec(
        code="A",
        name="idle_desktop",
        description="Idle desktop baseline with user apps closed or idle.",
        default_duration_sec=120,
    ),
    "B": ScenarioSpec(
        code="B",
        name="vscode_15tabs",
        description="VS Code open + Chromium browser with 15 scripted neutral tabs.",
        default_duration_sec=180,
    ),
    "C": ScenarioSpec(
        code="C",
        name="normal_use_10min",
        description="Scenario B workload + 10 minutes of realistic interactive use.",
        default_duration_sec=600,
    ),
}


def get_scenario(code: str) -> ScenarioSpec:
    """Resolve scenario code (case-insensitive A/B/C)."""
    normalized = code.strip().upper()
    if normalized not in SCENARIOS:
        valid = ", ".join(sorted(SCENARIOS))
        raise ValueError(f"Unknown scenario '{code}'. Expected one of: {valid}")
    return SCENARIOS[normalized]
