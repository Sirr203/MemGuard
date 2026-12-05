"""Pure-logic browser tab discard candidate selection and safety filters."""

from __future__ import annotations

from memguard.browser_bridge.protocol import TabInfo
from memguard.config.schema import BrowserConfig


def _is_protected_domain(host: str, protected_domains: set[str]) -> bool:
    if not host or not protected_domains:
        return False
    host_l = host.lower()
    return any(host_l == dom or host_l.endswith("." + dom) for dom in protected_domains)


def select_discard_candidates(
    tabs: list[TabInfo],
    browser_cfg: BrowserConfig,
    *,
    now_ms: float,
) -> list[TabInfo]:
    """Return eligible idle background tabs ordered from stalest to freshest."""
    protected_schemes = {s.lower().rstrip(":") for s in browser_cfg.protected_url_schemes}
    protected_domains = {d.lower().lstrip(".") for d in browser_cfg.protected_domains}

    eligible: list[tuple[float, TabInfo]] = []
    for tab in tabs:
        if (
            tab.active
            or tab.pinned
            or tab.audible
            or tab.discarded
            or tab.has_unsaved_form
            or tab.is_protected_url
        ):
            continue
        if tab.scheme.lower().rstrip(":") in protected_schemes:
            continue
        if _is_protected_domain(tab.host, protected_domains):
            continue

        idle_s = tab.idle_seconds(now_ms)
        if idle_s < browser_cfg.tab_idle_sec:
            continue
        eligible.append((idle_s, tab))

    eligible.sort(key=lambda pair: pair[0], reverse=True)
    return [tab for _, tab in eligible[: browser_cfg.max_discards_per_tick]]
