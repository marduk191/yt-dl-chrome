"""Unit tests for the native messaging host logic (host/host.py).

Covers: version comparison, GitHub release parsing, native messaging
framing round-trip, download command construction per quality, and the
check_update flow with injected fakes.
"""
import inspect
import io
import json
import os
import struct
import subprocess
import sys
import types
from pathlib import Path

import pytest

import host


# ---------------------------------------------------------------- version

class TestVersionCompare:
    def test_newer_minor_digit_wins_numerically(self):
        # 1.2.10 > 1.2.3 (string compare would get this backwards)
        assert host.version_is_newer("1.2.10", "1.2.3") is True
        assert host.version_is_newer("1.2.3", "1.2.10") is False

    def test_equal_versions_not_newer(self):
        assert host.version_is_newer("2026.1.1", "2026.1.1") is False

    def test_leading_v_tolerated(self):
        assert host.version_is_newer("v1.10.0", "1.9.9") is True
        assert host.version_is_newer("v1.9.9", "v1.10.0") is False

    def test_short_and_junk_versions(self):
        assert host.parse_version("1.2") == (1, 2, 0)
        assert host.parse_version("2026.01.01.1.dev") > (2026, 1, 0)

    def test_missing_binary_reports_zero_version(self, tmp_path):
        assert host.get_local_version(tmp_path / "nope.exe") == "0.0.0"

    def test_local_version_reads_exe_stdout(self, tmp_path):
        # Runs the REAL function against a real executable: python's --version.
        out = host.get_local_version(sys.executable)
        assert out.startswith("Python"), out
        assert host.parse_version(out) >= (3, 0)


# ---------------------------------------------------------------- framing

class TestFraming:
    def test_round_trip_single(self):
        msg = {"action": "check_update", "nested": {"a": [1, 2, "ü"]}}
        buf = io.BytesIO(host.encode_message(msg))
        assert host.read_message(buf) == msg

    def test_round_trip_multiple(self):
        msgs = [{"n": i} for i in range(5)]
        buf = io.BytesIO(b"".join(host.encode_message(m) for m in msgs))
        got = []
        while True:
            m = host.read_message(buf)
            if m is None:
                break
            got.append(m)
        assert got == msgs

    def test_length_prefix_is_little_endian(self):
        data = host.encode_message({"a": 1})
        payload = json.dumps({"a": 1}).encode("utf-8")
        assert data[:4] == struct.pack("<I", len(payload))
        assert data[4:] == payload

    def test_clean_eof_returns_none(self):
        assert host.read_message(io.BytesIO(b"")) is None

    def test_truncated_frame_raises(self):
        buf = io.BytesIO(struct.pack("<I", 100) + b"short")
        with pytest.raises(ValueError):
            host.read_message(buf)

    def test_zero_length_raises(self):
        with pytest.raises(ValueError):
            host.read_message(io.BytesIO(struct.pack("<I", 0)))

    def test_write_message_emits_framed_json(self):
        out = io.BytesIO()
        host.write_message(out, {"ok": True})
        out.seek(0)
        assert host.read_message(out) == {"ok": True}


# ---------------------------------------------------------------- release parsing

RELEASE_FIXTURE = {
    "tag_name": "2026.11.20",
    "name": "Print releases",
    "assets": [
        {"name": "yt-dlp.tar.gz",
         "browser_download_url": "https://example/yt-dlp.tar.gz"},
        {"name": "yt-dlp.exe",
         "browser_download_url": "https://example/yt-dlp.exe"},
        {"name": "yt-dlp_windows_amd64.zip",
         "browser_download_url": "https://example/yt-dlp_windows_amd64.zip"},
    ],
}


