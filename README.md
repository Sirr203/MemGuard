# MemGuard

Adaptive, reversible Windows memory-pressure manager built for **8 GB RAM laptops** running Chromium browsers, IDEs, and messaging workloads.

[![CI](https://github.com/TEN_BAN/TEN_REPO/actions/workflows/ci.yml/badge.svg)](https://github.com/Sirr203/MemGuard/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

> **Empirical Reality Check:** Switching Windows virtual memory from a small **fixed pagefile** to **System Managed** eliminated OOM crashes (`CommitLimit` grew dynamically from `11,227 MB` to `16,803 MB`). In our controlled 180s idle-tab benchmark, adding MemGuard's MV3 tab-discard extension cut committed browser memory by **981 MB (`[921..1,014] MB`)** and lowered end-of-run virtual commit from **92.09% (`[91.21..92.56]%`)** to **85.58% (`[84.98..86.08]%`)**. **However, this only proves Commit reduction — paging rate, UI latency, and stutter counts stayed within run-to-run variance (`inconclusive`), so improved perceived smoothness is not yet proven.**

---

## 1. The Problem & Root-Cause Finding

On 8 GB Windows 11 laptops (`7,549.30 MB` OS-visible RAM after integrated GPU reservation), multi-tab Chromium sessions + VS Code regularly cause browser tab crashes or UI freezes. Telemetry collected across system configurations revealed two distinct bottlenecks:

1. **Virtual Commit Exhaustion (OOM crashes):** When the pagefile was manually pinned (`1839 + 1839 MB`, `CommitLimit = 11,227 MB`), Scenario B hit **`100.00%` virtual commit**. Because earlier real-world sessions hit `CommitLimit` and crashed before prolonged paging stutters could accumulate, the fixed-pagefile baseline suffers from **survivorship bias**.
2. **Pagefile Expansion vs. Disk Thrash:** Switching Windows back to **System Managed Pagefile** allowed `CommitLimit` to grow dynamically up to **`16,802.59 MB`**, stopping OOM crashes. However, memory overcommit still drove heavy hard page faults under sustained load (Scenario C 10-min baseline: `Pages Input/sec P95 = 14,285.2/s`, `UI Latency Max = 491.51 ms`, `6` stutter events > 200 ms).

Win32 process priority/EcoQoS throttling (**Phase 2, experimental**) did not reduce committed virtual memory (`-100 MB` vs `-19 MB`, overlapping) and showed higher peak paging/latency variance. Only unloading inactive renderer heaps via MV3 `chrome.tabs.discard` (**Phase 3**) reliably freed committed virtual memory.

---

## 2. Architecture

MemGuard pairs a lightweight Windows telemetry and policy controller (`<= 48.22 MB` max RSS, `~0.48%` mean CPU) with a Chromium Manifest V3 extension over a local **Named Pipe** Native Messaging bridge (**zero TCP/UDP network ports opened**).

```mermaid
flowchart TB
    subgraph Telemetry["Windows Telemetry (1 Hz)"]
        MEM["GlobalMemoryStatusEx &<br/>GetPerformanceInfo"]
        PDH["PDH Counters<br/>Pages In/Out, Pagefile %, Process V2"]
        RESP["UI Responsiveness<br/>Schedule Jitter + Hidden HWND Ping"]
    end

    subgraph Activity["Safety & Activity Classification"]
        FG["GetForegroundWindow<br/>(+ Process Tree)"]
        AUD["WASAPI IAudioSessionControl2<br/>Active Audio Streams"]
        IDLE["GetLastInputInfo &<br/>Toolhelp32 Ancestors/Terminals"]
    end

    subgraph Core["Hysteresis Engine & Safety Gate"]
        PRESS["EWMA Pressure Score (0-100)<br/>NORMAL / ELEVATED / HIGH / CRITICAL"]
        POL["RulePolicyEngine<br/>Step 1-3 OS (Exp.) + Step 4 Tab Discard"]
        LEDGER["ActionLedger + active_state.json<br/>Idempotent Restore on Exit/Crash"]
    end

    subgraph Actuators["Reversible Actuators"]
        OS["Win32 Actuators<br/>MemPriority / EcoQoS / EmptyWS"]
        PIPE["Named Pipe Server<br/>memguard_bridge_user (No Network)"]
        HOST["Native Messaging Host<br/>Chrome / Edge / Coc Coc"]
        EXT["MV3 Extension<br/>chrome.tabs.discard + Unsaved Form Guard"]
    end

    MEM --> PRESS
    PDH --> PRESS
    RESP --> POL
    FG --> POL
    AUD --> POL
    IDLE --> POL
    PRESS --> POL
    POL --> LEDGER
    LEDGER --> OS
    POL --> PIPE
    PIPE <-->|"Stdio <-> Named Pipe"| HOST
    HOST <-->|"chrome.runtime.connectNative"| EXT
```

---

## 3. Safety & Recovery Model

MemGuard is designed around **strictly reversible** actions and conservative protection rules:

- **Hard-protected whitelist:** Kernel/system (`System`, `Registry`, `Memory Compression`), security (`MsMpEng.exe`, `SecurityHealthService.exe`), shell/compositor (`dwm.exe`, `explorer.exe`, `svchost.exe`), audio (`audiodg.exe`), terminal hosts (`WindowsTerminal.exe`, `OpenConsole.exe`, `powershell.exe`, `pwsh.exe`, `cmd.exe`), plus user-configured tools (`agy.exe`, `steam.exe`).
- **Dynamic context protection:** Never touches the foreground window or its process tree, active WASAPI audio sessions, terminal shells hosting running commands, or MemGuard's own ancestor process tree.
- **Selective app policies:** Realtime chat (`Zalo.exe`, `ZaloCall.exe`) allows only `MemoryPriority` lowering (no `EcoQoS` CPU throttling); `Code.exe` gets a `150 s` idle grace period; tiny processes (`< 40 MB` working set) are skipped.
- **Process suspend disabled:** `NtSuspendProcess` is disabled by default (`enable_process_suspend = false`).
- **MV3 tab-discard guards:** Never discards `active`, `pinned`, `audible`, `discarded`, internal browser URLs (`chrome://`, `edge://`, `coccoc://`, `devtools://`), recently accessed tabs (`< 120 s`), or pages with dirty form / `contenteditable` inputs (`extension/content_guard.js`). Only scheme, host, timestamps, and boolean flags cross the pipe—no URL paths, queries, or page titles are sent or stored.
- **Crash-safe restore:** Every OS change is persisted in `active_state.json` before execution and cleanly reverted on exit (`Ctrl+C`), startup, or `memguard restore-all --verify`.

---

## 4. Benchmark Methodology & Honest Results

### Test Environment & Protocol
- **Host:** Windows 11 Build 26300, AMD Ryzen 5 4500U, `7,549.30 MB` OS-visible RAM, **System-Managed Pagefile**.
- **Workload (Scenario B):** Chromium (`chrome.exe`) launched with 15 neutral reference tabs (`35 s` warm-up, then `180 s` capture at `1 Hz`).
- **Configs compared (3 interleaved rounds each = 9 runs):**
  1. `c1_baseline_off`: No MemGuard controller (`--mode off`), Chrome default behavior.
  2. `c2_phase2_only`: MemGuard Phase 2 only — Win32 `MemoryPriority` + `EcoQoS` (`--no-browser-discard`, **experimental**).
  3. `c3_phase3_discard`: MemGuard Phase 2 + Phase 3 MV3 `chrome.tabs.discard`.
- **Repeated-run reporting rule:** With `n = 3` rounds per config, non-overlapping `min..max` spreads indicate repeatable separation in this small sample, **not** formal statistical significance. All metrics whose `[min..max]` ranges overlap baseline are labeled **`inconclusive (spread overlaps)`**.

### Scenario B Results (3 Repeated Runs per Config, Mean `[Min..Max]`)

| Metric | `1. No MemGuard (c1)` | `2. Phase 2 Only [Exp.] (c2)` | `3. Phase 2 + Tab Discard (c3)` | Verdict (`c3` vs `c1`) |
|---|---:|---:|---:|---|
| **Commit % Max** | `93.38%` `[91.75..94.39]` | `91.43%` `[89.78..93.25]` | `92.74%` `[92.23..93.16]` | inconclusive (peak occurs pre-discard) |
| **Commit % Median** | `91.99%` `[90.61..92.77]` | `89.91%` `[88.23..91.75]` | **`89.65%` `[89.28..89.91]`** | **non-overlapping lower (-2.35 pp)** |
| **Commit % Final 30s Mean** | `92.09%` `[91.21..92.56]` | `89.56%` `[88.26..91.40]` | **`85.58%` `[84.98..86.08]`** | **non-overlapping lower (-6.51 pp)** |
| **Committed RAM Delta (Start->End)** | `-19 MB` `[-230..+189]` | `-100 MB` `[-301..+4]` | **`-981 MB` `[-1,014..-921]`** | **non-overlapping reduction (-6.81%)** |
| **Pages Input/sec P95** | `2,311.2/s` `[1,063.9..3,054.5]` | `2,105.7/s` `[1,622.7..2,388.9]` | `2,359.6/s` `[1,166.0..4,000.3]` | inconclusive (spread overlaps) |
| **Pages Input/sec Max** | `10,283.4/s` `[7,625.5..13,234.8]` | `15,669.6/s` `[9,101.6..22,437.4]` | `12,628.3/s` `[6,424.1..18,782.2]` | inconclusive (c2 peak higher, overlaps) |
| **UI Latency P95** | `23.89 ms` `[22.35..25.38]` | `24.47 ms` `[15.34..31.02]` | `22.87 ms` `[21.44..25.23]` | inconclusive (spread overlaps) |
| **UI Latency Max** | `73.92 ms` `[36.87..112.15]` | `100.96 ms` `[48.52..145.26]` | `55.87 ms` `[38.12..84.22]` | inconclusive (c2 peak higher, overlaps) |
| **Stutter Events (>200 ms)** | `0` `[0..0]` | `0` `[0..0]` | `0` `[0..0]` | identical (`0` app crashes) |
| **Tabs Discarded (of 15 in 180s)** | `0.0` `[0..0]` *(see caveat)* | `0.0` `[0..0]` *(see caveat)* | **`10.67` `[10..11]`** | `180s` < Chrome's default idle threshold |
| **Chrome Process Count (Start->End)** | `43 -> 42.7` | `42.7 -> 42.3` | **`42 -> 31.3`** | `10–11` renderer processes shut down |
| **MemGuard Self RSS (Med / Peak)** | `39.58 MB` / `43.89 MB` | `37.97 MB` / `47.77 MB` | `39.83 MB` / `48.22 MB` | `< 50 MB` budget met |
| **MemGuard Self CPU Mean** | `0.163%` `[0.159..0.165]` | `0.489%` `[0.451..0.515]` | `0.481%` `[0.468..0.493]` | `~0.5%` (`< 1%` budget met) |

Sanitized sample CSVs, decision logs, charts, and the single-file interactive HTML report (`memguard report`) are stored in [`samples/`](samples/).

---

## 5. Limitations & What Did Not Work

1. **Commit reduction proven; smoother UX is NOT yet proven:** Although Phase 3 freed `~981 MB` of committed memory and lowered end-of-run Commit from `92.09%` to `85.58%`, paging (`Pages Input/sec`), `UI Latency`, and stutter counts overlapped baseline (`inconclusive`). Our measurements do not prove lower UI latency or fewer hitches during this workload.
2. **Favorable idle test & unmeasured tab-reload cost:** Scenario B kept all 15 tabs idle, creating ideal conditions for aggressive discarding. Real browsing involves frequent tab switching, and **we did not measure the reload penalty when revisiting a discarded tab** (network/CPU burst to reload the page, latency spike on switch, and potential loss of complex in-memory web-app state beyond basic `<input>`/`<textarea>`/`contenteditable` guards).
3. **Chrome Memory Saver comparison caveat (not apples-to-apples):** Chrome's built-in Memory Saver recorded `0/15` discards in `c1`/`c2` only because our `180 s` benchmark window was shorter than Chrome's default idle threshold (whereas MemGuard was configured with `tab_idle_sec = 120 s`). A fair comparison requires either setting Chrome Memory Saver to its most aggressive tier or running longer multi-hour sessions.
4. **Phase 2 (Win32 Priority + EcoQoS) marked Experimental — no proven benefit & potential adverse signal:** Beyond failing to free committed RAM (`-100 MB` vs `-19 MB`), `c2_phase2_only` exhibited higher mean `Pages Input/sec Max` (`15,669.6/s` `[9,101.6..22,437.4]` vs `10,283.4/s` `[7,625.5..13,234.8]`) and higher mean `UI Latency Max` (`100.96 ms` `[48.52..145.26]` vs `73.92 ms` `[36.87..112.15]`). Even though the spreads overlap (`inconclusive`), there is no positive evidence for Phase 2 and a possible adverse effect on paging/latency spikes, so Phase 2 remains experimental.
5. **Sample size (`n = 3` rounds):** Non-overlapping `min..max` ranges across 3 runs indicate consistent behavior within this small repeated sample, not formal statistical significance.
6. **`psutil.process_iter()` CPU bottleneck & Step 4 `NORMAL` gate fix:** Replacing `psutil.process_iter()` (`~702 ms/tick`, `~5.7%` CPU) with Windows 11 PDH `\Process V2(*)` (`~3.5 ms/tick`) + Toolhelp32 (`~8 ms/tick`) kept self-overhead around `0.48%` CPU. Allowing `commit_pct >= 85%` to evaluate Step 4 even when low paging pulled EWMA `pressure_score` down to `NORMAL` fixed the initial no-discard failure.
7. **Fixed-pagefile survivorship bias:** Under the legacy fixed pagefile (`11,227 MB` cap), workloads crashed at `100.00%` Commit before sustained paging could be recorded; latency/thrash comparisons are only valid under System-Managed virtual memory.

---

## 6. Installation & Usage

```powershell
# 1. Create venv & install package
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[bench,dev]"

# 2. Verify telemetry & recovery before running
memguard monitor --interval 1.0
memguard restore-all --verify

# 3. Safe dry-run vs active adaptive control
memguard run --dry-run
memguard run --active

# 4. Generate single-file HTML portfolio report + charts
memguard report
```

- **Browser Extension Setup (Phase 3):** [docs/extension_install.md](docs/extension_install.md)
- **Windows Auto-Start (`launch_memguard.bat` + Task Scheduler):** [docs/startup_guide.md](docs/startup_guide.md)

---

## 7. Testing

```powershell
# Pure-logic unit tests (runs in CI on both Ubuntu and Windows)
pytest tests/unit -v

# Full suite including live Windows integration smoke tests (outside restricted sandbox)
pytest -v

# Linter
ruff check src tests scripts
```

Licensed under the [MIT License](LICENSE).
