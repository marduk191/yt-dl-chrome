"""Native messaging host for the "yt-dlp Downloader" Chrome extension.

Implements the Chrome Native Messaging protocol (4-byte little-endian
length prefix + UTF-8 JSON payload) and the host actions:

  * check_update -- headline feature: query the GitHub releases API for
    the latest yt-dlp release and self-update tools/yt-dlp.exe.
  * download     -- run yt-dlp.exe on a URL, streaming progress back.
                    A per-download update check (short timeout) runs
                    first; a failed check never blocks the download.
  * probe        -- `yt-dlp -J` format listing for a URL.
  * version      -- local yt-dlp.exe version string.

All logic lives in importable functions with no import-time side
effects so the test suite can unit-test version comparison, GitHub API
parsing, framing and command construction with fake streams.

Stdlib-only (urllib, json, struct, subprocess).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import urllib.request
from pathlib import Path

# --------------------------------------------------------------------------
# Paths — all resolved relative to this file / %USERPROFILE%, never hardcoded.
# --------------------------------------------------------------------------

HOST_DIR = Path(__file__).resolve().parent
ROOT_DIR = HOST_DIR.parent
TOOLS_DIR = ROOT_DIR / "tools"
YTDLP_PATH = TOOLS_DIR / "yt-dlp.exe"

GITHUB_LATEST_URL = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
ASSET_NAME = "yt-dlp.exe"
USER_AGENT = "yt-dl-chrome-native-host"
MIN_BINARY_BYTES = 10 * 1024 * 1024  # downloaded binary must be larger than this
MAX_MESSAGE_BYTES = 1024 * 1024      # native messaging inbound cap

# Seconds allowed for the GitHub API call made right before a download. Kept
# short on purpose: the check must never meaningfully delay the user's video,
# so a slow or unreachable GitHub API just skips the update. (urllib's timeout
# is per socket operation, so this caps each stall, not the total.)
DOWNLOAD_UPDATE_TIMEOUT = 5
# Default for the explicit "check_update" action (startup worker): fire-and-
# forget, so it can afford a patient timeout without hurting anything.
CHECK_UPDATE_TIMEOUT = 30

QUALITY_HEIGHTS = {"1080p": 1080, "720p": 720}
VALID_QUALITIES = ("best", "1080p", "720p", "audio")
_HEIGHT_RE = re.compile(r"^(\d{3,4})p$")


def parse_quality_height(quality: str):
    """Max height for a quality token ('1080p', '720p', '480p', ...).

    Returns None for 'best' / 'audio'. Any 3-4 digit height is accepted so
    the popup can offer exactly the resolutions the video actually has.
    """
    q = str(quality or "").strip().lower()
    if q in QUALITY_HEIGHTS:
        return QUALITY_HEIGHTS[q]
    m = _HEIGHT_RE.match(q)
    return int(m.group(1)) if m else None


def output_dir() -> Path:
    """Default download directory: the user's Downloads folder.

    Resolved from the Windows shell (HKCU User Shell Folders) so redirected
    or OneDrive-mapped Downloads folders are honored; falls back to
    %USERPROFILE%\\Downloads.
    """
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                raw, _ = winreg.QueryValueEx(key, "{374DE290-123F-4564-7B06-D172DFB62766}")
            path = Path(os.path.expandvars(raw))
            if path.is_absolute():
                return path
        except OSError:
            pass
    base = os.environ.get("USERPROFILE") or os.environ.get("HOME") or str(Path.home())
    return Path(base) / "Downloads"


def _creation_flags() -> int:
    # Don't flash console windows for spawned processes on Windows.
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


# --------------------------------------------------------------------------
# Version handling
# --------------------------------------------------------------------------

_DIGITS = re.compile(r"\d+")


def parse_version(text: str) -> tuple:
    """Parse a dotted version string into a comparable tuple of ints.

    Tolerates a leading 'v', a non-numeric prefix ('Python 3.14.9' -> 3.14.9),
    trailing junk (e.g. '2026.01.01.1.dev'), and short versions (padded with
    zeros). Components without digits -> 0.
    """
    parts = []
    for comp in str(text or "").strip().lstrip("vV").split("."):
        m = _DIGITS.search(comp.strip())
        parts.append(int(m.group()) if m else 0)
    if not parts or parts == [0] and not str(text or "").strip("0."):
        parts = [0, 0, 0]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def version_is_newer(remote, local) -> bool:
    """True if `remote` is strictly newer than `local` (dot-separated ints)."""
    return parse_version(remote) > parse_version(local)


def get_local_version(exe_path=YTDLP_PATH) -> str:
    """Local yt-dlp version via `<exe> --version`; missing binary -> '0.0.0'."""
    exe_path = Path(exe_path)
    if not exe_path.exists():
        return "0.0.0"
    try:
        proc = subprocess.run(
            [str(exe_path), "--version"],
            capture_output=True, text=True, timeout=30,
            creationflags=_creation_flags(),
        )
        out = (proc.stdout or "").strip()
        return out.splitlines()[0].strip() if out else "0.0.0"
    except (OSError, subprocess.SubprocessError, IndexError):
        return "0.0.0"


# --------------------------------------------------------------------------
# Native messaging framing
# --------------------------------------------------------------------------

def encode_message(obj) -> bytes:
    """JSON-encode `obj` and prefix with a 4-byte little-endian length."""
    payload = json.dumps(obj).encode("utf-8")
    return struct.pack("<I", len(payload)) + payload


def _read_exactly(stream, n: int):
    data = b""
    while len(data) < n:
        chunk = stream.read(n - len(data))
        if not chunk:  # EOF
            return None
        data += chunk
    return data


def read_message(stream):
    """Read one length-prefixed JSON message from a binary stream.

    Returns None on clean EOF (no partial message), raises ValueError on
    a malformed/truncated frame.
    """
    header = _read_exactly(stream, 4)
    if header is None:
        return None
    (length,) = struct.unpack("<I", header)
    if length == 0 or length > MAX_MESSAGE_BYTES:
        raise ValueError(f"bad native messaging frame length: {length}")
    payload = _read_exactly(stream, length)
    if payload is None:
        raise ValueError("truncated native messaging frame")
    return json.loads(payload.decode("utf-8"))


def write_message(stream, obj) -> None:
    stream.write(encode_message(obj))
    stream.flush()


# --------------------------------------------------------------------------
# GitHub release parsing / self-update
# --------------------------------------------------------------------------

def parse_release(release: dict) -> dict:
    """Extract {version, tag, url} from a GitHub releases/latest response.

    `url` is the browser_download_url of the `yt-dlp.exe` asset (None if absent).
    """
    tag = str(release.get("tag_name", ""))
    url = None
    for asset in release.get("assets") or []:
        if asset.get("name") == ASSET_NAME:
            url = asset.get("browser_download_url")
            break
    return {"version": tag.lstrip("vV"), "tag": tag, "url": url}


def fetch_latest_release(url: str = GITHUB_LATEST_URL,
                         timeout: int = CHECK_UPDATE_TIMEOUT) -> dict:
    """GET the GitHub releases/latest JSON (User-Agent header is required)."""
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def download_file(url: str, dest) -> None:
    """Stream `url` to file `dest` (overwrites)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=300) as resp, open(dest, "wb") as fh:
        shutil.copyfileobj(resp, fh, length=1024 * 1024)


