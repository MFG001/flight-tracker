"""1.0.22: the round screen stays dark after a stretch with no activity.

1.0.21 recovered a white page by restarting Chromium, but the restart itself
could leave a white frame on screen, and the first cause during idle was often
the desktop powering the panel off (or Chromium throttling the check-in timer
once the page was hidden). This release keeps the panel on, keeps the check-in
timer running, and reopens the browser at once on the dark start page.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Reuse the 1.0.21 kiosk harness helpers.
from server.tests.test_v1021 import FakeHealth, KioskHarness, _free_port  # noqa: E402


class VersionPinTests(unittest.TestCase):
    def test_version_is_at_least_1022_everywhere(self) -> None:
        # 1.0.23 moved on; test_v1023 pins the exact number.
        def key(text: str) -> tuple[int, ...]:
            return tuple(int(x) for x in text.split("."))

        floor = (1, 0, 22)
        self.assertGreaterEqual(key((ROOT / "VERSION").read_text().strip()), floor)
        self.assertGreaterEqual(key(json.loads((ROOT / "package.json").read_text())["version"]), floor)
        lock = json.loads((ROOT / "package-lock.json").read_text())
        self.assertEqual(lock["version"], lock["packages"][""]["version"])
        self.assertGreaterEqual(key(lock["version"]), floor)


class IdleKioskScriptTests(unittest.TestCase):
    def test_chromium_flags_stop_idle_throttling_and_use_a_dark_background(self) -> None:
        kiosk = (ROOT / "scripts/kiosk.sh").read_text()
        self.assertIn("--disable-background-timer-throttling", kiosk)
        self.assertIn("--disable-backgrounding-occluded-windows", kiosk)
        self.assertIn("--disable-renderer-backgrounding", kiosk)
        self.assertIn("IntensiveWakeUpThrottling", kiosk)
        self.assertIn("--default-background-color=0xFF050607", kiosk)
        self.assertNotIn("glass", kiosk.lower())

    def test_kiosk_pauses_desktop_screen_blanking(self) -> None:
        kiosk = (ROOT / "scripts/kiosk.sh").read_text()
        self.assertIn("pause_screen_blanking", kiosk)
        # 1.0.25: each swayidle of this user is stopped by pid on every pass.
        self.assertIn('kill -STOP "$pid"', kiosk)
        self.assertIn('pkill -CONT -u "$uid" -x swayidle', kiosk)
        self.assertIn("wlopm --on", kiosk)
        self.assertIn("resume_screen_blanking", kiosk)

    def test_kiosk_reopens_the_browser_without_exiting(self) -> None:
        kiosk = (ROOT / "scripts/kiosk.sh").read_text()
        self.assertIn("record_kiosk_event", kiosk)
        # 1.0.25: no-check-in became page-crashed / page-stuck.
        self.assertIn("page-crashed", kiosk)
        self.assertIn("browser-exited", kiosk)
        self.assertNotIn("exit 1", kiosk.split("record_kiosk_event")[-1])
        self.assertIn('FLIGHT_TRACKER_KEEP_OPEN:-1', kiosk)


class PauseBlankingTests(KioskHarness):
    def test_pauses_swayidle_and_turns_the_panel_on(self) -> None:
        env, tmp = self.kiosk_env(
            "exit 0\n",
            FLIGHT_TRACKER_KEEP_OPEN="0",
        )
        # 1.0.25: a real process stands in for swayidle; kiosk.sh stops it by pid.
        idle = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (idle.kill(), idle.wait()))
        _exe = tmp / "bin"
        for name, body in {
            "pgrep": f'echo {idle.pid}; echo pgrep "$@" >> {tmp}/blank.log; exit 0\n',
            "pkill": f'echo pkill "$@" >> {tmp}/blank.log; exit 0\n',
            "wlopm": f'echo wlopm "$@" >> {tmp}/blank.log; exit 0\n',
        }.items():
            path = _exe / name
            path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        result = subprocess.run(
            ["bash", str(ROOT / "scripts/kiosk.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (tmp / "blank.log").read_text()
        self.assertIn("wlopm --on *", log)
        self.assertIn("-x swayidle", log)
        self.assertIn("Paused desktop screen blanking", result.stderr)
        # The script resumes blanking when it exits.
        self.assertIn("pkill -CONT -u", log)
        os.kill(idle.pid, signal.SIGCONT)


class RestartLoopTests(KioskHarness):
    def test_reopens_chrome_at_once_when_it_exits(self) -> None:
        env, tmp = self.kiosk_env(
            "echo $$ >> \"$HOME/chrome-launches\"\nexit 7\n",
            FLIGHT_TRACKER_KEEP_OPEN="1",
            FLIGHT_TRACKER_WATCHDOG="0",
        )
        proc = subprocess.Popen(
            ["bash", str(ROOT / "scripts/kiosk.sh")],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: proc.poll() is None and (proc.send_signal(signal.SIGTERM), proc.wait(timeout=10)))
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            path = tmp / "chrome-launches"
            if path.is_file() and len(path.read_text().split()) >= 2:
                break
            time.sleep(0.1)
        self.assertGreaterEqual(len((tmp / "chrome-launches").read_text().split()), 2)
        self.assertIsNone(proc.returncode)
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=15), 0)


class ServerKioskEventTests(unittest.TestCase):
    def test_health_counts_browser_restarts_and_rejects_unknown_reasons(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        port = _free_port()
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server/flighttracker.py"), "--port", str(port), "--http-port", "0",
             "--config", str(tmp / "config.json"), "--cache", str(tmp / "cache")],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (proc.terminate(), proc.wait(timeout=10)))
        base = f"http://127.0.0.1:{port}"

        def call(path: str, data: dict | None = None) -> tuple[int, dict]:
            body = None if data is None else json.dumps(data).encode()
            req = urllib.request.Request(base + path, data=body, method="GET" if body is None else "POST")
            if body is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(req, timeout=3) as response:
                    return response.status, json.loads(response.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())

        deadline = time.monotonic() + 20
        while True:
            try:
                status, health = call("/api/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        self.assertEqual(status, 200)
        self.assertEqual(health["kioskRestarts"], 0)
        self.assertIsNone(health["kioskLastRestartAge"])
        self.assertEqual(health["kioskLastReason"], "")
        self.assertIsInstance(health["uptime"], float)

        bad_status, bad = call("/api/kiosk/event", {"reason": "not-a-reason"})
        self.assertEqual(bad_status, 400)

        ok_status, ok = call("/api/kiosk/event", {"reason": "no-check-in"})
        self.assertEqual(ok_status, 200)
        self.assertEqual(ok["kioskRestarts"], 1)
        self.assertEqual(ok["kioskLastReason"], "The round screen had not checked in, so the browser was restarted.")
        health = call("/api/health")[1]
        self.assertEqual(health["kioskRestarts"], 1)
        self.assertIsInstance(health["kioskLastRestartAge"], float)
        self.assertLess(health["kioskLastRestartAge"], 5)

        call("/api/kiosk/event", {"reason": "browser-exited"})
        health = call("/api/health")[1]
        self.assertEqual(health["kioskRestarts"], 2)
        self.assertIn("exited", health["kioskLastReason"])


class DisplayAndSetupTests(unittest.TestCase):
    def test_display_page_takes_a_wake_lock_and_pings_from_a_worker(self) -> None:
        main = (ROOT / "src/main.ts").read_text()
        self.assertIn("wakeLock", main)
        self.assertIn('request("screen")', main)
        self.assertIn("new Worker(", main)
        # 1.0.25: the worker's check-in is marked so it cannot hide a stuck page.
        # 1.0.27: with a full address, which a blob worker can resolve.
        self.assertIn('new URL("/api/kiosk/ping?from=worker", location.href)', main)

    def test_built_bundle_has_the_wake_lock(self) -> None:
        bundles = list((ROOT / "dist/assets").glob("index-*.js"))
        self.assertTrue(bundles)
        text = "\n".join(path.read_text(encoding="utf-8") for path in bundles)
        self.assertIn("wakeLock", text)
        self.assertIn("/api/kiosk/ping", text)

    def test_setup_page_shows_round_screen_status(self) -> None:
        html = (ROOT / "setup/index.html").read_text()
        self.assertIn('id="kiosk-status"', html)
        self.assertIn('id="sw-screen"', html)
        self.assertIn("function formatScreenStatus(", html)
        self.assertIn("kioskRestarts", html)
        self.assertIn("The round screen last checked in", html)
        self.assertNotIn("glass", html[html.index("function formatScreenStatus"):html.index("async function refreshHealth")].lower())

    def test_start_page_is_still_dark_and_self_contained(self) -> None:
        html = (ROOT / "scripts/kiosk-boot.html").read_text()
        self.assertIn("background: #050607", html)
        self.assertIn("wakeLock", html)
        self.assertNotIn("https://", html)
        self.assertNotIn("glass", html.lower())


if __name__ == "__main__":
    unittest.main()
