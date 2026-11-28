# yt-dlp Downloader — Chrome extension

Download YouTube videos from any watch page using the
[yt-dlp](https://github.com/yt-dlp/yt-dlp) Windows binary. A Chrome MV3
extension talks to a Python **native messaging host**, which shells out to
`tools\yt-dlp.exe` and streams progress back live. The host **checks
GitHub for yt-dlp updates** on browser startup and before installs, and
self-updates the binary.

```
Chrome popup ──connectNative──▶ host/host_entry.cmd ─▶ host/host.py
                                                        │ spawns
                                                        ▼
                                             tools\yt-dlp.exe ──▶ Downloads folder
```

## Layout

| Path | What |
|---|---|
| `extension/` | MV3 extension (manifest, background worker, popup) |
| `host/` | Python native messaging host (`host.py` logic, `host_entry.py` entry, `host_entry.cmd` wrapper Chrome execs) |
| `install/` | `host_manifest.json` + `install.ps1` (registry registration) |
| `tests/` | pytest suite for the host logic |
| `tools/` | `yt-dlp.exe` lives here (gitignored; auto-downloaded) |

## Requirements

- Windows, Google Chrome
- Python 3 on `PATH` (the host is stdlib-only — no pip installs needed)
- `ffmpeg` on `PATH` for merging video+audio (yt-dlp requirement)

## Install — do these 4 steps IN THIS ORDER

> The extension ID only exists *after* you load the extension, and Chrome
> only reads the host registration *at startup*. Skipping or reordering a
> step gives "Native host error" / "Access … forbidden".

**Step 1 — Load the extension**
1. Open `chrome://extensions`, toggle **Developer mode** ON (top-right corner).
2. Click **Load unpacked** → select the `extension/` folder **inside this repo**
   (not the repo root).
3. The extension card now shows an **ID** — 32 lowercase letters like
   `aefnabhhpdkafjeemafmbpjichpkinlh`. Click "Details" if you can't see it.
   **Copy it.**

**Step 2 — Register the native host (with the ID from step 1)**

Open PowerShell and run — replacing `<EXT_ID>` with the ID you just copied:

```powershell
cd /d L:\yt-dl_chrome          # or wherever you cloned this
powershell -ExecutionPolicy Bypass -File install\install.ps1 -ExtensionId <EXT_ID>
```

Don't omit `-ExtensionId` — without it `allowed_origins` stays a placeholder
and Chrome rejects every connection with **"Access to the specified native
messaging host is forbidden."** It prints the origin it registered; check it.

**Step 3 — Fully quit Chrome (not just close the window)**

Menu ⋮ → **Exit**, or in a terminal: `taskkill /IM chrome.exe /F`.
Closing windows is NOT enough — Chrome keeps running in the background and
will not pick up the new registration.

**Step 4 — Open Chrome and test**

Open a `youtube.com/watch?v=...` page, click the extension icon, pick a
quality, hit **Download**. Files land in your **Downloads** folder.
On startup the extension also auto-checks GitHub for a newer
`yt-dlp.exe` and downloads it into `tools\` when outdated (first run
downloads it if missing). Force a check any time:

```powershell
python -c "import sys; sys.path.insert(0,'host'); import host; print(host.check_update())"
```

## Tests

```
python -m pytest tests -q
```

Covers version comparison (incl. `1.2.3` vs `1.2.10` and missing binary),
GitHub releases JSON parsing (picking the `yt-dlp.exe` asset), native
messaging frame encode/decode round-trips, download command construction
per quality, and the whole `check_update` flow with injected fakes.

## Troubleshooting

- **"Access to the specified native messaging host is forbidden"** — you
  ran `install.ps1` without `-ExtensionId` (or with the wrong ID). Re-run:
  `powershell -ExecutionPolicy Bypass -File install\install.ps1 -ExtensionId <ID>`
  where `<ID>` is on the card at `chrome://extensions`, then fully quit
  Chrome (⋮ → Exit) and reopen.
- **"Native host has exited" / host error in popup** — the registry entry
  or `allowed_origins` is wrong. Check:
  `reg query HKCU\Software\Google\Chrome\NativeMessagingHosts\com.ytdlp.downloader`
  → default value must be the absolute path to `install\host_manifest.json`,
  and that file's `allowed_origins` must exactly match your extension ID
  with a trailing `/`. Restart Chrome after edits.
- **"Specified native messaging host not found"** — you didn't run
  `install.ps1`, or Chrome wasn't restarted afterwards.
- **Download fails with "ffmpeg not found"** — install ffmpeg
  (`choco install ffmpeg`) and make sure it's on `PATH`.
- **Update check fails with HTTP 403** — GitHub API rate limit or proxy;
  retry later. The error is shown in the popup footer and doesn't affect
  downloads with the current binary.
- **Manual host test** (framed `version` request through the real wrapper):
  ```
  python -c "import sys,subprocess; sys.path.insert(0,'host'); import host; p=subprocess.run(['cmd','/c','host\\host_entry.cmd'], input=host.encode_message({'action':'version'}), capture_output=True); print(p.stdout[4:].decode())"
  ```
- **yt-dlp errors on some videos** — run the update check again; YouTube
  breaks often and the whole point of the update checker is to stay current.

## Notes

- `tools/` and `*.exe` are gitignored — `yt-dlp.exe` is never committed.
- The host resolves every path relative to its own script location or
  `%USERPROFILE%`; nothing is hardcoded.
