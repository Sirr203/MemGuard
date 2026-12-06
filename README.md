# MemGuard

Adaptive, reversible Windows memory-pressure manager built for **8 GB RAM laptops** running Chromium browsers, IDEs, and messaging workloads.

[![CI](.github/workflows/ci.yml)](#-testing) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

> **Empirical Reality Check:** Switching Windows virtual memory from a small **fixed pagefile** to **System Managed** eliminated OOM crashes (`CommitLimit` grew dynamically from `11,227 MB` to `16,803 MB`), while adaptive Win32 throttling + an MV3 browser extension cut committed browser memory by **981 MB (`[921..1,014] MB`)** and brought end-of-run virtual commit down from **92.09% (`[91.21..92.56]%`)** to **85.58% (`[84.98..86.08]%`)** inside a 3.5-minute workload where Chrome's built-in Memory Saver discarded **0/15** tabs.

---

## 1. The Problem & Root-Cause Finding

On 8 GB Windows 11 laptops (~7,549 MB OS-visible RAM after integrated GPU reservation), multi-tab Chromium sessions + VS Code regularly cause browser tab crashes or UI freezes. Telemetry collected across 3 system tiers showed two distinct bottlenecks:

1. **Virtual Commit Exhaustion (OOM crashes):** When the pagefile was manually pinned (`1839 + 1839 MB`, `CommitLimit = 11,227 MB`), Scenario B immediately hit **`100.00%` virtual commit**. Because earlier real workloads hit `CommitLimit` and crashed before prolonged paging stutters could be logged, the fixed-pagefile baseline suffers from **survivorship bias**.
2. **Pagefile Expansion vs. Disk Thrash:** Switching Windows back to **System Managed Pagefile** allowed `CommitLimit` to grow dynamically up to **`16,802.59 MB`**, stopping OOM crashes completely. However, memory overcommit still forced heavy hard page faults during sustained multitasking (Scenario C 10-min baseline: `Pages Input/sec P95 = 14,285.2/s`, `UI Latency Max = 491.51 ms`, `6` stutter events > 200 ms).

Win32 process priority/EcoQoS hints (`MemoryPriority=2`, `PROCESS_MODE_BACKGROUND_BEGIN`) can protect foreground responsiveness and constrain idle background CPU, **but only freeing committed renderer address space (discards tabs) actually lowers Virtual Commit %**.

---

## 2. Architecture

MemGuard pairs a low-overhead Windows telemetry + policy engine (`< 50 MB` RSS, `< 0.5%` CPU) with a Chrome/Edge/Cốc Cốc Manifest V3 extension over a local **Named Pipe** Native Messaging bridge (**zero TCP/UDP ports opened**).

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
        POL["RulePolicyEngine<br/>Step 1-3 OS + Step 4 Tab Discard"]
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

MemGuard is designed around **strictly reversible** operations and explicit protection lists:

- **Hard-protected whitelist:** Kernel/system (`System`, `Registry`, `Memory Compression`), security (`MsMpEng.exe`, `SecurityHealthService.exe`), shell/compositor (`dwm.exe`, `explorer.exe`, `svchost.exe`), audio (`audiodg.exe`), terminal hosts (`WindowsTerminal.exe`, `OpenConsole.exe`, `powershell.exe`, `pwsh.exe`, `cmd.exe`), plus user-configured tools (`agy.exe`, `steam.exe`).
- **Dynamic context protection:** Never touches the foreground window or its process tree, active WASAPI audio sessions, terminal shells hosting running commands, or MemGuard's own ancestor process tree.
- **Selective app policies:** Realtime chat (`Zalo.exe`, `ZaloCall.exe`) allows only `MemoryPriority` lowering (no `EcoQoS` CPU throttling); `Code.exe` receives a `150 s` idle grace period; tiny processes (`< 40 MB` working set) are skipped.
- **Process suspend disabled:** `NtSuspendProcess` is disabled by default (`enable_process_suspend = false`).
- **MV3 tab-discard guards:** Never discards `active`, `pinned`, `audible`, `discarded`, internal browser URLs (`chrome://`, `edge://`, `coccoc://`, `devtools://`), recently accessed tabs (`< 120 s`), or pages with dirty form / `contenteditable` inputs (`extension/content_guard.js`). Only scheme/host/flags cross the pipe—no URL paths, queries, or page titles are sent or stored.
- **Crash-safe restore:** Every OS change is recorded in `active_state.json` before returning cleanly on exit (`Ctrl+C`), startup, or `memguard restore-all --verify`.

---

## 4. Benchmark Methodology & Honest Results

### Test Environment & Protocol
- **Host:** Windows 11 Build 26300, AMD Ryzen 5 4500U, `7,549.30 MB` OS-visible RAM, **System-Managed Pagefile**.
- **Workload (Scenario B):** Chromium (`chrome.exe`) launched with 15 neutral documentation/reference tabs (`35 s` warm-up, then `180 s` benchmark capture at `1 Hz`).
- **Configs compared (3 interleaved rounds each = 9 runs):**
  1. `c1_baseline_off`: No MemGuard controller (`--mode off`), Chrome default behavior (built-in Memory Saver unchanged).
  2. `c2_phase2_only`: MemGuard active with Win32 `MemoryPriority` + `EcoQoS` (`--no-browser-discard`).
  3. `c3_phase3_discard`: Full MemGuard active (Phase 2 OS throttling + Phase 3 MV3 `chrome.tabs.discard`).
- **Statistical discipline:** Report **mean and `[min..max]` spread** across all 3 rounds. Any metric whose `[min..max]` intervals intersect baseline is explicitly labeled **`inconclusive (spread overlaps)`**.

### Scenario B Repeated-Run Results (`n = 3` per config)

| Metric | `1. No MemGuard` (mean `[min..max]`) | `2. Phase 2 Only` (mean `[min..max]`) | `3. Phase 2 + Tab Discard` (mean `[min..max]`) | Phase 3 vs Baseline |
|---|---:|---:|---:|---|
| **Commit % Max** | `93.38%` `[91.75..94.39]` | `91.43%` `[89.78..93.25]` | `92.74%` `[92.23..93.16]` | inconclusive (spread overlaps) |
| **Commit % Median** | `91.99%` `[90.61..92.77]` | `89.91%` `[88.23..91.75]` | **`89.65%` `[89.28..89.91]`** | **improved (non-overlapping, -2.35 pp)** |
| **Commit % Final 30s Mean** | `92.09%` `[91.21..92.56]` | `89.56%` `[88.26..91.40]` | **`85.58%` `[84.98..86.08]`** | **improved (non-overlapping, -6.51 pp)** |
| **Committed RAM Delta (Start->End)** | `-19 MB` `[-230..+189]` | `-100 MB` `[-301..+4]` | **`-981 MB` `[-1,014..-921]`** | **improved (non-overlapping, -6.81%)** |
| **Pages Input/sec P95** | `2,311.2/s` `[1,063.9..3,054.5]` | `2,105.7/s` `[1,622.7..2,388.9]` | `2,359.6/s` `[1,166.0..4,000.3]` | inconclusive (spread overlaps) |
| **Pages Input/sec Max** | `10,283.4/s` `[7,625.5..13,234.8]` | `15,669.6/s` `[9,101.6..22,437.4]` | `12,628.3/s` `[6,424.1..18,782.2]` | inconclusive (spread overlaps) |
| **UI Latency P95** | `23.89 ms` `[22.35..25.38]` | `24.47 ms` `[15.34..31.02]` | `22.87 ms` `[21.44..25.23]` | inconclusive (spread overlaps) |
| **UI Latency Max** | `73.92 ms` `[36.87..112.15]` | `100.96 ms` `[48.52..145.26]` | `55.87 ms` `[38.12..84.22]` | inconclusive (spread overlaps) |
| **Stutter Events (>200 ms)** | `0` `[0..0]` | `0` `[0..0]` | `0` `[0..0]` | identical (`0` crashes) |
| **Tabs Discarded (of 15)** | `0.0` `[0..0]` *(built-in)* | `0.0` `[0..0]` *(built-in)* | **`10.67` `[10..11]`** | Chrome Saver stayed idle at `0/15` |
| **Chrome Process Count (Start->End)** | `43 -> 42.7` | `42.7 -> 42.3` | **`42 -> 31.3`** | **`-10` to `-11` renderers shut down** |
| **MemGuard Self RSS (Med / Max)** | `39.58 MB` / `43.89 MB` | `37.97 MB` / `47.77 MB` | `39.83 MB` / `48.22 MB` | `< 50 MB` budget met |
| **MemGuard Self CPU Mean** | `0.163%` `[0.159..0.165]` | `0.489%` `[0.451..0.515]` | `0.481%` `[0.468..0.493]` | `< 1%` budget met |

Sanitized sample CSVs, decision logs, charts, and the full interactive single-file HTML report (`memguard report`) are checked into [`samples/`](samples/).

---

## 5. What Did Not Work & Key Engineering Lessons

1. **`psutil.process_iter()` exceeded our CPU budget:** Scanning process working sets with `psutil` took `~702 ms/tick` (`~5.7%` CPU). Switching telemetry to Windows 11 PDH `\Process V2(*)` counters (`~3.5 ms/tick`) and `ActivityTracker` to Win32 `CreateToolhelp32Snapshot + OpenProcess` (`~8 ms/tick`) dropped total controller CPU to **`0.48%`**.
2. **Phase 2 OS throttling alone did not free Virtual Commit:** `MemoryPriority=2` + `EcoQoS` applied cleanly without user disruption, yet committed delta (`-100 MB [-301..+4]` vs `-19 MB [-230..+189]`), P95 paging, and P95 UI latency all overlapped baseline. OS priority hints guide scheduler/reclaim behavior; they do not decommit V8/Blink renderer heaps.
3. **Why `Commit % Max` & `Pages Input/sec` overlapped in Scenario B:** With `tab_idle_sec = 120s` and `35s` warm-up, Phase 3 discards begin ~80s into the 180s window—after the initial `Commit % Max` peak has already occurred. Moreover, tearing down 10–11 renderer processes briefly generates page reads as process pages are finalized before committed charge drops by ~1 GB.
4. **Why Step 4 needed a direct Commit gate:** Once static tabs finished loading, `Pages Input/sec` dropped to `~0–30/s`, pulling the composite EWMA `pressure_score` down to `~43` (`NORMAL`) even while `Commit` remained critical at `~93%`. Allowing `commit_pct >= 85%` to evaluate Step 4 regardless of paging-induced `NORMAL` state resolved the silent no-discard bug.
5. **Fixed-pagefile survivorship bias:** Fixed-pagefile crashes truncated workloads early; meaningful latency comparisons are only valid under System-Managed virtual memory.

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
