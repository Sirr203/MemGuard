# Installing MemGuard Browser Extension (MV3 + Native Messaging)

MemGuard uses a Manifest V3 extension and Chromium **Native Messaging** relayed over a user-scoped Windows Named Pipe (`\\.\pipe\memguard_bridge_<user>`). **Zero TCP/UDP network ports are opened.**

## Step 1: Load the Unpacked Extension

1. Open Chrome (`chrome://extensions`), Edge (`edge://extensions`), or Cốc Cốc (`coccoc://extensions`).
2. Toggle **Developer mode** ON (top-right).
3. Click **Load unpacked** and select the `extension/` folder inside this repository.
4. Copy the generated **Extension ID** (32 lowercase letters, e.g., `abcdefghijklmnopqrstuvwxyzabcdef`).

## Step 2: Register the Native Messaging Host (HKCU, No Admin Required)

Run from the repository root in PowerShell, replacing `<EXTENSION_ID>` with the ID copied above:

```powershell
# Preview the exact manifest and reg.exe command first (dry-run):
.\.venv\Scripts\python.exe scripts\register_native_host.py --browser chrome --extension-id <EXTENSION_ID>

# Apply the HKCU registry entry (replace --browser chrome with edge, coccoc, or all):
.\.venv\Scripts\python.exe scripts\register_native_host.py --browser chrome --extension-id <EXTENSION_ID> --apply
```

## Step 3: Verify Connectivity

1. Reload the extension in `chrome://extensions` (or restart the browser if needed).
2. Run:
   ```powershell
   .\.venv\Scripts\memguard.exe browser-status --wait 10
   ```
3. You should see `Connected! Clients=1, Tabs reported=...`. Clicking the **MemGuard Tab Guard** toolbar icon will also display `Native Bridge: Connected`.

## Privacy & Safety Guarantees

- **Never discarded:** Active tabs, pinned tabs, audible tabs, internal browser pages (`chrome://`, `edge://`, `coccoc://`, `devtools://`), recently accessed tabs (`< tab_idle_sec`), and tabs with unsaved form input (`<input>`, `<textarea>`, `contenteditable`) tracked by `content_guard.js`.
- **Sanitized telemetry:** Only tab IDs, scheme, host, timestamps, and boolean flags cross the bridge; query strings and page titles are not sent or persisted.
