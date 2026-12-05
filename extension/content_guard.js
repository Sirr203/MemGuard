// Lightweight form-input guard: tracks unsaved edits without capturing field text.
(() => {
  let isDirty = false;
  let notifyTimer = null;

  function hasUnsavedControls() {
    if (isDirty) {
      return true;
    }
    const fields = document.querySelectorAll("input, textarea, [contenteditable='true']");
    for (const el of fields) {
      if (el.tagName === "TEXTAREA") {
        if (el.value !== el.defaultValue && el.value.trim().length > 0) {
          return true;
        }
      } else if (el.tagName === "INPUT") {
        const type = (el.type || "text").toLowerCase();
        if (type === "hidden" || type === "submit" || type === "button" || type === "reset") {
          continue;
        }
        if (type === "checkbox" || type === "radio") {
          if (el.checked !== el.defaultChecked) {
            return true;
          }
        } else if (el.value !== el.defaultValue && el.value.trim().length > 0) {
          return true;
        }
      } else if (el.isContentEditable && (el.textContent || "").trim().length > 0) {
        return true;
      }
    }
    return false;
  }

  function scheduleNotify(dirty) {
    if (notifyTimer !== null) {
      clearTimeout(notifyTimer);
    }
    notifyTimer = setTimeout(() => {
      notifyTimer = null;
      try {
        chrome.runtime.sendMessage({ type: "form_dirty", dirty });
      } catch (_err) {
        // Extension service worker may be inactive; check_dirty handles on-demand queries.
      }
    }, 500);
  }

  document.addEventListener(
    "input",
    (event) => {
      const target = event.target;
      if (!target) return;
      if (
        target.tagName === "INPUT" ||
        target.tagName === "TEXTAREA" ||
        target.isContentEditable
      ) {
        isDirty = true;
        scheduleNotify(true);
      }
    },
    true
  );

  document.addEventListener(
    "submit",
    () => {
      isDirty = false;
      scheduleNotify(false);
    },
    true
  );

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg && msg.type === "check_dirty") {
      sendResponse({ dirty: hasUnsavedControls() });
      return false;
    }
    return false;
  });
})();
