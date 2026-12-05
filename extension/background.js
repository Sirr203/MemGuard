const HOST_NAME = "com.memguard.bridge";
const REPORT_INTERVAL_MS = 5000;
const DEFAULT_MIN_IDLE_MS = 180000;
const PROTECTED_SCHEMES = new Set([
  "chrome:",
  "edge:",
  "coccoc:",
  "brave:",
  "about:",
  "devtools:",
  "chrome-extension:"
]);

let nativePort = null;
let connected = false;
let lastError = null;
let lastReportAt = 0;
let reportTimer = null;
const dirtyTabs = new Map();
const tabCreatedFallback = new Map();

function parseSafeUrl(rawUrl) {
  if (!rawUrl) {
    return { scheme: "unknown", host: "", isProtected: true };
  }
  try {
    const parsed = new URL(rawUrl);
    return {
      scheme: parsed.protocol.replace(/:$/, ""),
      host: parsed.hostname || "",
      isProtected: PROTECTED_SCHEMES.has(parsed.protocol)
    };
  } catch (_err) {
    return { scheme: "unknown", host: "", isProtected: true };
  }
}

function detectBrowserFamily() {
  const ua = (navigator.userAgent || "").toLowerCase();
  if (ua.includes("coccoc")) return "coccoc";
  if (ua.includes("edg/")) return "edge";
  return "chrome";
}

function checkTabDirty(tabId) {
  if (dirtyTabs.get(tabId) === true) {
    return Promise.resolve(true);
  }
  return new Promise((resolve) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        resolve(false);
      }
    }, 400);

    try {
      chrome.tabs.sendMessage(tabId, { type: "check_dirty" }, (resp) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        if (chrome.runtime.lastError || !resp) {
          resolve(Boolean(dirtyTabs.get(tabId)));
          return;
        }
        const dirty = Boolean(resp.dirty);
        if (dirty) dirtyTabs.set(tabId, true);
        resolve(dirty);
      });
    } catch (_err) {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        resolve(Boolean(dirtyTabs.get(tabId)));
      }
    }
  });
}

async function buildTabSnapshot() {
  const now = Date.now();
  const tabs = await chrome.tabs.query({});
  const result = [];

  for (const tab of tabs) {
    if (typeof tab.id !== "number") continue;
    if (!tabCreatedFallback.has(tab.id)) {
      tabCreatedFallback.set(tab.id, now);
    }
    const urlInfo = parseSafeUrl(tab.url || tab.pendingUrl || "");
    const lastAccessed =
      typeof tab.lastAccessed === "number" && tab.lastAccessed > 0
        ? tab.lastAccessed
        : tabCreatedFallback.get(tab.id);

    result.push({
      id: tab.id,
      windowId: tab.windowId,
      scheme: urlInfo.scheme,
      host: urlInfo.host,
      isProtectedUrl: urlInfo.isProtected,
      lastAccessed: Math.round(lastAccessed),
      audible: Boolean(tab.audible),
      pinned: Boolean(tab.pinned),
      active: Boolean(tab.active),
      discarded: Boolean(tab.discarded),
      hasUnsavedForm: Boolean(dirtyTabs.get(tab.id))
    });
  }
  return result;
}

async function sendTabsReport() {
  if (!nativePort || !connected) return;
  try {
    const tabs = await buildTabSnapshot();
    nativePort.postMessage({
      type: "tabs_report",
      browser: detectBrowserFamily(),
      timestampMs: Date.now(),
      tabs
    });
    lastReportAt = Date.now();
  } catch (err) {
    lastError = String(err);
  }
}

