# MemGuard Packaging & Auto-Start Guide (Windows 11)

This guide covers installing MemGuard in editable/CLI mode and configuring it to start automatically at Windows logon via **Task Scheduler** — without modifying registry/system settings or requesting administrator elevation.

---

## 1. Install the Package

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[bench]"
```

Verify the CLI works:

```powershell
memguard version
memguard restore-all --verify
```

For browser tab discarding (Phase 3), also complete the Chromium extension & Native Host registration steps in [docs/extension_install.md](extension_install.md).

---

## 2. Batch Launcher (`scripts\launch_memguard.bat`)

MemGuard includes a relative-path launcher at [scripts/launch_memguard.bat](../scripts/launch_memguard.bat):

- Resolves the repository root automatically via `%~dp0..` (no hardcoded machine paths).
- Runs `memguard restore-all --verify` before startup so any state left over from a sudden reboot or crash is cleanly reverted.
- Launches `memguard run --active` (adaptive telemetry + safe Win32 throttling + Phase 3 MV3 tab discard).
- Re-runs `memguard restore-all --verify` upon exit.

You can override flags by passing arguments to the batch file, e.g.:

```bat
scripts\launch_memguard.bat --dry-run
scripts\launch_memguard.bat --active --no-browser-discard
```

---

## 3. Windows Task Scheduler Auto-Start Setup ("Auto" Mode)

Because MemGuard only adjusts user-session process priorities (`PROCESS_MODE_BACKGROUND_BEGIN` / EcoQoS / `ProcessMemoryPriority`), protects terminals/foreground/audio processes, and communicates with Chrome/Edge via an `HKCU` Native Messaging Named Pipe, **it does not require "Run with highest privileges"**.

### Option A: Interactive Task Scheduler UI (`taskschd.msc`)

1. Open **Task Scheduler** (`Win + R` -> `taskschd.msc`).
2. Click **Create Task...** (not Basic Task, so you can configure power/battery options cleanly).
3. **General** tab:
   - Name: `MemGuard Adaptive Memory Manager`
   - Select **Run only when user is logged on** (required so `GetForegroundWindow`, WASAPI audio detection, and the Named Pipe browser bridge run in your desktop session).
   - Leave **Run with highest privileges** **unchecked**.
4. **Triggers** tab -> **New...**:
   - Begin the task: **At log on** -> Specific user -> OK.
   - Optional: enable **Delay task for: 15 seconds** so Explorer, terminal shells, and audio services settle first.
5. **Actions** tab -> **New...**:
   - Action: **Start a program**
   - Program/script: `C:\path\to\memguard\scripts\launch_memguard.bat` (replace with your local clone path)
   - Start in: `C:\path\to\memguard`
   - *(Optional minimized console)*: Program `cmd.exe`, Arguments `/c start /min "" "C:\path\to\memguard\scripts\launch_memguard.bat"`.
6. **Conditions** tab:
   - **Uncheck** *"Start the task only if the computer is on AC power"* so MemGuard protects 8 GB laptops on battery as well.
   - **Uncheck** *"Stop if the computer switches to battery power"*.
7. **Settings** tab:
   - Enable *"If the task fails, restart every: 1 minute"* (up to 3 attempts).
   - Set *"Stop the task if it runs longer than"* -> **Unchecked**.
   - *"If the task is already running"*: **Do not start a new instance**.

### Verify Clean State Anytime

If you stop the task manually or want to audit active throttles:

```powershell
.\.venv\Scripts\memguard.exe restore-all --verify
```
