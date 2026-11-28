# Project Context

**Project:** yt-dl-chrome
**Goal:** Build a Google Chrome (Manifest V3) extension in this workdir that downloads YouTube videos using the yt-dlp Windows binary (github.com/yt-dlp/yt-dlp). HARD TECHNICAL CONSTRAINT: a Chrome extension cannot exec native binaries directly — the download must go through a Chrome Native Messaging host (a small Python script or exe) that the extension invokes via chrome.runtime.sendNativeMessage / connectNative, and that host shells out to yt-dlp.exe. Scope: (1) extension/ — MV3 extension: popup UI on a YouTube page showing available formats/quality pick + download button, progress/status display, uses the current tab URL; (2) native host — registered via a host manifest JSON + .reg file under HKCU\Software\Google\Chrome\NativeMessagingHosts (provide install.ps1/install.bat that writes the correct absolute manifest path); host invokes yt-dlp.exe with sensible defaults (-f bestvideo+bestaudio/best merged to mp4, output to the user's Videos\yt-dlp folder) and streams progress back to the extension; (3) UPDATE CHECKER (explicit requirement): on extension startup (background service worker onStartup/onInstalled) and before each download, check https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest, compare tag_name against the local yt-dlp.exe version (yt-dlp --version); if newer (or binary missing), download the latest Windows x64 standalone binary yt-dlp.exe from that release into the tools/ dir and replace it; (4) README.md with load-unpacked + install instructions; (5) automated tests for the host logic (version compare, update-check parsing, native messaging framing). Verify what you claim: run the tests, and validate the manifest/JSON/registry files by parsing them.
**Status:** active

## Stop Condition

The project should stop when: Extension loads unpacked in Chrome; popup can trigger a download of a YouTube URL through the native messaging host which invokes yt-dlp.exe; startup update checker correctly detects the latest yt-dlp release tag via the GitHub API and downloads yt-dlp.exe when missing/outdated; install script registers the native host; automated tests pass; README complete.
If the stop condition appears to be met, the leader should raise a motion for the team to vote on whether to stop.

**Heartbeat Member:** leader (woken every 10 min)

## Team Members

| Profile Name | Role | Responsibilities |
|---|---|---|
| leader (heartbeat) | leader — Team Leader | Project management, discussion chair, heartbeat, task dispatch |
| developer | developer — Developer | Implementation, bug fixes, refactoring, dependency management |
| tester | tester — Tester | Test strategy, automated tests, bug verification, regression coverage |
| researcher | researcher — Researcher | Web research, library evaluation, trend analysis, information synthesis |

Assign tasks by role name (e.g. `assignee='developer'`). The system routes to the correct worker automatically.

**Last heartbeat:** 2026-11-28T05:14:37.699355+00:00

## Workflow

1. Check your assigned tasks with `agora_project_status` or `hermes kanban list`.
2. Use `kanban show <task_id>` to read task details.
3. **Developer:** after completing a task, if your team has a `reviewer`,
   use `kanban_request_review(task_id, summary="...")` to submit for code
   review (summary describes what was implemented + how it was verified).
   The reviewer is auto-spawned. If the reviewer requests changes, fix the
   findings and re-submit. If no `reviewer` on team, use `kanban complete`.
4. **Reviewer:** approve with `kanban complete`; reject with
   `kanban_request_changes(task_id, reason="concrete findings")` — the
   task routes back to the implementer automatically.
5. **All other roles:** use `kanban complete <task_id>` when done.
6. If blocked, use `kanban block <task_id>` with a clear explanation.
7. For design decisions that need team input, use `agora_raise_motion`.
8. **Never** use Python, terminal, or direct DB calls to manage tasks/motions.
   Always use agora tools (`agora_raise_motion`, `agora_create_task`, etc.).
