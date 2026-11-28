// Popup: shows the active YouTube watch page, the formats yt-dlp actually
// offers for that video, a quality picker, and a Download button that streams
// progress from the native host.

const HOST_NAME = "com.ytdlp.downloader";
const PROBE_TIMEOUT_MS = 25000;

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

function formatDuration(seconds) {
  const s = Number(seconds);
  if (!isFinite(s) || s <= 0) return "";
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = Math.floor(s % 60);
  const mm = h ? String(m).padStart(2, "0") : String(m);
  return h ? `${h}:${mm}:${String(sec).padStart(2, "0")}` : `${mm}:${String(sec).padStart(2, "0")}`;
}

// Ask the native host what formats this video has. Resolves to null when the
// host is missing/unreachable or the probe fails - the static list stays.
function probeFormats(url) {
  return new Promise((resolve) => {
    let port;
    try {
      port = chrome.runtime.connectNative(HOST_NAME);
    } catch (e) {
      resolve(null);
      return;
    }
    let settled = false;
    const timer = setTimeout(() => finish(null), PROBE_TIMEOUT_MS);
    function finish(value) {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { port.disconnect(); } catch (e) { /* already gone */ }
      resolve(value);
    }
    port.onMessage.addListener((msg) => {
      finish(msg && msg.type === "probe" ? msg : null);
    });
    port.onDisconnect.addListener(() => finish(null));
    port.postMessage({ action: "probe", url });
  });
}

// Rebuild the quality dropdown from the probed formats.
function applyProbe(info) {
  const heights = Array.isArray(info.heights) ? info.heights : [];
  if (!heights.length) return false;

  const select = $("quality");
  const current = select.value;
  select.innerHTML = "";

  const best = document.createElement("option");
  best.value = "best";
  best.textContent = `Best available (${heights[0]}p)`;
  select.appendChild(best);

  for (const h of heights) {
    const opt = document.createElement("option");
    opt.value = `${h}p`;
    opt.textContent = `${h}p`;
    select.appendChild(opt);
  }

  if (info.audio_only) {
    const audio = document.createElement("option");
    audio.value = "audio";
    audio.textContent = "Audio only (m4a)";
    select.appendChild(audio);
  }

  if (heights.map((h) => `${h}p`).includes(current)) {
    select.value = current;
  }

  const bits = [];
  bits.push(heights.join("p, ") + "p");
  if (Array.isArray(info.exts) && info.exts.length) bits.push(info.exts.join("/"));
  const dur = formatDuration(info.duration);
  if (dur) bits.push(dur);
  if (info.video_count) bits.push(`${info.video_count} video formats`);
  $("formats").textContent = bits.join(" · ");
  return true;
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
                "Fix: run install\\install.ps1 (auto-detects the extension ID), " +
                "then FULLY quit Chrome (menu Exit) and reopen. See README Install steps 2-3.");
      $("download").disabled = false;
    }
    port = null;
  });

  port.postMessage({ action: "download", url, quality });
}

async function init() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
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

  // Real formats for this video (falls back to the static list on failure).
  $("formats").textContent = "Reading available formats…";
  const info = await probeFormats(url);
  if (info) {
    if (info.title) $("title").textContent = info.title;
    if (!applyProbe(info)) $("formats").textContent = "";
  } else {
    $("formats").textContent = "Could not read formats (using defaults)";
  }
}

document.addEventListener("DOMContentLoaded", init);
