# Repeatable Benchmark Scenarios (Phase 1 Baseline)

MemGuard measures baseline responsiveness and memory pressure across three standardized scenarios so every optimization in Phases 2–4 can be compared fairly against the same workload.

## Scenarios

- **Scenario A (`idle_desktop`, 120s):** Desktop left idle with non-essential user applications closed or untouched.
- **Scenario B (`vscode_15tabs`, 180s):** VS Code open on the workspace plus Chrome/Edge loaded with the 15 neutral URLs below.
- **Scenario C (`normal_use_10min`, 600s):** Scenario B workload followed by 10 minutes of realistic coding, tab switching, and scrolling while logging at 1 Hz.

## 15 Neutral Scripted URLs

1. `https://docs.python.org/3/library/ctypes.html`
2. `https://developer.mozilla.org/en-US/docs/Web/JavaScript/Guide/Using_promises`
3. `https://en.wikipedia.org/wiki/Virtual_memory`
4. `https://en.wikipedia.org/wiki/Page_replacement_algorithm`
5. `https://github.com/python/cpython`
6. `https://github.com/microsoft/vscode`
7. `https://react.dev/learn`
8. `https://fastapi.tiangolo.com/`
9. `https://docs.pydantic.dev/latest/`
10. `https://www.sqlite.org/arch.html`
11. `https://doc.rust-lang.org/book/ch04-01-what-is-ownership.html`
12. `https://matplotlib.org/stable/gallery/index.html`
13. `https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-setprocessinformation`
14. `https://news.ycombinator.com/`
15. `https://stackoverflow.com/questions/tagged/python`

## Running the Benchmarks

Run inside a standard (non-elevated) PowerShell terminal so Windows PDH counters (`Pages Input/sec`, `Pages Output/sec`, `\Paging File(_Total)\% Usage`) are available:

```powershell
# 1. Run Scenario A (Idle desktop, 120s)
.\.venv\Scripts\memguard.exe bench --scenario A --duration 120 --out benchmarks\baseline\system_managed

# 2. Launch Scenario B workload (VS Code + 15 Chrome tabs; use --browser edge for Edge)
.\.venv\Scripts\python.exe scripts\launch_scenario_b.py --browser chrome
# Wait ~15 seconds for tabs to finish loading, then record Scenario B (180s):
.\.venv\Scripts\memguard.exe bench --scenario B --duration 180 --out benchmarks\baseline\system_managed

# 3. With the same Scenario B workload open, record Scenario C while coding/switching tabs for 10 min:
.\.venv\Scripts\memguard.exe bench --scenario C --duration 600 --out benchmarks\baseline\system_managed
```

> Previous fixed-pagefile (`1839 + 1839 MB`) baseline traces are preserved under `benchmarks/baseline/fixed_pagefile/`.
