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

## Install

### 1. Load the extension

1. Open `chrome://extensions`, enable **Developer mode** (top right).
2. **Load unpacked** → select this repo's `extension/` folder.
3. Copy the extension **ID** shown on the card (32 lowercase letters,
   e.g. `pfnedlkajmdfebmgpmhdgegfgocmocch`). You need it in the next step.

### 2. Register the native messaging host

From a PowerShell in the repo root:

```powershell
powershell -ExecutionPolicy Bypass -File install\install.ps1 -ExtensionId <EXT_ID>
```

This:
- writes the absolute path of `host\host_entry.cmd` into
  `install\host_manifest.json` (the `path` field),
- sets `allowed_origins` to `chrome-extension://<EXT_ID>/`,
- registers the manifest at
  `HKCU\Software\Google\Chrome\NativeMessagingHosts\com.ytdlp.downloader`.

Without `-ExtensionId`, edit `install\host_manifest.json` yourself and
replace `REPLACE_WITH_EXTENSION_ID` before restarting Chrome.

### 3. Restart Chrome

Restart Chrome completely (all windows). On startup the background worker
asks the host to `check_update`: it queries
`https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest`, compares
`tag_name` against `tools\yt-dlp.exe --version` (missing binary counts as
`0.0.0`), and downloads the release's `yt-dlp.exe` asset into `tools\`
when outdated. You can also force it any time from a terminal:

```powershell
python -c "import sys; sys.path.insert(0,'host'); import host, json; print(host.check_update())"
```

## Use

Open any `youtube.com/watch?v=...` page, click the extension icon, pick a
quality (**Best**, **1080p**, **720p**, **Audio only (m4a)**) and hit
**Download**. Progress streams live into the bar; files land in your
Windows **Downloads** folder (resolved via the shell, so a redirected or
OneDrive-mapped Downloads folder is honored).

## Tests

```
python -m pytest tests -q
```

Covers version comparison (incl. `1.2.3` vs `1.2.10` and missing binary),
GitHub releases JSON parsing (picking the `yt-dlp.exe` asset), native
messaging frame encode/decode round-trips, download command construction
per quality, and the whole `check_update` flow with injected fakes.

## Troubleshooting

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