class TestReleaseParsing:
    def test_picks_exe_asset_url_and_version(self):
        r = host.parse_release(RELEASE_FIXTURE)
        assert r["version"] == "2026.11.20"
        assert r["url"] == "https://example/yt-dlp.exe"

    def test_missing_asset_yields_none_url(self):
        r = host.parse_release({"tag_name": "v1.0.0",
                                "assets": [{"name": "other",
                                            "browser_download_url": "u"}]})
        assert r["url"] is None
        assert r["version"] == "1.0.0"

    def test_no_assets_key(self):
        r = host.parse_release({"tag_name": "1.0.0"})
        assert r == {"version": "1.0.0", "tag": "1.0.0", "url": None}


# ---------------------------------------------------------------- download args

class TestDownloadArgs:
    OUT = "/tmp/out"

    def _find(self, args, flag):
        return args[args.index(flag) + 1]

    def test_best(self):
        a = host.build_download_args("http://x/v", "best", outdir=self.OUT)
        assert self._find(a, "-f") == "bestvideo+bestaudio/best"
        assert "--merge-output-format" in a

    def test_1080p(self):
        a = host.build_download_args("http://x/v", "1080p", outdir=self.OUT)
        assert self._find(a, "-f") == "bestvideo[height<=1080]+bestaudio/best"

    def test_720p(self):
        a = host.build_download_args("http://x/v", "720p", outdir=self.OUT)
        assert self._find(a, "-f") == "bestvideo[height<=720]+bestaudio/best"

    def test_audio_only(self):
        a = host.build_download_args("http://x/v", "audio", outdir=self.OUT)
        assert self._find(a, "-f") == "bestaudio"
        assert "-x" in a
        assert self._find(a, "--audio-format") == "m4a"
        assert "--merge-output-format" not in a

    def test_common_flags_and_url_last(self):
        for q in host.VALID_QUALITIES:
            a = host.build_download_args("http://x/v", q, outdir=self.OUT)
            assert "--newline" in a and "--no-playlist" in a
            # Path() normalises separators on Windows; compare canonically.
            import pathlib
            assert pathlib.PurePath(self._find(a, "-P")) == pathlib.PurePath(self.OUT)
            assert a[-1] == "http://x/v"

    def test_unknown_quality_rejected(self):
        with pytest.raises(ValueError):
            host.build_download_args("http://x/v", "4k", outdir=self.OUT)

    def test_default_outdir_falls_back_to_downloads(self, monkeypatch, tmp_path):
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        broken_reg = types.ModuleType("winreg")
        broken_reg.HKEY_CURRENT_USER = 1
        def _raise(*a, **k):
            raise OSError("no registry")
        broken_reg.OpenKey = _raise
        monkeypatch.setitem(sys.modules, "winreg", broken_reg)
        a = host.build_download_args("http://x/v", "best")
        assert self._find(a, "-P") == str(tmp_path / "Downloads")

    @pytest.mark.skipif(os.name != "nt",
                        reason="Windows-only: simulates the User Shell Folders registry")
    def test_default_outdir_uses_registry_downloads(self, monkeypatch, tmp_path):
        # Simulates a redirected/OneDrive Downloads folder via User Shell Folders.
        fake_reg = types.ModuleType("winreg")
        fake_reg.HKEY_CURRENT_USER = 1
        class _Key:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        fake_reg.OpenKey = lambda *a, **k: _Key()
        fake_reg.QueryValueEx = lambda key, name: (str(tmp_path / "DL"), 1)
        monkeypatch.setitem(sys.modules, "winreg", fake_reg)
        a = host.build_download_args("http://x/v", "best")
        assert self._find(a, "-P") == str(tmp_path / "DL")


# ---------------------------------------------------------------- progress parsing

