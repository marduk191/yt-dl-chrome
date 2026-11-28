// Background service worker: fire-and-forget yt-dlp update checks on
// browser startup and extension install/update.

const HOST_NAME = "com.ytdlp.downloader";

function checkUpdate() {
  try {
    const port = chrome.runtime.connectNative(HOST_NAME);
    port.onMessage.addListener((msg) => {
      // Remember the last update result so the popup can surface it.
      if (msg && msg.type === "update") {
        chrome.storage.local.set({ lastUpdate: msg });
      }
      port.disconnect();
    });
    port.onDisconnect.addListener(() => {
      // Host missing / crashed — swallow; the popup shows its own errors.
      void chrome.runtime.lastError;
    });
    port.postMessage({ action: "check_update" });
  } catch (e) {
    // connectNative throws if the host is not registered; ignore here.
  }
}

chrome.runtime.onStartup.addListener(checkUpdate);
chrome.runtime.onInstalled.addListener(checkUpdate);
