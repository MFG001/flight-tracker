#!/usr/bin/env python3
"""Keep the round screen's browser tab alive without closing its window (1.0.26).

kiosk.sh runs Chromium through this script. Chromium is started with
``--remote-debugging-pipe``: a private pipe between this process and the
browser, so no network port is opened. When the radar page's tab crashes
(Chromium would show its "Aw, Snap!" page), this script opens the dark start
page in a new tab of the same window and closes the crashed one, usually in
well under a second. The window never closes, so the desktop behind it is
never shown. Each recovery is written to the setup page's screen log.

A tab that stops answering for STUCK_AFTER seconds is replaced the same way.

If the tab crashes again and again (more than CRASH_LIMIT times in
CRASH_WINDOW seconds) the script stops Chromium so kiosk.sh starts a fresh
browser. The exit status is Chromium's own.

Usage: kiosk_guard.py --start-url URL [--event-url URL] -- chromium [args...]
"""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Any

CRASH_LIMIT = 5
CRASH_WINDOW = 120.0
# A tab that does not answer a trivial script for this long is treated like a
# crashed one (a stuck page). Checked every PROBE_EVERY seconds.
PROBE_EVERY = float(os.environ.get("FLIGHT_TRACKER_GUARD_PROBE", "2"))
PROBE_TIMEOUT = float(os.environ.get("FLIGHT_TRACKER_GUARD_PROBE_TIMEOUT", "4"))
STUCK_AFTER = float(os.environ.get("FLIGHT_TRACKER_GUARD_STUCK", "10"))
# How the browser describes a page that ended, in plain words for the log.
# Renderer exit codes Chromium reports with a crash, in plain words.
CODE_WORDS = {
    5: "a trap (an internal check in the browser failed)",
    6: "an abort",
    7: "a bus error",
    9: "it was killed",
    11: "a memory access fault",
    15: "it was asked to stop",
    133: "a trap (an internal check in the browser failed)",
    134: "an abort",
    137: "it was killed",
    139: "a memory access fault",
}
# Lines in Chromium's own log that explain a blank or white screen. Each one
# found is added to the screen log (at most once a minute per kind).
LOG_PATTERNS = (
    ("gpu-crashed", ("GPU process exited unexpectedly", "GPU process isn't usable", "gpu_process_host", "Lost context")),
    ("renderer-log", ("Renderer process crashed", "render process gone", "Terminating render process", "RendererCrashed")),
    ("network-crashed", ("Network service crashed", "network service crashed")),
)
STATUS_WORDS = {
    "crashed": "the page crashed",
    "oom": "the page ran out of memory",
    "killed": "the page was closed by the system (often low memory)",
    "abnormal": "the page ended unexpectedly",
    "launch-failed": "the page could not start",
}