class TestProgressParsing:
    def test_percent_regex(self):
        m = host.PERCENT_RE.search(
            "[download]  45.3% of  12.34MiB at  5.00MiB/s ETA 00:02")
        assert m and float(m.group(1)) == 45.3

    def test_destination_regex(self):
        m = host.DEST_RE.search("[download] Destination: C:\\V\\vid.mp4")
        assert m and m.group(1) == "C:\\V\\vid.mp4"

    def test_extract_audio_destination_regex(self):
        m = host.DEST_RE.search("[ExtractAudio] Destination: C:\\V\\vid.m4a")
        assert m and m.group(1) == "C:\\V\\vid.m4a"

    def test_merge_regex_wins_for_final_output(self):
        m = host.MERGE_RE.search(
            '[Merger] Merging formats into "C:\\V\\vid [id].mp4"')
        assert m and m.group(1) == "C:\\V\\vid [id].mp4"


# ---------------------------------------------------------------- check_update

class TestCheckUpdate:
    def _exe(self, tmp_path, version_output=None):
        """Create a fake local binary; version_output None => missing file."""
        exe = tmp_path / "yt-dlp.exe"
        if version_output is not None:
            exe.write_text(version_output)
        return exe

    def test_updates_when_newer(self, tmp_path, monkeypatch):
        exe = self._exe(tmp_path)  # missing -> local 0.0.0
        calls = {}

        def downloader(url, dest):
            calls["url"] = url
            import pathlib
            pathlib.Path(dest).write_bytes(b"\0" * (11 * 1024 * 1024))

        res = host.check_update(exe_path=exe,
                                fetch=lambda: RELEASE_FIXTURE,
                                downloader=downloader)
        assert res == {"updated": True, "from": "0.0.0",
                       "to": "2026.11.20", "error": None}
        assert calls["url"] == "https://example/yt-dlp.exe"
        assert exe.exists()  # binary replaced into place

    def test_no_update_when_current(self, tmp_path, monkeypatch):
        exe = self._exe(tmp_path)
        monkeypatch.setattr(host, "get_local_version",
                            lambda p=None: "2026.11.20")
        res = host.check_update(exe_path=exe,
                                fetch=lambda: RELEASE_FIXTURE,
                                downloader=lambda u, d: pytest.fail("should not download"))
        assert res["updated"] is False and res["error"] is None

    def test_small_download_rejected(self, tmp_path):
        exe = self._exe(tmp_path)

        def downloader(url, dest):
            import pathlib
            pathlib.Path(dest).write_bytes(b"tiny")

        res = host.check_update(exe_path=exe,
                                fetch=lambda: RELEASE_FIXTURE,
                                downloader=downloader)
        assert res["updated"] is False
        assert "10 MB" in res["error"]

    def test_network_error_reported_not_raised(self, tmp_path):
        exe = self._exe(tmp_path)

        def boom():
            raise RuntimeError("HTTP 403")

        res = host.check_update(exe_path=exe, fetch=boom)
        assert res["updated"] is False and "HTTP 403" in res["error"]

    def test_replace_binary_renames_old(self, tmp_path):
        target = tmp_path / "yt-dlp.exe"
        target.write_text("old")
        new = tmp_path / "yt-dlp.exe.new"
        new.write_text("new")
        host.replace_binary(new, target)
        assert target.read_text() == "new"
        assert not new.exists()
        assert not (tmp_path / "yt-dlp.exe.old").exists()


# ---------------------------------------------------------------- dispatch

class TestDispatch:
    def test_version_action(self, monkeypatch):
        monkeypatch.setattr(host, "get_local_version", lambda p=None: "1.2.3")
        assert host.handle_message({"action": "version"}) == {
            "type": "version", "version": "1.2.3"}

    def test_unknown_action(self):
        r = host.handle_message({"action": "frobnicate"})
        assert r["type"] == "error" and "frobnicate" in r["error"]

    def test_main_loop_processes_framed_requests(self, monkeypatch):
        monkeypatch.setattr(host, "get_local_version", lambda p=None: "7.7.7")
        stdin = io.BytesIO(host.encode_message({"action": "version"}))
        stdout = io.BytesIO()
        assert host.main(stdin, stdout) == 0
        stdout.seek(0)
        assert host.read_message(stdout) == {"type": "version", "version": "7.7.7"}


