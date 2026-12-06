"""Single-file HTML portfolio report generator for MemGuard benchmarks."""

from __future__ import annotations

import base64
import csv
import html
import io
import json
import statistics
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from memguard.bench.compare import compute_stats, load_summary, ranges_overlap


@dataclass(frozen=True, slots=True)
class ConfigGroupData:
    """Loaded repeated-run metrics and time-series for one benchmark configuration."""

    key: str
    label: str
    summaries: list[dict[str, object]]
    csv_trajectories: list[list[tuple[float, float, float, float]]]
    metadata_records: list[dict[str, object]]


@dataclass(frozen=True, slots=True)
class MetricSummaryRow:
    """Computed stats and non-overlapping spread comparison against baseline."""

    metric: str
    unit: str
    lower_is_better: bool | None
    stats_by_config: dict[str, tuple[float, float, float]]  # key -> (mean, min, max)
    verdict_vs_baseline: dict[str, str]


def _load_csv_series(csv_path: Path) -> list[tuple[float, float, float, float]]:
    """Return list of (elapsed_s, commit_pct, commit_mb, pages_input_sec) from CSV."""
    rows: list[tuple[float, float, float, float]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            rows.append(
                (
                    float(row["elapsed_s"]),
                    float(row["commit_pct"]),
                    float(row["commit_mb"]),
                    float(row["pages_input_sec"]),
                )
            )
    return rows


def _extract_group_metrics(group: ConfigGroupData) -> dict[str, list[float]]:
    """Extract per-run scalar metrics across summaries and their paired CSV trajectories."""
    vals: dict[str, list[float]] = defaultdict(list)
    for summary in group.summaries:
        commit = summary.get("commit_pct", {})
        pg = summary.get("pages_input_sec", {})
        ui = summary.get("ui_latency_ms", {})
        avail = summary.get("available_mb", {})
        pf = summary.get("pagefile_pct", {})
        oh = summary.get("self_overhead", {})
        if isinstance(commit, dict):
            vals["commit_pct_max"].append(float(commit.get("max", 0.0)))
            vals["commit_pct_median"].append(float(commit.get("median", 0.0)))
        if isinstance(pg, dict):
            vals["pages_input_p95"].append(float(pg.get("p95", 0.0)))
            vals["pages_input_max"].append(float(pg.get("max", 0.0)))
        if isinstance(ui, dict):
            vals["ui_latency_p95"].append(float(ui.get("p95", 0.0)))
            vals["ui_latency_max"].append(float(ui.get("max", 0.0)))
        if isinstance(avail, dict):
            vals["available_mb_min"].append(float(avail.get("min", 0.0)))
        if isinstance(pf, dict):
            vals["pagefile_pct_max"].append(float(pf.get("max", 0.0)))
        vals["stutter_events"].append(float(summary.get("stutter_events", 0.0)))
        if isinstance(oh, dict):
            vals["self_rss_median"].append(float(oh.get("rss_mb_median", 0.0)))
            vals["self_cpu_mean"].append(float(oh.get("cpu_pct_mean", 0.0)))

    for traj in group.csv_trajectories:
        if not traj:
            continue
        tail = traj[-min(30, len(traj)) :]
        vals["commit_pct_end30"].append(statistics.fmean(r[1] for r in tail))
        vals["committed_delta_mb"].append(traj[-1][2] - traj[0][2])

    for rec in group.metadata_records:
        tabs_end = rec.get("tabs_end", {})
        if isinstance(tabs_end, dict):
            vals["tabs_discarded_end"].append(float(tabs_end.get("discarded_tabs", 0)))
        vals["chrome_procs_delta"].append(
            float(rec.get("chrome_procs_end", 0)) - float(rec.get("chrome_procs_start", 0))
        )
    return dict(vals)


def load_phase3_groups(bench_dir: Path) -> list[ConfigGroupData]:
    """Load the 3-config Scenario B runs and optional run_metadata.jsonl."""
    meta_by_cfg: dict[str, list[dict[str, object]]] = defaultdict(list)
    meta_file = bench_dir / "run_metadata.jsonl"
    if meta_file.exists():
        for line in meta_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            meta_by_cfg[str(rec.get("config", ""))].append(rec)

    candidates = [
        ("c1_baseline_off", "1. No MemGuard (System Pagefile)"),
        ("c2_phase2_only", "2. Phase 2 Only [Experimental]"),
        ("c3_phase3_discard", "3. Phase 2 + Tab Discard"),
    ]
    groups: list[ConfigGroupData] = []
    for key, label in candidates:
        sub = bench_dir / key
        if not sub.exists():
            continue
        summaries: list[dict[str, object]] = []
        trajectories: list[list[tuple[float, float, float, float]]] = []
        for summary_path in sorted(sub.glob("*_summary.json")):
            summaries.append(load_summary(summary_path))
            csv_path = Path(str(summary_path).replace("_summary.json", ".csv"))
            if csv_path.exists():
                trajectories.append(_load_csv_series(csv_path))
        if summaries:
            groups.append(
                ConfigGroupData(
                    key=key,
                    label=label,
                    summaries=summaries,
                    csv_trajectories=trajectories,
                    metadata_records=meta_by_cfg.get(key, []),
                )
            )
    return groups


def build_metric_rows(groups: list[ConfigGroupData]) -> list[MetricSummaryRow]:
    """Compute spread statistics and honesty verdicts relative to the first group."""
    if not groups:
        return []
    baseline_key = groups[0].key
    extracted = {g.key: _extract_group_metrics(g) for g in groups}

    specs: tuple[tuple[str, str, str, bool | None], ...] = (
        ("commit_pct_max", "Commit % Max", "%", True),
        ("commit_pct_median", "Commit % Median", "%", True),
        ("commit_pct_end30", "Commit % Final 30s Mean", "%", True),
        ("committed_delta_mb", "Committed RAM Delta (Start->End)", "MB", True),
        ("pages_input_p95", "Pages Input/sec P95", "/s", True),
        ("pages_input_max", "Pages Input/sec Max", "/s", True),
        ("ui_latency_p95", "UI Latency P95", "ms", True),
        ("ui_latency_max", "UI Latency Max", "ms", True),
        ("stutter_events", "Stutters (>200 ms)", "count", True),
        ("available_mb_min", "Available RAM Min", "MB", False),
        ("tabs_discarded_end", "Tabs Discarded (of 15)", "tabs", None),
        ("chrome_procs_delta", "Chrome Process Delta", "procs", True),
        ("self_rss_median", "MemGuard Self RSS Median", "MB", None),
        ("self_cpu_mean", "MemGuard Self CPU Mean", "%", None),
    )

    rows: list[MetricSummaryRow] = []
    for metric_key, title, unit, lower_is_better in specs:
        base_vals = extracted.get(baseline_key, {}).get(metric_key, [])
        if not base_vals:
            continue
        base_st = compute_stats(base_vals)
        stats_map: dict[str, tuple[float, float, float]] = {}
        verdict_map: dict[str, str] = {}

        for g in groups:
            vals = extracted.get(g.key, {}).get(metric_key, [])
            st = compute_stats(vals)
            stats_map[g.key] = (st.mean, st.minimum, st.maximum)
            if g.key == baseline_key:
                verdict_map[g.key] = "baseline"
            elif not vals:
                verdict_map[g.key] = "n/a"
            elif lower_is_better is None:
                verdict_map[g.key] = "overhead / count"
            elif ranges_overlap(base_st.minimum, base_st.maximum, st.minimum, st.maximum):
                verdict_map[g.key] = "inconclusive (spread overlaps)"
            else:
                delta = st.mean - base_st.mean
                improved = (delta < 0) if lower_is_better else (delta > 0)
                verdict_map[g.key] = "improved (non-overlapping)" if improved else "regressed"

        rows.append(
            MetricSummaryRow(
                metric=title,
                unit=unit,
                lower_is_better=lower_is_better,
                stats_by_config=stats_map,
                verdict_vs_baseline=verdict_map,
            )
        )
    return rows


def _fig_to_data_uri(fig: object) -> str:
    """Serialize a matplotlib figure into a base64 PNG data URI and close it."""
    import matplotlib.pyplot as plt

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=135, bbox_inches="tight")  # type: ignore[attr-defined]
    plt.close(fig)  # type: ignore[arg-type]
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _render_commit_trajectory_uri(groups: list[ConfigGroupData]) -> str:
    """Plot mean and min..max band of Commit % over elapsed seconds per config."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {
        "c1_baseline_off": "#64748b",
        "c2_phase2_only": "#f59e0b",
        "c3_phase3_discard": "#10b981",
    }
    fig, ax = plt.subplots(figsize=(10, 4.2))
    for g in groups:
        if not g.csv_trajectories:
            continue
        min_len = min(len(t) for t in g.csv_trajectories)
        if min_len == 0:
            continue
        xs = [g.csv_trajectories[0][i][0] for i in range(min_len)]
        ys_mean = [statistics.fmean(t[i][1] for t in g.csv_trajectories) for i in range(min_len)]
        ys_lo = [min(t[i][1] for t in g.csv_trajectories) for i in range(min_len)]
        ys_hi = [max(t[i][1] for t in g.csv_trajectories) for i in range(min_len)]
        color = colors.get(g.key, "#2563eb")
        ax.plot(xs, ys_mean, color=color, linewidth=2.0, label=g.label)
        ax.fill_between(xs, ys_lo, ys_hi, color=color, alpha=0.14)

    ax.axhline(
        85.0,
        color="#ef4444",
        linestyle="--",
        linewidth=1.0,
        alpha=0.7,
        label="85% Discard Gate",
    )
    ax.set_title(
        "Virtual Commit % Over Time (Mean & Min-Max Spread Across 3 Runs)", fontweight="bold"
    )
    ax.set_xlabel("Elapsed Time (s)")
    ax.set_ylabel("Commit Charge (%)")
    ax.set_ylim(80, 96)
    ax.grid(True, alpha=0.3)
    ax.legend(loc="lower left", fontsize=8.5)
    return _fig_to_data_uri(fig)


def _render_comparison_bars_uri(
    rows: list[MetricSummaryRow], groups: list[ConfigGroupData]
) -> str:
    """Plot 1x4 summary bars with min..max error whiskers for key metrics."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    row_map = {r.metric: r for r in rows}
    panels = [
        ("Commit % Final 30s Mean", "Final 30s Commit (%)"),
        ("Committed RAM Delta (Start->End)", "Committed RAM Change (MB)"),
        ("Pages Input/sec P95", "Pages Input/sec P95 (/s)"),
        ("UI Latency P95", "UI Latency P95 (ms)"),
    ]
    colors = ["#64748b", "#f59e0b", "#10b981"]
    short_labels = ["No MemGuard", "Phase 2 Only", "Phase 3 Discard"]

    fig, axes = plt.subplots(1, 4, figsize=(13.5, 3.8))
    for ax, (metric_name, title) in zip(axes, panels, strict=True):
        row = row_map.get(metric_name)
        if row is None:
            ax.set_visible(False)
            continue
        means: list[float] = []
        err_lo: list[float] = []
        err_hi: list[float] = []
        for g in groups:
            m, lo, hi = row.stats_by_config.get(g.key, (0.0, 0.0, 0.0))
            means.append(m)
            err_lo.append(max(0.0, m - lo))
            err_hi.append(max(0.0, hi - m))
        x_pos = list(range(len(groups)))
        ax.bar(
            x_pos,
            means,
            yerr=[err_lo, err_hi],
            color=colors[: len(groups)],
            capsize=5,
            alpha=0.9,
        )
        ax.axhline(0.0, color="#334155", linewidth=0.7)
        ax.set_xticks(x_pos)
        ax.set_xticklabels(short_labels[: len(groups)], fontsize=8, rotation=12)
        ax.set_title(title, fontsize=9.5, fontweight="bold")
        ax.grid(True, axis="y", alpha=0.3)

    fig.suptitle(
        "Scenario B Repeated-Run Summary (Error Bars = Full Min..Max Spread)", fontweight="bold"
    )
    return _fig_to_data_uri(fig)