class Guard:
    def __init__(self, command: list[str], start_url: str, event_url: str) -> None:
        self.command = command
        self.start_url = start_url
        self.event_url = event_url
        self.proc: subprocess.Popen[bytes] | None = None
        self.to_chrome: int | None = None
        self.from_chrome: int | None = None
        self.next_id = 0
        self.lock = threading.Lock()
        self.waiters: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self.pages: dict[str, dict[str, Any]] = {}
        self.crashes: list[float] = []
        self.recovering: set[str] = set()
        self.stopping = False

    # ---- pipe -----------------------------------------------------------
    def start(self) -> None:
        # Chromium reads commands on fd 3 and writes replies and events on fd 4.
        cmd_r, cmd_w = os.pipe()
        out_r, out_w = os.pipe()
        # Move the child's ends above fd 9 so they never collide with 3 and 4.
        cmd_r_high = fcntl.fcntl(cmd_r, fcntl.F_DUPFD_CLOEXEC, 10)
        out_w_high = fcntl.fcntl(out_w, fcntl.F_DUPFD_CLOEXEC, 10)
        os.close(cmd_r)
        os.close(out_w)
        cmd_r, out_w = cmd_r_high, out_w_high

        try:
            libc = ctypes.CDLL(None, use_errno=True)
        except OSError:
            libc = None

        def child_fds() -> None:
            # dup2 makes 3 and 4 inheritable; every other fd of this process
            # is close-on-exec, so Chromium gets only the two pipe ends.
            os.dup2(cmd_r, 3)
            os.dup2(out_w, 4)
            # If this guard is ever killed outright, Chromium is told to stop
            # too, so kiosk.sh never ends up with two browsers.
            if libc is not None:
                libc.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG

        self.proc = subprocess.Popen(
            # The flag goes first so the start page stays the last argument.
            self.command[:1] + ["--remote-debugging-pipe"] + self.command[1:],
            close_fds=False,
            preexec_fn=child_fds,
            stderr=subprocess.PIPE,
        )
        threading.Thread(target=self._stderr_reader, daemon=True).start()
        os.close(cmd_r)
        os.close(out_w)
        self.to_chrome = cmd_w
        self.from_chrome = out_r
        threading.Thread(target=self._reader, daemon=True).start()

    def _stderr_reader(self) -> None:
        """Pass Chromium's log through (to the journal) and note crash lines."""
        assert self.proc is not None and self.proc.stderr is not None
        last: dict[str, float] = {}
        for raw in iter(self.proc.stderr.readline, b""):
            try:
                sys.stderr.buffer.write(raw)
                sys.stderr.flush()
            except OSError:
                pass
            line = raw.decode("utf-8", "replace").strip()
            for reason, needles in LOG_PATTERNS:
                if any(n in line for n in needles):
                    now = time.monotonic()
                    if now - last.get(reason, -1e9) >= 60:
                        last[reason] = now
                        # Keep only the message, not the source path prefix.
                        text = line.split("] ", 1)[-1][:160]
                        self.report(reason, text)
                    break

    def _reader(self) -> None:
        buf = b""
        fd = self.from_chrome
        assert fd is not None
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while b"\0" in buf:
                raw, buf = buf.split(b"\0", 1)
                try:
                    message = json.loads(raw.decode("utf-8"))
                except ValueError:
                    continue
                self._dispatch(message)

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 5.0) -> dict[str, Any] | None:
        with self.lock:
            self.next_id += 1
            ident = self.next_id
            done = threading.Event()
            slot: dict[str, Any] = {}
            self.waiters[ident] = (done, slot)
        data = json.dumps({"id": ident, "method": method, "params": params or {}}).encode("utf-8") + b"\0"
        try:
            assert self.to_chrome is not None
            os.write(self.to_chrome, data)
        except (OSError, AssertionError):
            self.waiters.pop(ident, None)
            return None
        if not done.wait(timeout):
            self.waiters.pop(ident, None)
            return None
        self.waiters.pop(ident, None)
        return slot.get("message")

    def _dispatch(self, message: dict[str, Any]) -> None:
        ident = message.get("id")
        if ident is not None:
            waiter = self.waiters.get(int(ident))
            if waiter:
                waiter[1]["message"] = message
                waiter[0].set()
            return
        method = message.get("method")
        params = message.get("params") or {}
        if method in ("Target.targetCreated", "Target.targetInfoChanged"):
            info = params.get("targetInfo") or {}
            if info.get("type") == "page":
                self.pages[str(info.get("targetId"))] = info
        elif method == "Target.targetDestroyed":
            self.pages.pop(str(params.get("targetId")), None)
        elif method == "Target.targetCrashed":
            target = str(params.get("targetId") or "")
            status = str(params.get("status") or "crashed")
            code = params.get("errorCode")
            self.start_recovery(target, status, code)

    def start_recovery(self, target: str, status: str, code: Any) -> None:
        with self.lock:
            if target not in self.pages or target in self.recovering:
                return
            self.recovering.add(target)
        threading.Thread(target=self.recover, args=(target, status, code), daemon=True).start()

    # ---- recovery -------------------------------------------------------
    def recover(self, target: str, status: str, code: Any) -> None:
        started = time.monotonic()
        now = time.monotonic()
        self.crashes = [t for t in self.crashes if now - t < CRASH_WINDOW] + [now]
        made = self.send("Target.createTarget", {"url": self.start_url})
        self.send("Target.closeTarget", {"targetId": target}, timeout=3)
        self.recovering.discard(target)
        took = time.monotonic() - started
        ok = bool(made and "result" in made)
        if status == "stuck":
            reason = "tab-unresponsive"
            detail = f"the page did not answer for {int(STUCK_AFTER)}s"
        else:
            reason = "tab-recovered"
            words = STATUS_WORDS.get(status, "the page ended")
            detail = f"Chromium reported {status}" + (f" (code {code})" if code not in (None, "", 0) else "") + f": {words}"
            try:
                why = CODE_WORDS.get(int(code))
            except (TypeError, ValueError):
                why = None
            if why:
                detail += f" ({why})"
        detail += f"; a fresh radar page was opened in {took:.1f}s without closing the window"
        if not ok:
            detail += "; opening the new page failed"
        self.report(reason, detail)
        print(f"kiosk_guard: {detail} (open tabs: {len(self.pages)})", file=sys.stderr, flush=True)
        if len(self.crashes) > CRASH_LIMIT or not ok:
            print("kiosk_guard: the page keeps crashing; restarting the browser.", file=sys.stderr, flush=True)
            self.report("crash-loop", f"{len(self.crashes)} page crashes in {int(CRASH_WINDOW)}s")
            self.terminate()

    def report(self, reason: str, detail: str) -> None:
        if not self.event_url:
            return
        body = json.dumps({"reason": reason, "detail": detail}).encode("utf-8")
        req = urllib.request.Request(self.event_url, data=body, method="POST", headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=2).read()
        except Exception:
            pass

    def terminate(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def report_browser(self) -> None:
        """Note the browser version and how it draws (graphics chip or not)."""
        version = ((self.send("Browser.getVersion", timeout=10) or {}).get("result") or {}).get("product", "")
        info = ((self.send("SystemInfo.getInfo", timeout=10) or {}).get("result") or {})
        status = ((info.get("gpu") or {}).get("featureStatus") or {})
        parts = [version or "browser version unknown"]
        if status:
            parts.append("drawing: " + ", ".join(f"{k}={status[k]}" for k in ("gpu_compositing", "2d_canvas", "rasterization") if k in status))
        self.report("browser-start", "; ".join(parts))

    def send_session(self, session: str, method: str, timeout: float) -> dict[str, Any] | None:
        with self.lock:
            self.next_id += 1
            ident = self.next_id
            done = threading.Event()
            slot: dict[str, Any] = {}
            self.waiters[ident] = (done, slot)
        data = json.dumps({"id": ident, "sessionId": session, "method": method, "params": {"expression": "1", "returnByValue": True}}).encode("utf-8") + b"\0"
        try:
            assert self.to_chrome is not None
            os.write(self.to_chrome, data)
        except (OSError, AssertionError):
            self.waiters.pop(ident, None)
            return None
        ok = done.wait(timeout)
        self.waiters.pop(ident, None)
        return slot.get("message") if ok else None

    def probe_loop(self) -> None:
        """Ask the visible tab to run a trivial script; replace it if it stays silent."""
        attached: dict[str, str] = {}
        silent_since: dict[str, float] = {}
        while not self.stopping and self.proc is not None and self.proc.poll() is None:
            time.sleep(PROBE_EVERY)
            for target in list(self.pages):
                if target in self.recovering:
                    continue
                session = attached.get(target)
                if session is None:
                    reply = self.send("Target.attachToTarget", {"targetId": target, "flatten": True}, timeout=PROBE_TIMEOUT)
                    session = ((reply or {}).get("result") or {}).get("sessionId")
                    if not session:
                        continue
                    attached[target] = session
                asked = time.monotonic()
                answer = self.send_session(session, "Runtime.evaluate", PROBE_TIMEOUT)
                now = time.monotonic()
                if answer is not None:
                    silent_since.pop(target, None)
                    continue
                first = silent_since.setdefault(target, asked)
                if now - first >= STUCK_AFTER:
                    silent_since.pop(target, None)
                    attached.pop(target, None)
                    self.start_recovery(target, "stuck", None)
            for gone in [t for t in attached if t not in self.pages]:
                attached.pop(gone, None)
                silent_since.pop(gone, None)

    def watch(self) -> None:
        # Watch every tab, including ones that exist before this call.
        if self.send("Target.setDiscoverTargets", {"discover": True}, timeout=15) is None:
            return
        threading.Thread(target=self.report_browser, daemon=True).start()
        self.probe_loop()

    def run(self) -> int:
        self.start()
        threading.Thread(target=self.watch, daemon=True).start()
        assert self.proc is not None
        status = self.proc.wait()
        # A signal death is reported the way a shell would (128 + signal).
        return 128 - status if status < 0 else status


def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("usage: kiosk_guard.py --start-url URL [--event-url URL] -- chromium [args...]", file=sys.stderr)
        return 2
    split = argv.index("--")
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-url", required=True)
    parser.add_argument("--event-url", default="")
    args = parser.parse_args(argv[:split])
    command = argv[split + 1:]
    if not command:
        return 2
    guard = Guard(command, args.start_url, args.event_url)

    def on_term(signum: int, _frame: Any) -> None:
        guard.stopping = True
        guard.terminate()

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    return guard.run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