# ------------------------------------------------- end-to-end framing (subprocess)
@pytest.mark.skipif(os.name != "nt",
                    reason="Windows-only: the host entry is a .cmd wrapper")
class TestSubprocessFraming:
    """Chrome-style round-trip through the real host_entry.cmd wrapper."""

    ENTRY = Path(__file__).resolve().parent.parent / "host" / "host_entry.cmd"

    def _round_trip(self, proc, msg):
        proc.stdin.write(host.encode_message(msg))
        proc.stdin.flush()
        hdr = proc.stdout.read(4)
        assert len(hdr) == 4, "short length prefix"
        (ln,) = struct.unpack("<I", hdr)
        assert 0 < ln < 16 * 1024 * 1024, f"implausible frame length {ln}"
        body = proc.stdout.read(ln)
        assert len(body) == ln, "truncated frame body"
        return json.loads(body)

    def test_version_round_trip_through_host_entry(self):
        assert self.ENTRY.exists(), self.ENTRY
        proc = subprocess.Popen(
            ["cmd", "/c", str(self.ENTRY)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            expected = {"type": "version", "version": host.get_local_version()}
            got = self._round_trip(proc, {"action": "version"})
            assert got == expected
            # the loop keeps framing across requests on one connection
            assert self._round_trip(proc, {"action": "version"}) == expected
            # unknown action -> well-framed error, loop survives
            err = self._round_trip(proc, {"action": "frobnicate"})
            assert err["type"] == "error" and "frobnicate" in err["error"]
        finally:
            proc.stdin.close()
            try:
                assert proc.wait(timeout=15) == 0
            finally:
                proc.kill()


# ------------------------------------------------- regression tests (audit round 1)

class TestUpdateSafety:
    """Every bug found in the audit gets a test that feeds the FAILURE case."""

    def test_failed_replace_restores_working_binary(self, tmp_path, monkeypatch):
        # Bug: replace_binary deleted the old binary even when the final move
        # failed, leaving the user with NO yt-dlp.exe at all.
        target = tmp_path / "yt-dlp.exe"
        target.write_text("old working binary")
        new = tmp_path / "yt-dlp.exe.new"
        new.write_text("new binary")

        def boom(src, dst):
            raise OSError(5, "Access is denied", str(dst))

        monkeypatch.setattr(host.os, "replace", boom)
        with pytest.raises(OSError):
            host.replace_binary(new, target)
        assert target.exists(), "working binary was destroyed by a failed update"
        assert target.read_text() == "old working binary"

    def test_failed_download_leaves_no_partial_binary(self, tmp_path):
        # Bug: a half-downloaded yt-dlp.exe.new was left in tools/ forever.
        exe = tmp_path / "yt-dlp.exe"

        def flaky(url, dest):
            Path(dest).write_bytes(bytes(3 * 1024 * 1024))
            raise RuntimeError("connection reset")

        res = host.check_update(exe_path=exe, fetch=lambda: RELEASE_FIXTURE,
                                downloader=flaky)
        assert res["updated"] is False and "connection reset" in res["error"]
        leftovers = [p.name for p in tmp_path.iterdir() if ".new" in p.name]
        assert leftovers == [], f"partial download left behind: {leftovers}"

    def test_temp_name_is_unique_per_process(self, tmp_path):
        # Bug: startup check and download-time check (two host processes) shared
        # one yt-dlp.exe.new and could corrupt each other's download.
        exe = tmp_path / "yt-dlp.exe"
        seen = []

        def downloader(url, dest):
            seen.append(Path(dest).name)

        host.check_update(exe_path=exe, fetch=lambda: RELEASE_FIXTURE,
                          downloader=downloader)
        assert seen and str(os.getpid()) in seen[0]
        assert ".new." in seen[0]

    def test_successful_update_still_works(self, tmp_path):
        exe = tmp_path / "yt-dlp.exe"

        def downloader(url, dest):
            Path(dest).write_bytes(bytes(11 * 1024 * 1024))

        res = host.check_update(exe_path=exe, fetch=lambda: RELEASE_FIXTURE,
                                downloader=downloader)
        assert res["updated"] is True
        assert exe.exists() and exe.stat().st_size == 11 * 1024 * 1024
        assert [p.name for p in tmp_path.iterdir() if ".new" in p.name] == []


class TestPerDownloadUpdateCheck:
    """main()'s download path runs check_update() FIRST (AGENTS.md spec):
    short timeout, and a failed check never blocks the download."""

    DOWNLOAD_MSG = {"action": "download", "url": "https://youtu.be/x",
                    "quality": "720p"}

    def _run_main(self, msg=None):
        stdin = io.BytesIO(host.encode_message(msg or self.DOWNLOAD_MSG))
        stdout = io.BytesIO()
        rc = host.main(stdin, stdout)
        stdout.seek(0)
        return rc, stdout

    def test_update_check_runs_before_download_with_short_timeout(self, monkeypatch):
        events = []

        def fake_check(*args, **kwargs):
            events.append(("check", kwargs))
            return {"updated": False, "from": "1.0", "to": "1.0", "error": None}

        def fake_download(url, quality, send, **kwargs):
            events.append(("download", url, quality))
            send({"type": "done", "returncode": 0})
            return 0

        monkeypatch.setattr(host, "check_update", fake_check)
        monkeypatch.setattr(host, "run_download", fake_download)
        rc, stdout = self._run_main()
        assert rc == 0
        assert [e[0] for e in events] == ["check", "download"]
        # The download-time check uses the SHORT timeout ...
        assert events[0][1] == {"timeout": host.DOWNLOAD_UPDATE_TIMEOUT}
        assert host.DOWNLOAD_UPDATE_TIMEOUT <= 10, "download check must stay short"
        # ... and the video download still runs with the right args.
        assert events[1][1:] == ("https://youtu.be/x", "720p")
        assert host.read_message(stdout) == {"type": "done", "returncode": 0}

    def test_check_update_exception_never_blocks_download(self, monkeypatch):
        # Belt-and-braces: even if check_update itself raises, main() must
        # still run the download.
        def boom(*args, **kwargs):
            raise RuntimeError("GitHub exploded")

        downloaded = []

        def fake_download(url, quality, send, **kwargs):
            downloaded.append(url)
            send({"type": "done", "returncode": 0})
            return 0

        monkeypatch.setattr(host, "check_update", boom)
        monkeypatch.setattr(host, "run_download", fake_download)
        rc, stdout = self._run_main()
        assert rc == 0
        assert downloaded == ["https://youtu.be/x"]
        assert host.read_message(stdout)["type"] == "done"

    def test_real_check_update_network_failure_still_downloads(self, monkeypatch):
        # Real check_update + dead network: the error is swallowed into the
        # result dict and the download proceeds.
        def dead_fetch(url=host.GITHUB_LATEST_URL, timeout=None):
            raise OSError("The operation timed out")

        monkeypatch.setattr(host, "fetch_latest_release", dead_fetch)
        downloaded = []

        def fake_download(url, quality, send, **kwargs):
            downloaded.append(url)
            send({"type": "done", "returncode": 0})
            return 0

        monkeypatch.setattr(host, "run_download", fake_download)
        rc, stdout = self._run_main()
        assert rc == 0
        assert downloaded == ["https://youtu.be/x"]
        assert host.read_message(stdout)["type"] == "done"

    def test_download_path_real_check_updates_binary_then_downloads(self, tmp_path, monkeypatch):
        # Integration: real check_update against a fake GitHub. The new
        # binary must be in place BEFORE run_download spawns it. Note:
        # check_update's default exe_path is bound at def time, so we wrap
        # the function to redirect at a tmp exe - monkeypatching
        # host.YTDLP_PATH alone would NOT change the default.
        tmp_exe = tmp_path / "yt-dlp.exe"
        monkeypatch.setattr(host, "get_local_version", lambda p=None: "2025.01.01")
        monkeypatch.setattr(host, "fetch_latest_release",
                            lambda url=host.GITHUB_LATEST_URL, timeout=None: RELEASE_FIXTURE)
        binary_urls = []

        def fake_download_file(url, dest):
            binary_urls.append(url)
            Path(dest).write_bytes(bytes(11 * 1024 * 1024))

        monkeypatch.setattr(host, "download_file", fake_download_file)
        events = []
        real_check_update = host.check_update

        def spy(exe_path=host.YTDLP_PATH, **kwargs):
            events.append(("check", kwargs))
            return real_check_update(exe_path=tmp_exe, **kwargs)

        monkeypatch.setattr(host, "check_update", spy)

        def fake_run(url, quality, send, **kwargs):
            events.append(("download", url))
            send({"type": "done", "returncode": 0})
            return 0

        monkeypatch.setattr(host, "run_download", fake_run)
        rc, stdout = self._run_main()
        assert rc == 0
        assert [e[0] for e in events] == ["check", "download"]
        assert events[0][1] == {"timeout": host.DOWNLOAD_UPDATE_TIMEOUT}
        assert binary_urls == ["https://example/yt-dlp.exe"]
        assert tmp_exe.exists(), "new binary must be in place before download"
        leftover = [p.name for p in tmp_path.iterdir() if ".new" in p.name]
        assert leftover == [], f"temp download left behind: {leftover}"
        assert host.read_message(stdout)["type"] == "done"

    def test_startup_action_keeps_patient_default_timeout(self, monkeypatch):
        # The explicit "check_update" action (startup worker) must NOT get
        # the short download timeout - it is fire-and-forget, so patient.
        seen = {}

        def fake_fetch(url=host.GITHUB_LATEST_URL, timeout=None):
            seen["timeout"] = timeout
            return RELEASE_FIXTURE

        monkeypatch.setattr(host, "fetch_latest_release", fake_fetch)
        monkeypatch.setattr(host, "get_local_version", lambda p=None: "2026.11.20")
        res = host.handle_message({"action": "check_update"})
        assert res["type"] == "update" and res["updated"] is False
        default_timeout = inspect.signature(host.check_update).parameters["timeout"].default
        assert seen["timeout"] == default_timeout
        assert default_timeout > host.DOWNLOAD_UPDATE_TIMEOUT

    def test_replace_binary_tolerates_concurrent_updater(self, tmp_path, monkeypatch):
        # Race: the startup check (a DIFFERENT host process) renames the
        # binary away between our exists() probe and our rename. That must
        # not fail the update - place the new binary directly instead.
        target = tmp_path / "yt-dlp.exe"
        target.write_text("old")
        new = tmp_path / "yt-dlp.exe.new"
        new.write_text("new")
        calls = {"n": 0}
        real_rename = os.rename

        def flaky_rename(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                raise FileNotFoundError(2, "The system cannot find the file specified.",
                                        str(src))
            real_rename(src, dst)

        monkeypatch.setattr(host.os, "rename", flaky_rename)
        host.replace_binary(new, target)
        assert target.read_text() == "new"
        assert not new.exists()


class TestDownloadErrorReporting:
    def test_error_text_is_surfaced(self, monkeypatch):
        # Bug: a failed download reported only "failed (exit 1)" - the user
        # never saw WHY (e.g. "Video unavailable").
        class FakeProc:
            def __init__(self, lines, rc):
                self.stdout = io.StringIO("".join(l + "\n" for l in lines))
                self._rc = rc

            def wait(self):
                return self._rc

        lines = [
            "[youtube] Extracting URL: https://youtu.be/x",
            "ERROR: [youtube] x: Video unavailable",
        ]
        monkeypatch.setattr(host.subprocess, "Popen",
                            lambda *a, **k: FakeProc(lines, 1))
        sent = []
        rc = host.run_download("https://youtu.be/x", "best", sent.append,
                               exe_path="yt-dlp.exe", outdir="/tmp/audit-out")
        done = [m for m in sent if m.get("type") == "done"][0]
        assert rc == 1
        assert "Video unavailable" in done["status"]
        assert done["error"] == "[youtube] x: Video unavailable"


class TestFramingEdgeCases:
    def test_message_split_across_reads(self):
        # Chrome can deliver a frame in several pipe reads.
        data = host.encode_message({"action": "version", "pad": "x" * 100})

        class Chunked:
            def __init__(self, data, size):
                self.data = data
                self.size = size
                self.pos = 0

            def read(self, n):
                chunk = self.data[self.pos:self.pos + min(self.size, n)]
                self.pos += len(chunk)
                return chunk

        assert host.read_message(Chunked(data, 3))["action"] == "version"

    def test_oversized_length_prefix_rejected(self):
        header = struct.pack("<I", host.MAX_MESSAGE_BYTES + 1)
        with pytest.raises(ValueError):
            host.read_message(io.BytesIO(header))


class TestSink:
    def test_sink_survives_closed_port(self):
        # Closing the popup must not kill the download: the sink stops
        # sending but the child keeps running.
        class DeadStream:
            def write(self, data):
                raise OSError(22, "Invalid argument")

            def flush(self):
                raise OSError(22, "Invalid argument")

        sink = host._Sink(DeadStream())
        sink({"type": "progress", "percent": 1})   # must not raise
        assert sink.connected is False
        sink({"type": "done", "returncode": 0})     # no-op, still must not raise


# ------------------------------------------------- real format list (popup probe)

class TestQualityHeights:
    """The popup offers the resolutions the video actually has."""

    def test_parse_quality_height(self):
        assert host.parse_quality_height("1080p") == 1080
        assert host.parse_quality_height("720p") == 720
        assert host.parse_quality_height("480p") == 480
        assert host.parse_quality_height("2160p") == 2160
        assert host.parse_quality_height("best") is None
        assert host.parse_quality_height("audio") is None
        assert host.parse_quality_height("4k") is None

    def test_arbitrary_height_builds_selector(self):
        args = host.build_download_args("http://x/v", "480p", outdir="/tmp/audit-out")
        assert args[args.index("-f") + 1] == "bestvideo[height<=480]+bestaudio/best"
        assert "--merge-output-format" in args

    def test_still_rejects_nonsense_quality(self):
        with pytest.raises(ValueError):
            host.build_download_args("http://x/v", "4k", outdir="/tmp/audit-out")
        with pytest.raises(ValueError):
            host.build_download_args("http://x/v", "1080", outdir="/tmp/audit-out")


class TestSummarizeFormats:
    INFO = {
        "title": "T",
        "duration": 125,
        "formats": [
            {"format_id": "137", "ext": "mp4", "height": 1080,
             "vcodec": "avc1", "acodec": "none"},
            {"format_id": "136", "ext": "mp4", "height": 720,
             "vcodec": "avc1", "acodec": "none"},
            {"format_id": "140", "ext": "m4a", "height": None,
             "vcodec": "none", "acodec": "mp4a"},
        ],
    }

    def test_heights_sorted_desc_and_audio_flag(self):
        s = host.summarize_formats(self.INFO)
        assert s["heights"] == [1080, 720]
        assert s["audio_only"] is True
        assert s["exts"] == ["m4a", "mp4"]
        assert s["title"] == "T"
        assert s["duration"] == 125
        assert s["video_count"] == 2
        assert len(s["formats"]) == 3

    def test_no_formats_is_not_an_error(self):
        s = host.summarize_formats({})
        assert s["heights"] == []
        assert s["audio_only"] is False
        assert s["formats"] == []
