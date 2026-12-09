"""1.0.27: the radar page restarted every 49 minutes; installs looked stuck.

A screen log on 1.0.25 showed 14 restarts in one day, each one after
the page had been up 2920-2926 s, reported as a crashed or blank page. The
page's worker check-in never reached the server (a worker made from a blob
cannot resolve "/api/..."), so the watchdog's "crashed" only meant "the page
itself did not check in for 15 s". 1.0.27 fixes the worker address, stops
polls from piling up, slows the 160 ms bezel poll, and logs why check-ins
stopped. The install of 1.0.26 also looked stuck at about 80%: the Software
card stopped asking after 3 minutes, and an install cut off after unpacking
could never be retried. Those are fixed for updates from 1.0.27 on.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from server.tests.test_v1021 import KioskHarness  # noqa: E402
from server.tests.test_v1025 import FakeServer  # noqa: E402
from server.tests import test_updater as tu  # noqa: E402


class PageTests(unittest.TestCase):
    main = (ROOT / "src/main.ts").read_text()

    def test_worker_check_in_uses_a_full_address(self) -> None:
        self.assertIn('new URL("/api/kiosk/ping?from=worker", location.href).href', self.main)
        self.assertNotIn("fetch('/api/kiosk/ping?from=worker'", self.main)

    def test_bezel_poll_is_slower_and_polls_never_pile_up(self) -> None:
        self.assertIn("const CONTROLS_POLL_MS = 250;", self.main)
        self.assertNotIn(", 160);", self.main)
        self.assertNotIn("window.setInterval(() => void poll", self.main)
        for task in ("pollAircraft", "pollControls", "pollWifi", "pollSharedConfig", "pollWeather"):
            self.assertRegex(self.main, rf"every\(\w+, {task}\);")
        self.assertIn("if (inFlight.has(task))", self.main)
        self.assertIn('fetchOk("/api/controls", 3000)', self.main)

    def test_check_ins_carry_why_they_stopped(self) -> None:
        for key in ('q.set("fail"', 'q.set("gap"', 'q.set("skips"', 'q.set("err"'):
            self.assertIn(key, self.main)
        self.assertIn("fetchOk(pingUrl(), 2500)", self.main)

    def test_built_page_has_the_worker_fix(self) -> None:
        bundle = next((ROOT / "dist/assets").glob("index-*.js")).read_text()
        self.assertIn("/api/kiosk/ping?from=worker", bundle)
        self.assertIn("location.href", bundle)


class ServerTests(unittest.TestCase):
    def app(self):
        sys.path.insert(0, str(ROOT / "server"))
        import flighttracker  # noqa: PLC0415
        return flighttracker

    def test_restart_detail_says_why_check_ins_stopped(self) -> None:
        ft = self.app()
        app = ft.App.__new__(ft.App)
        app.kiosk_seen = time.monotonic() - 17
        app.kiosk_worker_seen = None
        app.kiosk_page = {}
        app._oom_seen = None
        app.note_kiosk_ping({"from": ["main"], "heap": ["3.4"], "up": ["2923"], "frame": ["0.1"],
                             "fail": ["4"], "err": ["AbortError: signal is aborted"], "skips": ["12"]})
        app.kiosk_seen = time.monotonic() - 17
        text = app._event_detail("page-crashed", "")
        self.assertIn("page had been up 2923s", text)
        self.assertIn("last check-in 17", text)
        self.assertIn("worker never checked in", text)
        self.assertIn("4 check-ins had failed (AbortError", text)
        self.assertIn("12 slow polls skipped", text)

    def test_version_is_at_least_1027_everywhere(self) -> None:
        version = (ROOT / "VERSION").read_text().strip()
        self.assertGreaterEqual(tuple(int(p) for p in version.split(".")), (1, 0, 27))
        self.assertEqual(json.loads((ROOT / "package.json").read_text())["version"], version)
        lock = json.loads((ROOT / "package-lock.json").read_text())
        self.assertEqual((lock["version"], lock["packages"][""]["version"]), (version, version))
        self.assertIn(f"FlightTracker/{version} ", (ROOT / "server/flighttracker.py").read_text())
        self.assertIn("guard-off", self.app().App.KIOSK_NOTES)


class SetupPageTests(unittest.TestCase):
    page = (ROOT / "setup/index.html").read_text()

    def test_software_card_keeps_asking_until_the_install_ends(self) -> None:
        self.assertNotIn("No answer from the update after 3 minutes", self.page)
        self.assertIn("swPoll = setInterval(pollSoftware, 5000);", self.page)

    def test_unpack_progress_moves_the_bar(self) -> None:
        self.assertIn('info.stage === "verifying" && info.files > 0', self.page)

    def test_round_screen_waits_longer_for_an_install(self) -> None:
        self.assertIn("const INSTALL_WATCH_MS = 12 * 60_000;", (ROOT / "src/main.ts").read_text())


class UpdaterTests(tu.UpdateFlowTest):
    def test_leftover_unpacked_folder_is_replaced_and_unpack_is_reported(self) -> None:
        self.write_config()
        self.publish("2.0.0", tu.GOOD_SERVE, tu.GOOD_MIGRATE, "First")
        self.assertEqual(self.apply()["state"], "installed")
        self.publish("2.1.0", tu.GOOD_SERVE, tu.GOOD_MIGRATE, "Second")
        # An earlier install was cut off after unpacking 2.1.0.
        leftover = self.install / "releases" / "2.1.0"
        leftover.mkdir(parents=True)
        (leftover / "VERSION").write_text("2.1.0\n")
        (leftover / "half-written").write_text("x")
        seen: list[dict] = []
        status = self.install / "update-status.json"
        original = tu.write_status if hasattr(tu, "write_status") else None
        import server.updater as up  # noqa: PLC0415
        real = up.write_status

        def spy(path, body):
            seen.append(dict(body))
            return real(path, body)
        up.write_status = spy
        self.addCleanup(lambda: setattr(up, "write_status", real))
        result = self.apply()
        self.assertEqual(result["state"], "installed")
        self.assertEqual((self.install / "current").resolve().name, "2.1.0")
        self.assertFalse((self.install / "current" / "half-written").exists())
        unpack = [b for b in seen if b.get("stage") == "verifying" and b.get("files")]
        self.assertTrue(unpack, "no unpack progress written")
        self.assertIn("Unpacking Version 2.1.0", unpack[-1]["detail"])
        self.assertEqual(unpack[-1]["unpacked"], unpack[-1]["files"])
        del original, status

    def test_running_release_is_never_removed(self) -> None:
        self.write_config()
        self.publish("3.0.0", tu.GOOD_SERVE, tu.GOOD_MIGRATE, "First")
        self.assertEqual(self.apply()["state"], "installed")
        # The same version again is "already current", not a reinstall.
        result = self.apply()
        self.assertEqual(result["state"], "current")
        self.assertTrue((self.install / "releases" / "3.0.0" / "VERSION").is_file())


class GuardFallbackTests(KioskHarness):
    def test_browser_that_closes_at_once_is_opened_without_the_guard(self) -> None:
        server = FakeServer({"ok": True})
        self.addCleanup(server.close)
        env, tmp = self.kiosk_env('printf "%s\\n" "$@" >> TMPDIR/runs\nexit 1\n',
                                  FLIGHT_TRACKER_KEEP_OPEN="1", FLIGHT_TRACKER_HEALTH_URL=server.url)
        script = (tmp / "bin" / "chromium").read_text().replace("TMPDIR", str(tmp))
        (tmp / "bin" / "chromium").write_text(script)
        proc = subprocess.Popen(["bash", str(ROOT / "scripts/kiosk.sh")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if any(e.get("reason") == "guard-off" for e in server.events) and (tmp / "runs").exists() \
                    and (tmp / "runs").read_text().count("file://") >= 3:
                break
            time.sleep(0.2)
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        proc.stderr.close()
        reasons = [e.get("reason") for e in server.events]
        self.assertIn("guard-off", reasons)
        runs = (tmp / "runs").read_text().split("--remote-debugging-pipe")
        self.assertGreaterEqual(len(runs), 3)  # two guarded runs
        last = (tmp / "runs").read_text().strip().split("\n")
        tail = last[last.index(next(l for l in reversed(last) if l.startswith("file://"))) - 1:]
        self.assertNotIn("--remote-debugging-pipe", "\n".join(tail[-2:]))


def load_tests(loader, standard, pattern):
    suite = unittest.TestSuite()
    for case in (PageTests, ServerTests, SetupPageTests, GuardFallbackTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for name in ("test_leftover_unpacked_folder_is_replaced_and_unpack_is_reported", "test_running_release_is_never_removed"):
        suite.addTest(UpdaterTests(name))
    return suite


if __name__ == "__main__":
    unittest.main()