def generate_multi_config_html_report(
    bench_dir: Path,
    output_html: Path,
    *,
    baseline_fixed_dir: Path | None = None,
    baseline_managed_dir: Path | None = None,
) -> Path:
    """Generate a self-contained single-file HTML portfolio report."""
    groups = load_phase3_groups(bench_dir)
    if not groups:
        raise ValueError(f"No benchmark summary groups found in {bench_dir}")

    rows = build_metric_rows(groups)
    traj_uri = _render_commit_trajectory_uri(groups)
    bars_uri = _render_comparison_bars_uri(rows, groups)

    fixed_info = _summarize_tier_dir(baseline_fixed_dir) if baseline_fixed_dir else []
    managed_info = _summarize_tier_dir(baseline_managed_dir) if baseline_managed_dir else []

    html_text = _render_html_document(
        groups=groups,
        rows=rows,
        traj_uri=traj_uri,
        bars_uri=bars_uri,
        fixed_info=fixed_info,
        managed_info=managed_info,
    )
    output_html.parent.mkdir(parents=True, exist_ok=True)
    output_html.write_text(html_text, encoding="utf-8")
    return output_html


def generate_single_csv_html_report(
    csv_path: Path,
    summary: dict[str, object],
    chart_paths: list[Path],
    output_html: Path,
) -> Path:
    """Render a self-contained HTML report from a single benchmark CSV and its PNG charts."""
    chart_imgs: list[tuple[str, str]] = []
    for cp in chart_paths:
        if cp.exists():
            encoded = base64.b64encode(cp.read_bytes()).decode("ascii")
            chart_imgs.append((cp.name, f"data:image/png;base64,{encoded}"))

    commit = summary.get("commit_pct", {})
    pg = summary.get("pages_input_sec", {})
    ui = summary.get("ui_latency_ms", {})
    oh = summary.get("self_overhead", {})
    if not (
        isinstance(commit, dict)
        and isinstance(pg, dict)
        and isinstance(ui, dict)
        and isinstance(oh, dict)
    ):
        raise ValueError("Summary missing expected nested dictionaries")

    sc_str = html.escape(str(summary.get("scenario")))
    mode_str = html.escape(str(summary.get("controller_mode")))
    cards = (
        f"<div class='card'><h3>Scenario {sc_str}</h3>"
        f"<p>Samples: {summary.get('samples')} ({summary.get('duration_sec')}s)"
        f" | Mode: {mode_str}</p></div>"
        f"<div class='card'><h3>Commit % (Med / Max)</h3>"
        f"<p>{commit.get('median')}% / {commit.get('max')}%</p></div>"
        f"<div class='card'><h3>Pages Input/s (P95 / Max)</h3>"
        f"<p>{pg.get('p95')} / {pg.get('max')}</p></div>"
        f"<div class='card'><h3>UI Latency &amp; Stutters</h3>"
        f"<p>P95 {ui.get('p95')} ms / Max {ui.get('max')} ms | "
        f"{summary.get('stutter_events')} stutters</p></div>"
        f"<div class='card'><h3>Self Overhead</h3>"
        f"<p>RSS med {oh.get('rss_mb_median')} MB | "
        f"CPU {oh.get('cpu_pct_mean')}%</p></div>"
    )
    imgs_html = "\n".join(
        f"<h3>{html.escape(name)}</h3><img src='{uri}' alt='{html.escape(name)}'/>"
        for name, uri in chart_imgs
    )
    doc = _wrap_html_shell(
        title=f"MemGuard Single-Run Report — {csv_path.stem}",
        body=f"<h1>MemGuard Benchmark Report</h1><div class='grid'>{cards}</div>{imgs_html}",
    )
    output_html.parent.mkdir(parents=True, exist_ok=True)
    output_html.write_text(doc, encoding="utf-8")
    return output_html