def replace_binary(new_path, target=YTDLP_PATH) -> None:
    """Atomically-ish replace `target` with `new_path` (Windows-safe).

    Renames the old binary to *.old, moves the new one in, deletes *.old.
    If the final move fails the old binary is RESTORED - a failed update must
    never leave the user with no yt-dlp.exe at all. A concurrent updater (the
    startup check runs in a DIFFERENT host process than a download-time
    check) may have already moved the old binary away between our exists()
    probe and our rename; that is not an error - just place ours directly.
    """
    new_path, target = Path(new_path), Path(target)
    if target.exists():
        old = target.with_name(target.name + ".old")
        try:
            os.remove(old)
        except FileNotFoundError:
            pass
        try:
            os.rename(target, old)
        except FileNotFoundError:
            # Another process already moved/removed it: nothing to keep or
            # restore. A single os.replace is atomic on Windows, so the
            # binary is never missing when we're done.
            os.replace(new_path, target)
            return
        try:
            os.replace(new_path, target)
        except OSError:
            # Put the working binary back before giving up.
            try:
                os.replace(old, target)
            except OSError:
                try:
                    os.rename(old, target)
                except OSError:
                    pass
            raise
        try:
            os.remove(old)
        except OSError:
            pass  # still in use by a running process; harmless
    else:
        os.replace(new_path, target)