async function handleDiscardCommand(msg) {
  const tabIds = Array.isArray(msg.tabIds) ? msg.tabIds : [];
  const minIdleMs =
    typeof msg.minIdleMs === "number" && msg.minIdleMs >= 0
      ? msg.minIdleMs
      : DEFAULT_MIN_IDLE_MS;

  const outcomes = [];
  const now = Date.now();

  for (const tabId of tabIds) {
    try {
      const tab = await chrome.tabs.get(tabId);
      const urlInfo = parseSafeUrl(tab.url || tab.pendingUrl || "");

      if (tab.active) {
        outcomes.push({ tabId, ok: false, reason: "active_tab" });
        continue;
      }
      if (tab.pinned) {
        outcomes.push({ tabId, ok: false, reason: "pinned_tab" });
        continue;
      }
      if (tab.audible) {
        outcomes.push({ tabId, ok: false, reason: "audible_tab" });
        continue;
      }
      if (tab.discarded) {
        outcomes.push({ tabId, ok: false, reason: "already_discarded" });
        continue;
      }
      if (urlInfo.isProtected) {
        outcomes.push({ tabId, ok: false, reason: "protected_scheme" });
        continue;
      }

      const lastAccessed =
        typeof tab.lastAccessed === "number" && tab.lastAccessed > 0
          ? tab.lastAccessed
          : now;
      if (now - lastAccessed < minIdleMs) {
        outcomes.push({ tabId, ok: false, reason: "recently_used" });
        continue;
      }

      const dirty = await checkTabDirty(tabId);
      if (dirty) {
        outcomes.push({ tabId, ok: false, reason: "unsaved_form_input" });
        continue;
      }

      const discardedTab = await chrome.tabs.discard(tabId);
      outcomes.push({
        tabId,
        newTabId: discardedTab ? discardedTab.id : tabId,
        host: urlInfo.host,
        ok: true,
        reason: "discarded"
      });
    } catch (err) {
      outcomes.push({ tabId, ok: false, reason: String(err) });
    }
  }

  if (nativePort && connected) {
    nativePort.postMessage({
      type: "discard_result",
      requestId: msg.requestId || null,
      browser: detectBrowserFamily(),
      results: outcomes
    });
  }
  await sendTabsReport();
}

function connectNative() {
  if (nativePort && connected) return;
  try {
    nativePort = chrome.runtime.connectNative(HOST_NAME);
    connected = true;
    lastError = null;

    nativePort.onMessage.addListener((msg) => {
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "discard_tabs") {
        void handleDiscardCommand(msg);
      } else if (msg.type === "request_tabs") {
        void sendTabsReport();
      }
    });

    nativePort.onDisconnect.addListener(() => {
      const err = chrome.runtime.lastError;
      lastError = err ? err.message : "disconnected";
      connected = false;
      nativePort = null;
    });

    void sendTabsReport();
  } catch (err) {
    connected = false;
    nativePort = null;
    lastError = String(err);
  }
}

function ensurePolling() {
  connectNative();
  if (reportTimer === null) {
    reportTimer = setInterval(() => {
      if (!connected) {
        connectNative();
      } else {
        void sendTabsReport();
      }
    }, REPORT_INTERVAL_MS);
  }
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  if (msg.type === "form_dirty" && sender.tab && typeof sender.tab.id === "number") {
    dirtyTabs.set(sender.tab.id, Boolean(msg.dirty));
    return false;
  }
  if (msg.type === "popup_status") {
    void buildTabSnapshot().then((tabs) => {
      sendResponse({
        connected,
        lastError,
        lastReportAt,
        browser: detectBrowserFamily(),
        totalTabs: tabs.length,
        discardedTabs: tabs.filter((t) => t.discarded).length,
        protectedTabs: tabs.filter(
          (t) => t.active || t.pinned || t.audible || t.hasUnsavedForm || t.isProtectedUrl
        ).length
      });
    });
    return true;
  }
  if (msg.type === "popup_reconnect") {
    connectNative();
    sendResponse({ ok: true });
    return false;
  }
  return false;
});

chrome.tabs.onRemoved.addListener((tabId) => {
  dirtyTabs.delete(tabId);
  tabCreatedFallback.delete(tabId);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading" && changeInfo.url) {
    dirtyTabs.delete(tabId);
  }
});

chrome.alarms.create("memguard_keepalive", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "memguard_keepalive") {
    ensurePolling();
  }
});

chrome.runtime.onStartup.addListener(() => ensurePolling());
chrome.runtime.onInstalled.addListener(() => ensurePolling());
ensurePolling();