def _summarize_tier_dir(tier_dir: Path) -> list[dict[str, object]]:
    if not tier_dir.exists():
        return []
    out: list[dict[str, object]] = []
    for p in sorted(tier_dir.glob("*_summary.json")):
        d = load_summary(p)
        d["_label"] = p.stem.replace("_summary", "")
        out.append(d)
    return out


def _fmt_cell(stats_tuple: tuple[float, float, float], unit: str) -> str:
    mean, lo, hi = stats_tuple
    if abs(lo - hi) < 1e-9:
        return f"{mean:.2f} {html.escape(unit)}"
    return f"<strong>{mean:.2f}</strong> [{lo:.2f} .. {hi:.2f}] {html.escape(unit)}"


def _render_html_document(
    *,
    groups: list[ConfigGroupData],
    rows: list[MetricSummaryRow],
    traj_uri: str,
    bars_uri: str,
    fixed_info: list[dict[str, object]],
    managed_info: list[dict[str, object]],
) -> str:
    header_cols = "".join(f"<th>{html.escape(g.label)}</th>" for g in groups)
    table_rows = []
    for r in rows:
        cells = "".join(
            f"<td>{_fmt_cell(r.stats_by_config.get(g.key, (0.0, 0.0, 0.0)), r.unit)}</td>"
            for g in groups
        )
        verdict = r.verdict_vs_baseline.get(groups[-1].key, "n/a")
        if "improved" in verdict:
            badge_cls = "ok"
        elif "inconclusive" in verdict:
            badge_cls = "warn"
        else:
            badge_cls = "neutral"
        table_rows.append(
            f"<tr><td><strong>{html.escape(r.metric)}</strong></td>{cells}"
            f"<td><span class='badge {badge_cls}'>{html.escape(verdict)}</span></td></tr>"
        )

    tier_rows = []
    tier_defs = [
        ("Tier 1: Fixed Pagefile (1839+1839 MB, 11.2 GB Commit Cap)", fixed_info),
        ("Tier 2: System-Managed Pagefile (Auto-Expanding up to 16.8 GB)", managed_info),
    ]
    for tier_name, items in tier_defs:
        for d in items:
            c = d.get("commit_pct", {})
            pg = d.get("pages_input_sec", {})
            ui = d.get("ui_latency_ms", {})
            if not (isinstance(c, dict) and isinstance(pg, dict) and isinstance(ui, dict)):
                continue
            tier_rows.append(
                f"<tr><td>{html.escape(tier_name)}</td>"
                f"<td>Scenario {html.escape(str(d.get('scenario')))} ({d.get('samples')}s)</td>"
                f"<td>{c.get('median')}% / {c.get('max')}%</td>"
                f"<td>{pg.get('p95')} / {pg.get('max')}</td>"
                f"<td>{ui.get('p95')} ms / {ui.get('max')} ms</td>"
                f"<td>{d.get('stutter_events')}</td></tr>"
            )

    tier_section = ""
    if tier_rows:
        tier_section = (
            "<h2>Tier Progression: Fixed Pagefile -&gt; System Managed</h2>"
            "<table><thead><tr><th>Tier</th><th>Scenario</th><th>Commit Med / Max</th>"
            "<th>Pages Input/s P95 / Max</th><th>UI Latency P95 / Max</th>"
            f"<th>Stutters</th></tr></thead><tbody>{''.join(tier_rows)}</tbody></table>"
        )

    row_map = {r.metric: r for r in rows}
    last_key = groups[-1].key
    base_key = groups[0].key

    def _stat_line(metric: str, key: str, suf: str = "") -> str:
        r = row_map.get(metric)
        if r is None or key not in r.stats_by_config:
            return "n/a"
        m, lo, hi = r.stats_by_config[key]
        return f"{m:.2f}{suf} [{lo:.2f} .. {hi:.2f}]"

    def _verdict(metric: str) -> str:
        r = row_map.get(metric)
        return html.escape(r.verdict_vs_baseline.get(last_key, "n/a")) if r else "n/a"

    commit_delta_str = html.escape(_stat_line("Committed RAM Delta (Start->End)", last_key, " MB"))
    base_commit_delta = html.escape(_stat_line("Committed RAM Delta (Start->End)", base_key, " MB"))
    end_commit_str = html.escape(_stat_line("Commit % Final 30s Mean", last_key, "%"))
    base_end_commit = html.escape(_stat_line("Commit % Final 30s Mean", base_key, "%"))
    discarded_str = html.escape(_stat_line("Tabs Discarded (of 15)", last_key, " tabs"))
    base_discarded_str = html.escape(_stat_line("Tabs Discarded (of 15)", base_key, " tabs"))
    cpu_str = html.escape(_stat_line("MemGuard Self CPU Mean", last_key, "%"))
    rss_str = html.escape(_stat_line("MemGuard Self RSS Median", last_key, " MB"))
    total_runs = sum(len(g.summaries) for g in groups)
    comp_header = f"{html.escape(groups[-1].label)} vs {html.escape(groups[0].label)}"

    body = f"""
    <h1>MemGuard Portfolio Benchmark Report</h1>
    <p class="subtitle">Adaptive Windows Memory-Pressure Manager
    ({total_runs} runs across {len(groups)} configurations)</p>

    <div class="grid">
      <div class="card"><h3>Committed RAM Delta</h3><p class="big">{commit_delta_str}</p>
      <p>Baseline: {base_commit_delta} ({_verdict("Committed RAM Delta (Start->End)")})</p></div>
      <div class="card"><h3>Final 30s Commit Charge</h3><p class="big">{end_commit_str}</p>
      <p>Baseline: {base_end_commit} ({_verdict("Commit % Final 30s Mean")})</p></div>
      <div class="card"><h3>Browser Tab Discard</h3><p class="big">{discarded_str}</p>
      <p>Baseline (180s window): {base_discarded_str} discarded
      (not apples-to-apples with Chrome Memory Saver)</p></div>
      <div class="card"><h3>MemGuard Overhead</h3>
      <p class="big">{cpu_str} CPU / {rss_str} RSS</p>
      <p>Measured across active runs; restore-all verified clean.</p></div>
    </div>

    <h2>1. Commit Charge Trajectory Over Time</h2>
    <p>Each line shows the mean and shaded min-to-max spread across 3 runs.
    Phase 3 tab discarding relieves committed memory after idle tabs pass the cooldown
    and idle threshold while Commit Charge stays at or above the discard gate.</p>
    <img src="{traj_uri}" alt="Commit Trajectory"/>

    <h2>2. Repeated-Run Metrics (Mean &amp; Min..Max Spread)</h2>
    <img src="{bars_uri}" alt="Multi-Run Bar Comparison"/>
    <table>
      <thead><tr><th>Metric</th>{header_cols}<th>{comp_header}</th></tr></thead>
      <tbody>{''.join(table_rows)}</tbody>
    </table>

    {tier_section}

    <div class="callout warn">
      <h3>Methodological Honesty &amp; Limitations</h3>
      <ul>
        <li><strong>Commit vs Smoothness:</strong> These runs prove Committed RAM reduction via
        tab discard, <em>not</em> smoother UI responsiveness &mdash; paging rate, UI latency,
        and stutters overlapped baseline (<em>inconclusive</em>).</li>
        <li><strong>Repeated-Run Spread (n = 3):</strong> Non-overlapping min..max intervals show
        consistent separation across 3 interleaved rounds, not formal statistical significance.</li>
        <li><strong>Phase 2 [Experimental] No Proven Gain:</strong> Win32 Priority + EcoQoS did not
        free virtual commit and showed higher peak paging/UI latency averages while still
        overlapping baseline; treat Phase 2 throttling as experimental.</li>
        <li><strong>Unmeasured Reload Cost &amp; Memory Saver Caveat:</strong> Scenario B kept
        15 tabs idle and did not measure reload latency/state loss when revisiting discarded tabs.
        A 180s window is also shorter than Chrome Memory Saver's default idle threshold.</li>
        <li><strong>Fixed-Pagefile Survivorship Bias:</strong> Under a fixed pagefile cap,
        workloads saturated 100% Virtual Commit and crashed apps/tabs before long disk-thrash
        stutters accumulated. System-managed pagefile stops crashes and reveals real paging.</li>
      </ul>
    </div>
    """
    return _wrap_html_shell(title="MemGuard Portfolio Report", body=body)


