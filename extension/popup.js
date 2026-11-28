// Popup: shows the active YouTube watch page, a quality picker, and a
// Download button that streams progress from the native host.

const HOST_NAME = "com.ytdlp.downloader";

const $ = (id) => document.getElementById(id);

function isWatchUrl(url) {
  try {
    const u = new URL(url);
    if (!/(^|\.)youtube\.com$/i.test(u.hostname)) return false;
    if (u.pathname === "/watch" && u.searchParams.has("v")) return true;
    if (u.pathname.startsWith("/shorts/")) return true;
    return false;
  } catch (e) {
    return false;
  }
}

function setStatus(text) {
  $("status").textContent = text || "";
}

function setProgress(pct) {
  $("bar").style.width = Math.max(0, Math.min(100, pct || 0)) + "%";
}

let port = null;

function startDownload(url, quality) {
  if (port) {
    try { port.disconnect(); } catch (e) { /* already gone */ }
  }
  $("download").disabled = true;
  setProgress(0);
  setStatus("Starting download…");

  port = chrome.runtime.connectNative(HOST_NAME);

  port.onMessage.addListener((msg) => {
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "progress") {
      setProgress(msg.percent || 0);
      setStatus(msg.status || "");
    } else if (msg.type === "done") {
      setProgress(msg.returncode === 0 ? 100 : 0);
      setStatus(msg.output
        ? `Done: ${msg.output}`
        : (msg.status || "Done"));
      $("download").disabled = false;
    } else if (msg.type === "error") {
      setStatus(`Error: ${msg.error}`);
      $("download").disabled = false;
    }
  });

  port.onDisconnect.addListener(() => {
    const err = chrome.runtime.lastError;
    if (err) {
      setStatus(`Native host error: ${err.message}\n` +
                "Fix: run install\\install.ps1 -ExtensionId <your ID from chrome://extensions>, " +
                "then FULLY quit Chrome (menu Exit) and reopen. See README Install steps 2-3.");
      $("download").disabled = false;
    }
    port = null;
  });

  port.postMessage({ action: "download", url, quality });
}

function init() {
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    const tab = tabs && tabs[0];
    const url = tab && tab.url ? tab.url : "";
    if (!tab || !isWatchUrl(url)) {
      $("controls").classList.add("hidden");
      $("not-youtube").classList.remove("hidden");
      return;
    }
    $("title").textContent = tab.title || url;
    $("download").addEventListener("click", () => {
      startDownload(url, $("quality").value);
    });
    // Surface the last background update check, if any.
    chrome.storage.local.get("lastUpdate", (data) => {
      const u = data && data.lastUpdate;
      if (!u) return;
      if (u.updated) {
        $("update").textContent = `yt-dlp updated ${u.from} → ${u.to}`;
      } else if (u.error) {
        $("update").textContent = `Update check failed: ${u.error}`;
      } else if (u.to) {
        $("update").textContent = `yt-dlp ${u.from} (latest: ${u.to})`;
      }
    });
  });
}

document.addEventListener("DOMContentLoaded", init);
