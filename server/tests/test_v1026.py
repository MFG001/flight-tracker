"""1.0.26: no white screen when the radar page crashes.

1.0.25 restarted the browser about 15 to 20 s after the radar page crashed,
and until then Chromium showed its crashed page. On Raspberry Pi OS Chromium
follows the light desktop theme, and with that theme --force-dark-mode does
not darken the crashed page, so it was white for about 30 s. 1.0.26 pins
Chromium's own pages to the dark scheme in its preferences and runs Chromium
under scripts/kiosk_guard.py, which replaces a crashed or stuck radar tab in
the same window (no window closes) and logs why.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "scripts" / "kiosk_guard.py"

from server.tests.test_v1021 import KioskHarness  # noqa: E402
from server.tests.test_v1025 import FakeServer  # noqa: E402

# A stand-in browser that speaks the debugging protocol on fds 3 and 4.
FAKE_BROWSER = r'''
import json, os, sys, time
log = open(os.environ["FAKE_LOG"], "a")
script = os.environ.get("FAKE_SCRIPT", "crash")
if "--remote-debugging-pipe" not in sys.argv:
    log.write("NO PIPE FLAG\n"); sys.exit(3)
log.write("ARGS " + json.dumps(sys.argv[1:]) + "\n"); log.flush()
inp = os.fdopen(3, "rb", buffering=0)
out = os.fdopen(4, "wb", buffering=0)
def send(obj):
    out.write(json.dumps(obj).encode() + b"\0")
def read_one():
    buf = b""
    while not buf.endswith(b"\0"):
        ch = inp.read(1)
        if not ch:
            sys.exit(0)
        buf += ch
    return json.loads(buf[:-1])
crashes = int(os.environ.get("FAKE_CRASHES", "1"))
sys.stderr.write("[1:2:ERROR:gpu_process_host.cc(1)] GPU process exited unexpectedly: exit_code=8704\n"); sys.stderr.flush()
next_target = 1
while True:
    msg = read_one()
    log.write("CMD " + json.dumps(msg) + "\n"); log.flush()
    method = msg.get("method")
    if method == "Target.setDiscoverTargets":
        send({"id": msg["id"], "result": {}})
        send({"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "T1", "type": "page", "url": "x"}}})
        if script == "crash":
            time.sleep(0.3)
            send({"method": "Target.targetCrashed", "params": {"targetId": "T1", "status": "crashed", "errorCode": 11}})
    elif method == "Browser.getVersion":
        send({"id": msg["id"], "result": {"product": "Chrome/150.0.0.0"}})
    elif method == "SystemInfo.getInfo":
        send({"id": msg["id"], "result": {"gpu": {"featureStatus": {"gpu_compositing": "disabled_software"}}}})
    elif method == "Target.createTarget":
        next_target += 1
        tid = "T%d" % next_target
        send({"id": msg["id"], "result": {"targetId": tid}})
        send({"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": tid, "type": "page", "url": "y"}}})
        if script == "crash" and next_target <= crashes:
            time.sleep(0.2)
            send({"method": "Target.targetCrashed", "params": {"targetId": tid, "status": "crashed", "errorCode": 11}})
    elif method == "Target.closeTarget":
        send({"id": msg["id"], "result": {"success": True}})
        send({"method": "Target.targetDestroyed", "params": {"targetId": msg["params"]["targetId"]}})
    elif method == "Target.attachToTarget":
        send({"id": msg["id"], "result": {"sessionId": "S-" + msg["params"]["targetId"]}})
    elif method == "Runtime.evaluate":
        if script == "stuck" and msg.get("sessionId") == "S-T1":
            continue  # the first tab never answers
        send({"id": msg["id"], "sessionId": msg.get("sessionId"), "result": {"result": {"value": 1}}})
'''


class GuardTests(unittest.TestCase):
    def run_guard(self, script: str, seconds: float, **env_extra: str) -> tuple[FakeServer, list[dict], subprocess.Popen, Path]:
        server = FakeServer({"ok": True})
        self.addCleanup(server.close)
        tmp = Path(tempfile.mkdtemp())
        fake = tmp / "fake_browser.py"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_BROWSER, encoding="utf-8")
        fake.chmod(0o755)
        log = tmp / "log.txt"
        env = dict(os.environ, FAKE_LOG=str(log), FAKE_SCRIPT=script, **env_extra)
        event_url = server.url.replace("/api/health", "/api/kiosk/event")
        proc = subprocess.Popen(
            [sys.executable, str(GUARD), "--start-url", "file:///start.html", "--event-url", event_url,
             "--", str(fake), "--kiosk", "file:///start.html"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )

        def stop() -> None:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if proc.stderr:
                proc.stderr.close()
        self.addCleanup(stop)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.1)
        cmds = []
        if log.exists():
            for line in log.read_text().splitlines():
                if line.startswith("CMD "):
                    cmds.append(json.loads(line[4:]))
        return server, cmds, proc, log

    def test_crashed_tab_is_replaced_in_the_same_window_and_logged(self) -> None:
        server, cmds, proc, log = self.run_guard("crash", 3)
        methods = [c["method"] for c in cmds]
        self.assertIn("Target.createTarget", methods)
        create = next(c for c in cmds if c["method"] == "Target.createTarget")
        self.assertEqual(create["params"]["url"], "file:///start.html")
        self.assertNotIn("newWindow", create["params"])
        close = next(c for c in cmds if c["method"] == "Target.closeTarget")
        self.assertEqual(close["params"]["targetId"], "T1")
        self.assertLess(methods.index("Target.createTarget"), methods.index("Target.closeTarget"))
        events = {e["reason"]: e.get("detail", "") for e in server.events}
        self.assertIn("tab-recovered", events)
        self.assertIn("code 11", events["tab-recovered"])
        self.assertIn("memory access fault", events["tab-recovered"])
        self.assertIn("without closing the window", events["tab-recovered"])
        self.assertIsNone(proc.poll())

    def test_start_page_stays_the_last_argument(self) -> None:
        _, _, _, log = self.run_guard("crash", 1.5)
        args = json.loads(next(line for line in log.read_text().splitlines() if line.startswith("ARGS "))[5:])
        self.assertEqual(args[0], "--remote-debugging-pipe")
        self.assertEqual(args[1], "--kiosk")
        self.assertEqual(args[-1], "file:///start.html")

    def test_browser_version_drawing_mode_and_gpu_log_lines_are_noted(self) -> None:
        server, _, _, _ = self.run_guard("crash", 3)
        events = {e["reason"]: e.get("detail", "") for e in server.events}
        self.assertIn("Chrome/150.0.0.0", events.get("browser-start", ""))
        self.assertIn("gpu_compositing=disabled_software", events.get("browser-start", ""))
        self.assertIn("GPU process exited unexpectedly", events.get("gpu-crashed", ""))
        self.assertNotIn("gpu_process_host.cc", events.get("gpu-crashed", ""))

    def test_stuck_tab_is_replaced(self) -> None:
        server, cmds, _, _ = self.run_guard("stuck", 6, FLIGHT_TRACKER_GUARD_PROBE="0.2", FLIGHT_TRACKER_GUARD_STUCK="1",
                                          FLIGHT_TRACKER_GUARD_PROBE_TIMEOUT="0.5")
        reasons = [e["reason"] for e in server.events]
        self.assertIn("tab-unresponsive", reasons)
        self.assertTrue(any(c["method"] == "Target.closeTarget" and c["params"]["targetId"] == "T1" for c in cmds))
        self.assertEqual(reasons.count("tab-unresponsive"), 1)

    def test_crash_loop_restarts_the_browser(self) -> None:
        server, _, proc, _ = self.run_guard("crash", 8, FAKE_CRASHES="9")
        reasons = [e["reason"] for e in server.events]
        self.assertIn("crash-loop", reasons)
        self.assertIsNotNone(proc.poll())

    def test_guard_text_uses_screen_not_glass_and_opens_no_port(self) -> None:
        text = GUARD.read_text()
        self.assertNotIn("glass", text.lower())
        self.assertIn("--remote-debugging-pipe", text)
        self.assertNotIn("--remote-debugging-port", text)


class KioskScriptTests(KioskHarness):
    def test_kiosk_runs_chromium_under_the_guard(self) -> None:
        kiosk = (ROOT / "scripts/kiosk.sh").read_text()
        self.assertIn('python3 "$guard" --start-url "$start_url" --event-url "$event_url" -- "$chrome"', kiosk)
        self.assertIn('FLIGHT_TRACKER_GUARD:-1', kiosk)
        self.assertIn("watch_stale=40", kiosk)

    def test_light_desktop_theme_is_replaced_by_the_dark_scheme(self) -> None:
        env, tmp = self.kiosk_env("exit 0\n", FLIGHT_TRACKER_GUARD="0")
        prefs = Path(env["XDG_CONFIG_HOME"]) / "chromium" / "Default" / "Preferences"
        prefs.parent.mkdir(parents=True)
        prefs.write_text(json.dumps({"extensions": {"theme": {"system_theme": 1, "use_system": True}}, "keep": 1}))
        result = subprocess.run(["bash", str(ROOT / "scripts/kiosk.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(prefs.read_text())
        self.assertEqual(data["browser"]["theme"]["color_scheme"], 2)
        self.assertEqual(data["browser"]["theme"]["color_scheme2"], 2)
        self.assertEqual(data["extensions"]["theme"]["system_theme"], 0)
        self.assertIs(data["extensions"]["theme"]["use_system"], False)
        self.assertEqual(data["keep"], 1)
        self.assertIs(data["profile"]["exited_cleanly"], True)

    def test_first_run_profile_is_created_dark(self) -> None:
        env, tmp = self.kiosk_env("exit 0\n", FLIGHT_TRACKER_GUARD="0")
        result = subprocess.run(["bash", str(ROOT / "scripts/kiosk.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads((Path(env["XDG_CONFIG_HOME"]) / "chromium" / "Default" / "Preferences").read_text())
        self.assertEqual(data["browser"]["theme"]["color_scheme2"], 2)

    def test_guarded_chromium_still_gets_the_start_page_last(self) -> None:
        env, tmp = self.kiosk_env("exit 0\n")
        result = subprocess.run(["bash", str(ROOT / "scripts/kiosk.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = (tmp / "chrome-args").read_text().splitlines()
        self.assertIn("--remote-debugging-pipe", lines)
        self.assertTrue(lines[-1].startswith("file://"))


class ServerAndPageTests(unittest.TestCase):
    def test_version_is_at_least_1026_everywhere(self) -> None:
        version = (ROOT / "VERSION").read_text().strip()
        self.assertGreaterEqual(tuple(int(x) for x in version.split(".")), (1, 0, 26))
        self.assertEqual(json.loads((ROOT / "package.json").read_text())["version"], version)
        lock = json.loads((ROOT / "package-lock.json").read_text())
        self.assertEqual((lock["version"], lock["packages"][""]["version"]), (version, version))
        self.assertIn(f"FlightTracker/{version} ", (ROOT / "server/flighttracker.py").read_text())

    def test_server_knows_the_guard_events(self) -> None:
        sys.path.insert(0, str(ROOT / "server"))
        import flighttracker  # noqa: PLC0415
        for reason in ("tab-recovered", "tab-unresponsive", "crash-loop"):
            self.assertIn(reason, flighttracker.App.KIOSK_REASONS)
        for reason in ("browser-start", "gpu-crashed", "renderer-log", "network-crashed"):
            self.assertIn(reason, flighttracker.App.KIOSK_NOTES)

    def test_map_and_radar_pictures_are_capped(self) -> None:
        main = (ROOT / "src/main.ts").read_text()
        self.assertIn("const IMAGE_LIMIT = 240;", main)
        self.assertIn("while (images.size > IMAGE_LIMIT)", main)

    def test_legend_is_painted_once(self) -> None:
        main = (ROOT / "src/main.ts").read_text()
        self.assertIn("let legendPainted: string | null = null;", main)
        self.assertIn("if (legendPainted === set && list.childElementCount === MAVERICK_LEGEND.length) return;", main)

    def test_aircraft_pictures_reuse_canvases(self) -> None:
        icons = (ROOT / "src/icons.ts").read_text()
        self.assertNotIn("if (sprites.size >= SPRITE_LIMIT) sprites.clear();", icons)
        self.assertIn("makeSprite(kind, { ...options, mark }, bucket, scale, reuse)", icons)
        self.assertIn("canvas = reuse;", icons)


if __name__ == "__main__":
    unittest.main()
