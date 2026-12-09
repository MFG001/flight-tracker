"""1.0.25: a white screen that lasted about 3 minutes, then came back.

When the radar page itself died, Chromium showed a white crashed or blank
page. The 1.0.22 watchdog needed 90 s without a check-in plus three 10 s
checks, then a browser restart, and a worker in the page kept checking in
while the page itself was stuck. Desktop screen blanking was only looked for
once, when the kiosk started, so a swayidle started later was never paused.
The map picture was also rebuilt into a new full-screen canvas on every frame
while any tile was missing. These tests cover the faster watchdog, the
per-pass blanking check, the dark Chromium pages, the canvas recovery, the
reused map picture, and the screen log on the setup page.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from server.tests.test_v1021 import KioskHarness, _exe, _free_port  # noqa: E402


class FakeServer:
    """/api/health with a body the test sets, and a record of /api/kiosk/event posts."""

    def __init__(self, body: dict) -> None:
        self.body = body
        self.events: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                data = json.dumps(outer.body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or 0)
                outer.events.append(json.loads(self.rfile.read(length) or b"{}"))
                data = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A003
                return

        self.port = _free_port()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/health"

    def reasons(self) -> list[str]:
        return [str(item.get("reason")) for item in list(self.events)]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class VersionTests(unittest.TestCase):
    def test_version_is_at_least_1025_everywhere(self) -> None:
        # 1.0.26 moved on; test_v1026 pins the exact number.
        def key(text: str) -> tuple[int, ...]:
            return tuple(int(x) for x in text.split("."))

        self.assertGreaterEqual(key((ROOT / "VERSION").read_text().strip()), (1, 0, 25))
        self.assertGreaterEqual(key(json.loads((ROOT / "package.json").read_text())["version"]), (1, 0, 25))


class KioskScriptTextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.kiosk = (ROOT / "scripts/kiosk.sh").read_text()

    def test_watchdog_reacts_in_seconds_not_minutes(self) -> None:
        # 1.0.26: 15 s without the guard, 40 s as the guard's backup.
        self.assertIn("watch_stale=15", self.kiosk)
        self.assertIn('FLIGHT_TRACKER_WATCHDOG_EVERY:-2}', self.kiosk)
        self.assertIn('FLIGHT_TRACKER_WATCHDOG_MISSES:-2}', self.kiosk)
        self.assertIn('FLIGHT_TRACKER_WATCHDOG_GRACE:-40}', self.kiosk)
        self.assertIn('FLIGHT_TRACKER_WATCHDOG_HANG:-90}', self.kiosk)

    def test_chromium_draws_its_own_pages_dark(self) -> None:
        self.assertIn("--force-dark-mode", self.kiosk)
        self.assertIn("--default-background-color=0xFF050607", self.kiosk)
        # Only one --enable-features switch (Chromium keeps the last one).
        self.assertLessEqual(self.kiosk.count("--enable-features="), 1)

    def test_blanking_is_checked_on_every_watchdog_pass(self) -> None:
        loop = self.kiosk[self.kiosk.index("while kill -0 \"$chrome_pid\""):]
        self.assertLess(loop.index("keep_panel_on"), loop.index("watch_grace"))
        self.assertIn('pgrep -u "$uid" -x swayidle', self.kiosk)

    def test_new_text_uses_screen_not_glass(self) -> None:
        self.assertNotIn("glass", self.kiosk.lower())
        for name in ("src/main.ts", "src/radar.ts", "src/icons.ts", "server/flighttracker.py"):
            lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
            for i, line in enumerate(lines):
                if "1.0.25" in line:
                    block = "\n".join(lines[i:i + 12]).lower()
                    self.assertNotIn("glass", block, f"{name}:{i + 1}")
        html = (ROOT / "setup/index.html").read_text()
        log = html[html.index("function renderKioskLog"):html.index("async function refreshScreenStatus")]
        self.assertNotIn("glass", log.lower())


class WatchdogTests(KioskHarness):
    def run_kiosk(self, body: dict, seconds: float, wlopm: str | None = None) -> tuple[FakeServer, Path, subprocess.Popen]:
        server = FakeServer(body)
        self.addCleanup(server.close)
        env, tmp = self.kiosk_env(
            'echo $$ >> "$HOME/chrome-launches"\nexec sleep 60\n',
            FLIGHT_TRACKER_KEEP_OPEN="1",
            FLIGHT_TRACKER_WATCHDOG="1",
            FLIGHT_TRACKER_WATCHDOG_GRACE="0",
            FLIGHT_TRACKER_WATCHDOG_EVERY="0.2",
            FLIGHT_TRACKER_HEALTH_URL=server.url,
            FLIGHT_TRACKER_BACKDROP="0",
            FLIGHT_TRACKER_GUARD="0",
        )
        if wlopm is not None:
            _exe(tmp / "bin", "wlopm", wlopm)
        proc = subprocess.Popen(["bash", str(ROOT / "scripts/kiosk.sh")], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

        def stop() -> None:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=15)
            if proc.stderr:
                proc.stderr.close()
        self.addCleanup(stop)
        time.sleep(seconds)
        return server, tmp, proc

    def launches(self, tmp: Path) -> int:
        path = tmp / "chrome-launches"
        return len(path.read_text().split()) if path.is_file() else 0

    def test_crashed_page_is_restarted_within_seconds(self) -> None:
        server, tmp, proc = self.run_kiosk({"ok": True, "kioskAge": 40, "kioskWorkerAge": 40}, 4)
        self.assertIn("kiosk-start", server.reasons())
        self.assertIn("page-crashed", server.reasons())
        self.assertGreaterEqual(self.launches(tmp), 2)
        self.assertIsNone(proc.poll())

    def test_page_that_never_checked_in_counts_as_crashed(self) -> None:
        server, tmp, _ = self.run_kiosk({"ok": True, "kioskAge": None, "kioskWorkerAge": None}, 4)
        self.assertIn("page-crashed", server.reasons())

    def test_busy_page_with_a_live_worker_is_left_alone(self) -> None:
        server, tmp, _ = self.run_kiosk({"ok": True, "kioskAge": 40, "kioskWorkerAge": 1}, 3)
        self.assertNotIn("page-crashed", server.reasons())
        self.assertNotIn("page-stuck", server.reasons())
        self.assertEqual(self.launches(tmp), 1)

    def test_stuck_page_is_restarted_even_though_its_worker_answers(self) -> None:
        server, tmp, _ = self.run_kiosk({"ok": True, "kioskAge": 200, "kioskWorkerAge": 1}, 4)
        self.assertIn("page-stuck", server.reasons())
        self.assertGreaterEqual(self.launches(tmp), 2)

    def test_healthy_page_is_not_restarted(self) -> None:
        server, tmp, _ = self.run_kiosk({"ok": True, "kioskAge": 1, "kioskWorkerAge": 1}, 3)
        self.assertEqual(self.launches(tmp), 1)
        self.assertEqual([r for r in server.reasons() if r != "kiosk-start"], [])

    def test_panel_powered_off_is_turned_back_on_and_logged(self) -> None:
        state = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(state, ignore_errors=True))
        script = (
            f'if [[ "${{1:-}}" == "--on" ]]; then touch {state}/on; echo on >> {state}/calls; exit 0; fi\n'
            f'if [[ -f {state}/on ]]; then echo "DSI-1 on"; else echo "DSI-1 off"; fi\n'
        )
        server, tmp, _ = self.run_kiosk({"ok": True, "kioskAge": 1, "kioskWorkerAge": 1}, 3, wlopm=script)
        # The start-up wlopm --on already turns it on; power it off again.
        os.remove(f"{state}/on")
        time.sleep(2)
        self.assertIn("panel-off", server.reasons())
        self.assertTrue(Path(state, "on").exists())

    def test_swayidle_started_after_the_kiosk_is_paused(self) -> None:
        idle_holder: dict[str, subprocess.Popen] = {}
        pidfile = Path(tempfile.mkdtemp()) / "pid"
        self.addCleanup(lambda: shutil.rmtree(pidfile.parent, ignore_errors=True))
        server = FakeServer({"ok": True, "kioskAge": 1, "kioskWorkerAge": 1})
        self.addCleanup(server.close)
        env, tmp = self.kiosk_env(
            "exec sleep 60\n",
            FLIGHT_TRACKER_KEEP_OPEN="1",
            FLIGHT_TRACKER_WATCHDOG="1",
            FLIGHT_TRACKER_WATCHDOG_GRACE="0",
            FLIGHT_TRACKER_WATCHDOG_EVERY="0.2",
            FLIGHT_TRACKER_HEALTH_URL=server.url,
            FLIGHT_TRACKER_BACKDROP="0",
            FLIGHT_TRACKER_GUARD="0",
        )
        _exe(tmp / "bin", "pgrep", f'[[ -f {pidfile} ]] && cat {pidfile}; exit 0\n')
        _exe(tmp / "bin", "pkill", "exit 0\n")
        proc = subprocess.Popen(["bash", str(ROOT / "scripts/kiosk.sh")], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

        def stop() -> None:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=15)
            if proc.stderr:
                proc.stderr.close()
            idle = idle_holder.get("p")
            if idle:
                idle.kill()
                idle.wait()
        self.addCleanup(stop)
        time.sleep(1.5)
        idle = subprocess.Popen(["sleep", "60"])
        idle_holder["p"] = idle
        pidfile.write_text(str(idle.pid))
        deadline = time.monotonic() + 5
        state = ""
        while time.monotonic() < deadline:
            state = Path(f"/proc/{idle.pid}/stat").read_text().split()[2]
            if state in ("T", "t"):
                break
            time.sleep(0.1)
        self.assertIn(state, ("T", "t"))
        deadline = time.monotonic() + 5
        while "blanking-paused" not in server.reasons() and time.monotonic() < deadline:
            time.sleep(0.1)
        time.sleep(1)
        self.assertIn("blanking-paused", server.reasons())
        self.assertEqual(server.reasons().count("blanking-paused"), 1)


def _start_server(tmp: Path) -> tuple[subprocess.Popen, int]:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "server/flighttracker.py"), "--port", str(port), "--http-port", "0",
         "--config", str(tmp / "config.json"), "--cache", str(tmp / "cache")],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1):
                return proc, port
        except Exception:
            time.sleep(0.2)
    proc.kill()
    raise AssertionError("server did not start")


def _get(port: int, path: str) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
        return json.loads(r.read())


def _post(port: int, path: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


class ServerScreenLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.proc, self.port = _start_server(self.tmp)
        self.addCleanup(self.stop)

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)

    def test_worker_check_in_does_not_count_as_the_page(self) -> None:
        _get(self.port, "/api/kiosk/ping?from=worker")
        health = _get(self.port, "/api/health")
        self.assertIsNone(health["kioskAge"])
        self.assertIsNotNone(health["kioskWorkerAge"])
        _get(self.port, "/api/kiosk/ping?from=main&frame=0.2&heap=12.5&up=30&sprites=40&vis=1")
        health = _get(self.port, "/api/health")
        self.assertLess(health["kioskAge"], 5)
        self.assertEqual(health["kioskFrameAge"], 0.2)

    def test_old_page_check_in_still_counts(self) -> None:
        _get(self.port, "/api/kiosk/ping")
        self.assertIsNotNone(_get(self.port, "/api/health")["kioskAge"])

    def test_restarts_and_notes_are_logged_with_their_cause_and_kept_on_disk(self) -> None:
        _get(self.port, "/api/kiosk/ping?from=main&heap=20&up=600")
        status, _ = _post(self.port, "/api/kiosk/event", {"reason": "kiosk-start"})
        self.assertEqual(status, 200)
        status, body = _post(self.port, "/api/kiosk/event", {"reason": "page-crashed"})
        self.assertEqual(status, 200)
        self.assertEqual(body["kioskRestarts"], 1)
        status, _ = _post(self.port, "/api/kiosk/event", {"reason": "panel-off", "detail": "x" * 500})
        self.assertEqual(status, 200)
        status, _ = _post(self.port, "/api/kiosk/event", {"reason": "made-up"})
        self.assertEqual(status, 400)
        health = _get(self.port, "/api/health?log=1")
        self.assertEqual(health["kioskRestarts"], 1)
        log = health["kioskLog"]
        self.assertEqual([item["reason"] for item in log], ["panel-off", "page-crashed", "kiosk-start"])
        self.assertTrue(log[1]["restart"])
        self.assertFalse(log[0]["restart"])
        self.assertIn("page memory 20 MB", log[1]["detail"])
        self.assertIn("page had been up 600s", log[1]["detail"])
        self.assertLessEqual(len(log[0]["detail"]), 300)
        self.assertTrue(log[1]["version"].startswith("1.0."))
        self.assertTrue(log[1]["text"])
        self.assertGreater(log[1]["at"], 1.7e9)
        # The log survives a restart of the display server.
        self.stop()
        self.proc, self.port = _start_server(self.tmp)
        again = _get(self.port, "/api/health?log=1")["kioskLog"]
        self.assertEqual([item["reason"] for item in again], ["panel-off", "page-crashed", "kiosk-start"])

    def test_log_is_capped(self) -> None:
        for _ in range(50):
            _post(self.port, "/api/kiosk/event", {"reason": "canvas-lost"})
        data = json.loads((self.tmp / "cache" / "kiosk-events.json").read_text())
        self.assertEqual(len(data), 40)
        self.assertEqual(len(_get(self.port, "/api/health?log=1")["kioskLog"]), 15)


class PageTests(unittest.TestCase):
    def test_page_checks_in_itself_every_3_seconds_with_details(self) -> None:
        main = (ROOT / "src/main.ts").read_text()
        self.assertIn("const KIOSK_PING_MS = 3000;", main)
        self.assertIn('new URLSearchParams({ from: "main" })', main)
        self.assertIn("lastFrameAt = performance.now();", main)

    def test_lost_canvas_is_recovered_or_the_page_reloads(self) -> None:
        main = (ROOT / "src/main.ts").read_text()
        self.assertIn('addEventListener("contextlost"', main)
        self.assertIn('addEventListener("contextrestored"', main)
        self.assertIn("const CANVAS_RELOAD_MS = 3000;", main)
        self.assertIn("location.reload()", main)
        self.assertIn("radar.resetCaches()", main)
        self.assertIn("clearSpriteCache()", main)

    def test_map_picture_is_reused_and_incomplete_ones_are_retried_once_a_second(self) -> None:
        radar = (ROOT / "src/radar.ts").read_text()
        self.assertIn("export const PLATE_RETRY_MS = 1000;", radar)
        self.assertIn('const plate = this.plate ?? document.createElement("canvas");', radar)
        self.assertNotIn('    const plate = document.createElement("canvas");', radar)

    def test_icon_cache_is_smaller(self) -> None:
        icons = (ROOT / "src/icons.ts").read_text()
        self.assertIn("export const SPRITE_LIMIT = 1200;", icons)
        self.assertIn("sprites.size >= SPRITE_LIMIT", icons)

    def test_built_bundle_has_the_changes(self) -> None:
        text = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "dist/assets").glob("index-*.js"))
        self.assertIn("contextlost", text)
        self.assertIn("from=worker", text)
        self.assertIn("canvas-reload", text)

    def test_setup_page_shows_the_screen_log(self) -> None:
        html = (ROOT / "setup/index.html").read_text()
        self.assertIn('id="kiosk-log"', html)
        self.assertIn("SCREEN LOG", html)
        self.assertIn("renderKioskLog(body);", html)
        self.assertIn("item.version", html)


if __name__ == "__main__":
    unittest.main()
