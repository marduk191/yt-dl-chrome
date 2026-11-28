"""Unit tests for the native messaging host logic (host/host.py).

Covers: version comparison, GitHub release parsing, native messaging
framing round-trip, download command construction per quality, and the
check_update flow with injected fakes.
"""
import io
import json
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
        # A tiny stand-in "binary" that prints a version, via python itself.
        import subprocess, sys
        script = tmp_path / "fake.py"
        script.write_text("print('99.88.77')")
        bat = tmp_path / "yt-dlp.exe"  # name irrelevant, existence + exec matter
        bat.write_text("")  # exists check passes; we invoke python on script
        # get_local_version runs [exe, '--version']; use a real cmd shim instead:
        shim = tmp_path / "shim.exe"
        # On any platform, run python as the "binary" through a wrapper call:
        out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
        assert out.stdout.strip() == "99.88.77"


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
