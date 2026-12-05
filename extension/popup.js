function refreshStatus() {
  chrome.runtime.sendMessage({ type: "popup_status" }, (resp) => {
    const statusEl = document.getElementById("status");
    const errEl = document.getElementById("error");
    if (chrome.runtime.lastError || !resp) {
      statusEl.textContent = "Unavailable";
      statusEl.className = "badge warn";
      return;
    }
    statusEl.textContent = resp.connected ? "Connected" : "Waiting";
    statusEl.className = resp.connected ? "badge ok" : "badge warn";
    document.getElementById("total").textContent = String(resp.totalTabs);
    document.getElementById("discarded").textContent = String(resp.discardedTabs);
    document.getElementById("protected").textContent = String(resp.protectedTabs);
    errEl.textContent = resp.lastError ? `Last error: ${resp.lastError}` : "";
  });
}

document.getElementById("reconnect").addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "popup_reconnect" }, () => {
    setTimeout(refreshStatus, 250);
  });
});

refreshStatus();
