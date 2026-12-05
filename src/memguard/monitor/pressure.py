"""Composite memory pressure score calculation (pure logic, OS-independent)."""

from __future__ import annotations

from dataclasses import dataclass

from memguard.config.schema import PressureConfig


def clamp_ramp(value: float, low: float, high: float, *, invert: bool = False) -> float:
    """Map ``value`` onto ``[0.0, 1.0]`` using a clamped linear ramp.

    When ``invert`` is True, values ``>= high`` map to ``0.0`` and values
    ``<= low`` map to ``1.0`` (useful for remaining-headroom metrics such as
    available RAM).
    """
    if high <= low:
        raise ValueError(f"high ({high}) must be greater than low ({low})")

    ratio = (value - low) / (high - low)
    clamped = max(0.0, min(1.0, ratio))
    return 1.0 - clamped if invert else clamped


@dataclass(frozen=True, slots=True)
class PressureBreakdown:
    """Transparent breakdown of the 0-100 composite pressure score."""

    raw_score: float
    ewma_score: float
    avail_component: float
    commit_component: float
    pages_in_component: float
    pagefile_component: float


class PressureScorer:
    """Compute a documented, EWMA-smoothed 0-100 memory pressure score."""

    def __init__(self, config: PressureConfig | None = None) -> None:
        self._config = config or PressureConfig()
        self._ewma: float | None = None

    def reset(self) -> None:
        """Clear the EWMA filter history."""
        self._ewma = None

    def score(
        self,
        *,
        avail_mb: float,
        commit_ratio: float,
        pages_input_sec: float,
        pagefile_pct: float,
        pages_output_sec: float = 0.0,
    ) -> PressureBreakdown:
        """Evaluate raw and EWMA-smoothed pressure scores in ``[0.0, 100.0]``."""
        t = self._config.thresholds
        w = self._config.weights

        avail_comp = clamp_ramp(avail_mb, t.available_mb_low, t.available_mb_high, invert=True)
        commit_comp = clamp_ramp(commit_ratio, t.commit_ratio_low, t.commit_ratio_high)
        pages_in_comp = clamp_ramp(pages_input_sec, t.pages_input_low, t.pages_input_high)

        pf_usage_comp = clamp_ramp(pagefile_pct, t.pagefile_pct_low, t.pagefile_pct_high)
        pages_out_comp = clamp_ramp(pages_output_sec, t.pages_output_low, t.pages_output_high)
        pagefile_comp = max(pf_usage_comp, pages_out_comp)

        weighted = (
            w.available_ram * avail_comp
            + w.commit_charge * commit_comp
            + w.pages_input * pages_in_comp
            + w.pagefile_swap * pagefile_comp
        )
        raw_score = max(0.0, min(100.0, weighted * 100.0))

        alpha = t.ewma_alpha
        if self._ewma is None:
            self._ewma = raw_score
        else:
            self._ewma = alpha * raw_score + (1.0 - alpha) * self._ewma

        return PressureBreakdown(
            raw_score=round(raw_score, 2),
            ewma_score=round(self._ewma, 2),
            avail_component=round(avail_comp, 4),
            commit_component=round(commit_comp, 4),
            pages_in_component=round(pages_in_comp, 4),
            pagefile_component=round(pagefile_comp, 4),
        )