def check_update(exe_path=YTDLP_PATH, fetch=None, downloader=None,
                 timeout=CHECK_UPDATE_TIMEOUT) -> dict:
    """Check GitHub for a newer yt-dlp release and self-update if needed.

    Returns {updated, from, to, error}. `fetch`/`downloader` are
    injectable for tests; `timeout` only applies to the built-in GitHub
    fetcher (the startup action is patient, the per-download check passes a
    short timeout so it can never meaningfully delay a download).
    """
    result = {"updated": False, "from": None, "to": None, "error": None}
    try:
        release = parse_release(fetch() if fetch is not None
                                else fetch_latest_release(timeout=timeout))
        result["to"] = release["version"]
        local = get_local_version(exe_path)
        result["from"] = local
        if not version_is_newer(release["version"], local):
            return result
        if not release["url"]:
            result["error"] = f"'{ASSET_NAME}' asset not found in latest release"
            return result
        exe = Path(exe_path)
        # Unique per process: the startup worker and a download-time check can
        # run at the same time in two host processes - a shared temp name would
        # let them corrupt each other's download.
        tmp = exe.with_name(f"{exe.name}.new.{os.getpid()}")
        try:
            (downloader if downloader is not None else download_file)(release["url"], tmp)
            if not tmp.exists() or tmp.stat().st_size <= MIN_BINARY_BYTES:
                result["error"] = "downloaded binary missing or smaller than 10 MB"
                return result
            replace_binary(tmp, exe)
            result["updated"] = True
        except Exception as exc:  # never crash the host over a failed update
            result["error"] = str(exc)
        finally:
            # Never leave a half-downloaded binary lying around.
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
    except Exception as exc:  # never crash the host over a failed update
        result["error"] = str(exc)
    return result


# --------------------------------------------------------------------------
# Download / probe
# --------------------------------------------------------------------------

def build_download_args(url: str, quality: str = "best", outdir=None,
                        exe_path=YTDLP_PATH) -> list:
    """Build the yt-dlp argv for a quality choice.

    quality: "best" | "audio" (m4a extraction) | "<height>p" (e.g. "1080p").
    """
    height = parse_quality_height(quality)
    if quality not in VALID_QUALITIES and height is None:
        raise ValueError(f"unknown quality {quality!r} (want best, audio, or <height>p)")
    outdir = Path(outdir) if outdir is not None else output_dir()
    args = [str(exe_path)]
    if quality == "audio":
        args += ["-f", "bestaudio", "-x", "--audio-format", "m4a"]
    elif height is not None:
        args += ["-f", f"bestvideo[height<={height}]+bestaudio/best",
                 "--merge-output-format", "mp4"]
    else:  # best
        args += ["-f", "bestvideo+bestaudio/best", "--merge-output-format", "mp4"]
    args += ["--newline", "--no-playlist", "-P", str(outdir), url]
    return args


PERCENT_RE = re.compile(r"\[download\]\s+([\d.]+)%")
DEST_RE = re.compile(r"\[(?:download|ExtractAudio)\] Destination: (.+)")
DONE_RE = re.compile(r"\[download\] (.+?) has already been downloaded")
MERGE_RE = re.compile(r'\[Merger\] Merging formats into "(.+)"')
WORK_RE = re.compile(r"\[(Merger|ExtractAudio|ffmpeg|Fixup)\]", re.IGNORECASE)
ERROR_RE = re.compile(r"^ERROR:\s*(.+)$")