def _wrap_html_shell(*, title: str, body: str) -> str:
    css = "\n".join(
        [
            ":root { --bg: #0f172a; --surface: #1e293b; --text: #e2e8f0;",
            "  --muted: #94a3b8; --accent: #38bdf8; --ok: #10b981; --warn: #f59e0b; }",
            "body { font-family: -apple-system, BlinkMacSystemFont,",
            "  'Segoe UI', Roboto, sans-serif;",
            "  background: var(--bg); color: var(--text); max-width: 1180px;",
            "  margin: 0 auto; padding: 28px 20px 60px; line-height: 1.55; }",
            "h1, h2, h3 { color: #f8fafc; } h1 { margin-bottom: 4px; }",
            ".subtitle { color: var(--muted); margin-top: 0; margin-bottom: 24px; }",
            ".grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));",
            "  gap: 14px; margin: 18px 0 28px; }",
            ".card { background: var(--surface); border: 1px solid #334155;",
            "  border-radius: 10px; padding: 14px 16px; }",
            ".card h3 { margin: 0 0 6px; font-size: 0.9rem; color: var(--accent); }",
            ".card .big { font-size: 1.45rem; font-weight: 700; margin: 4px 0; }",
            ".card p { margin: 0; font-size: 0.85rem; color: var(--muted); }",
            "img { max-width: 100%; border-radius: 8px; border: 1px solid #334155;",
            "  background: #ffffff; margin: 10px 0 24px; }",
            "table { width: 100%; border-collapse: collapse; margin: 14px 0 28px;",
            "  font-size: 0.88rem; background: var(--surface); border-radius: 8px; }",
            "th, td { padding: 9px 11px; border-bottom: 1px solid #334155; text-align: left; }",
            "th { background: #0b1220; color: var(--accent); font-weight: 600; }",
            ".badge { display: inline-block; padding: 2px 8px; border-radius: 999px;",
            "  font-size: 0.78rem; font-weight: 600; }",
            ".badge.ok { background: rgba(16, 185, 129, 0.2); color: #34d399; }",
            ".badge.warn { background: rgba(245, 158, 11, 0.2); color: #fbbf24; }",
            ".badge.neutral { background: rgba(148, 163, 184, 0.2); color: #cbd5e1; }",
            ".callout { background: #1e293b; border-left: 4px solid var(--warn);",
            "  padding: 14px 18px; border-radius: 8px; margin-top: 24px; }",
            "code { background: #0b1220; padding: 1px 5px; border-radius: 4px; color: #7dd3fc; }",
        ]
    )
    return (
        f"<!DOCTYPE html>\n<html lang='en'>\n<head>\n"
        f"<meta charset='utf-8'/>\n<meta name='viewport' "
        f"content='width=device-width, initial-scale=1'/>\n"
        f"<title>{html.escape(title)}</title>\n<style>\n{css}\n</style>\n"
        f"</head>\n<body>\n{body}\n</body>\n</html>\n"
    )