def run_download(url: str, quality: str, send, exe_path=YTDLP_PATH,
                 outdir=None) -> int:
    """Run yt-dlp, streaming progress dicts to `send`. Returns exit code."""
    args = build_download_args(url, quality, outdir=outdir, exe_path=exe_path)
    Path(args[args.index("-P") + 1]).mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        creationflags=_creation_flags(),
    )
    percent = 0.0
    dest = None
    last_error = None
    last_line = None
    for line in (proc.stdout or []):
        line = line.rstrip("\r\n")
        if not line:
            continue
        last_line = line
        m = PERCENT_RE.search(line)
        if m:
            percent = float(m.group(1))
            send({"type": "progress", "percent": percent, "status": line})
        elif WORK_RE.search(line):
            send({"type": "progress", "percent": percent, "status": line})
        d = MERGE_RE.search(line) or DEST_RE.search(line) or DONE_RE.search(line)
        if d:
            dest = d.group(1).strip()
        em = ERROR_RE.match(line.strip())
        if em:
            last_error = em.group(1).strip()
    rc = proc.wait()
    if rc == 0:
        status = "complete"
    else:
        detail = last_error or last_line or "no error output"
        status = f"failed (exit {rc}): {detail}"
    send({"type": "done", "returncode": rc, "output": dest,
          "status": status, "error": last_error})
    return rc


def summarize_formats(info: dict) -> dict:
    """Turn `yt-dlp -J` output into a compact summary for the popup.

    Pure function (no subprocess) so it can be unit-tested.
    """
    formats = info.get("formats") or []
    heights = sorted({int(f["height"]) for f in formats if f.get("height")},
                     reverse=True)
    exts = sorted({f.get("ext") for f in formats if f.get("ext")})
    audio_only = any(
        (f.get("vcodec") in (None, "none")) and (f.get("acodec") not in (None, "none"))
        for f in formats
    )
    video_formats = [f for f in formats if f.get("height")]
    return {
        "title": info.get("title"),
        "duration": info.get("duration"),
        "heights": heights,
        "exts": exts,
        "audio_only": audio_only,
        "video_count": len(video_formats),
        "formats": [
            {
                "format_id": f.get("format_id"),
                "ext": f.get("ext"),
                "height": f.get("height"),
                "vcodec": f.get("vcodec"),
                "acodec": f.get("acodec"),
                "note": f.get("format_note"),
            }
            for f in formats
        ],
    }


def probe(url: str, exe_path=YTDLP_PATH) -> dict:
    """`yt-dlp -J` format listing summary for a URL."""
    proc = subprocess.run(
        [str(exe_path), "-J", "--no-playlist", url],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, creationflags=_creation_flags(),
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "yt-dlp probe failed").strip()[-500:])
    return summarize_formats(json.loads(proc.stdout))


# --------------------------------------------------------------------------
# Dispatch / main loop
# --------------------------------------------------------------------------

def handle_message(msg: dict) -> dict:
    """Synchronous one-shot actions (download is handled by main() itself)."""
    action = msg.get("action")
    if action == "version":
        return {"type": "version", "version": get_local_version()}
    if action == "check_update":
        return {"type": "update", **check_update()}
    if action == "probe":
        return {"type": "probe", **probe(msg["url"])}
    return {"type": "error", "error": f"unknown action: {action!r}"}


class _Sink:
    """Writes framed messages to the extension, tolerating a closed port.

    Closing the popup tears the port down while yt-dlp is still running. The
    child MUST keep having its stdout drained (otherwise it dies on a broken
    pipe and the download is lost), so after the first write failure we stop
    sending but keep reading the child until it finishes.
    """

    def __init__(self, stream):
        self.stream = stream
        self.connected = True

    def __call__(self, obj):
        if not self.connected:
            return
        try:
            write_message(self.stream, obj)
        except OSError:
            self.connected = False


def main(stdin=None, stdout=None) -> int:
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout.buffer
    while True:
        try:
            msg = read_message(stdin)
        except ValueError:
            return 1
        if msg is None:
            return 0  # Chrome closed the pipe
        sink = _Sink(stdout)
        try:
            if msg.get("action") == "download":
                # Per-download update check (AGENTS.md requirement): refresh
                # yt-dlp.exe before every download. Short timeout so a slow
                # or offline GitHub never delays the video, and ANY failure
                # here (exception, error result, race with the startup
                # updater in another host process) just skips the update —
                # the download always proceeds.
                try:
                    check_update(timeout=DOWNLOAD_UPDATE_TIMEOUT)
                except Exception:
                    pass  # the check must never stand between user and download
                run_download(msg["url"], msg.get("quality", "best"), sink)
            else:
                sink(handle_message(msg))
        except Exception as exc:
            sink({"type": "error", "error": str(exc)})


if __name__ == "__main__":
    sys.exit(main())
