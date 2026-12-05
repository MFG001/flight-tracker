"""1.0.21: the round screen never stays on a white browser page.

At a new location (saved Wi-Fi missing) Chromium could open before the
display server answered. It then showed its own white "This site can't be
reached" page, and Chromium does not reload that page while the unit has
no network, so the screen stayed white even after the server was up.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KIOSK_URL = "http://127.0.0.1:8741/?kiosk=1"


def _exe(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class FakeHealth:
    """A /api/health server whose answer the test controls."""

    def __init__(self, body: dict | None) -> None:
        self.body = body
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if outer.body is None:
                    self.send_error(503)
                    return
                data = json.dumps(outer.body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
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

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class KioskHarness(unittest.TestCase):
    def kiosk_env(self, chrome_body: str, **extra: str) -> tuple[dict[str, str], Path]:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        runtime = tmp / "run"
        runtime.mkdir()
        sock = socket.socket(socket.AF_UNIX)
        sock.bind(str(runtime / "wayland-0"))
        self.addCleanup(sock.close)
        _exe(bin_dir, "chromium", f'printf "%s\\n" "$@" > {tmp}/chrome-args\n' + chrome_body)
        _exe(bin_dir, "wlr-randr", "true\n")
        (tmp / "config.json").write_text("{}", encoding="utf-8")
        env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "XDG_RUNTIME_DIR": str(runtime),
            "XDG_CONFIG_HOME": str(tmp / ".config"),
            "HOME": str(tmp),
            "FLIGHT_TRACKER_CONFIG": str(tmp / "config.json"),
            "FLIGHT_TRACKER_DISPLAY_WAIT": "1",
            "FLIGHT_TRACKER_HEALTH_WAIT": "0",
            "FLIGHT_TRACKER_KEEP_OPEN": "0",
        }
        env.update(extra)
        return env, tmp


class BootPageLaunchTests(KioskHarness):
    def test_chromium_opens_the_local_start_page_not_the_server(self) -> None:
        env, tmp = self.kiosk_env("exit 0\n")
        result = subprocess.run(["bash", str(ROOT / "scripts/kiosk.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        start = (tmp / "chrome-args").read_text().splitlines()[-1]
        parsed = urllib.parse.urlparse(start)
        self.assertEqual(parsed.scheme, "file")
        self.assertEqual(Path(urllib.parse.unquote(parsed.path)), (ROOT / "scripts/kiosk-boot.html").resolve())
        nxt = urllib.parse.parse_qs(parsed.query)["next"][0]
        self.assertEqual(nxt, KIOSK_URL)

    def test_custom_server_url_is_carried_to_the_start_page(self) -> None:
        custom = "http://127.0.0.1:8741/?kiosk=1&range=20"
        env, tmp = self.kiosk_env("exit 0\n", FLIGHT_TRACKER_URL=custom)
        result = subprocess.run(["bash", str(ROOT / "scripts/kiosk.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        start = (tmp / "chrome-args").read_text().splitlines()[-1]
        nxt = urllib.parse.parse_qs(urllib.parse.urlparse(start).query)["next"][0]
        self.assertEqual(nxt, custom)

    def test_missing_start_page_falls_back_to_the_server_url(self) -> None:
        env, tmp = self.kiosk_env("exit 0\n", FLIGHT_TRACKER_BOOT_PAGE="/nonexistent/kiosk-boot.html")
        result = subprocess.run(["bash", str(ROOT / "scripts/kiosk.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((tmp / "chrome-args").read_text().splitlines()[-1], KIOSK_URL)

    def test_start_page_is_self_contained_and_only_opens_the_local_server(self) -> None:
        html = (ROOT / "scripts/kiosk-boot.html").read_text()
        for marker in ("https://", "<link", "src=\"http", "@import"):
            self.assertNotIn(marker, html)
        self.assertIn('"127.0.0.1"', html)
        self.assertIn('"localhost"', html)
        self.assertIn("location.replace(", html)
        self.assertIn('mode: "no-cors"', html)
        self.assertIn("/api/health", html)
        self.assertIn("background: #050607", html)
        self.assertNotIn("glass", html.lower())


class WatchdogTests(KioskHarness):
    def run_watchdog(self, health: FakeHealth | None, *, wait: float) -> tuple[subprocess.Popen, str, Path]:
        url = health.url if health else "http://127.0.0.1:9/api/health"
        env, tmp = self.kiosk_env(
            f"echo $$ >> {{tmp}}/chrome-launches\necho $$ > {{tmp}}/chrome-pid\nexec sleep 60\n".replace("{tmp}", "__TMP__"),
            FLIGHT_TRACKER_HEALTH_URL=url,
            FLIGHT_TRACKER_WATCHDOG_GRACE="0",
            FLIGHT_TRACKER_WATCHDOG_EVERY="0.2",
            FLIGHT_TRACKER_WATCHDOG_MISSES="2",
            FLIGHT_TRACKER_WATCHDOG_STALE="30",
            FLIGHT_TRACKER_KEEP_OPEN="1",
        )
        chrome = tmp / "bin" / "chromium"
        chrome.write_text(chrome.read_text().replace("__TMP__", str(tmp)), encoding="utf-8")
        err_handle = (tmp / "kiosk.err").open("w")
        self.addCleanup(err_handle.close)
        proc = subprocess.Popen(["bash", str(ROOT / "scripts/kiosk.sh")], env=env, stdout=subprocess.DEVNULL, stderr=err_handle, text=True)
        def _reap() -> None:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
            if proc.stderr:
                proc.stderr.close()

        self.addCleanup(_reap)
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            pass
        return proc, url, tmp

    def chrome_alive(self, tmp: Path) -> bool:
        pid = int((tmp / "chrome-pid").read_text().strip())
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    def launch_count(self, tmp: Path) -> int:
        path = tmp / "chrome-launches"
        if not path.is_file():
            return 0
        return len([line for line in path.read_text().splitlines() if line.strip()])

    def test_restarts_the_browser_when_the_page_never_checks_in(self) -> None:
        health = FakeHealth({"ok": True, "version": "1.0.21", "kioskAge": None})
        self.addCleanup(health.close)
        proc, _url, tmp = self.run_watchdog(health, wait=4)
        self.assertIsNone(proc.returncode, "kiosk.sh must stay up and reopen the browser itself")
        self.assertGreaterEqual(self.launch_count(tmp), 2)
        self.assertIn("has not checked in", (tmp / "kiosk.err").read_text())

    def test_restarts_the_browser_when_the_page_stops_checking_in(self) -> None:
        health = FakeHealth({"ok": True, "version": "1.0.21", "kioskAge": 300.0})
        self.addCleanup(health.close)
        proc, _url, tmp = self.run_watchdog(health, wait=4)
        self.assertIsNone(proc.returncode, "kiosk.sh must stay up and reopen the browser itself")
        self.assertGreaterEqual(self.launch_count(tmp), 2)
        self.assertIn("has not checked in", (tmp / "kiosk.err").read_text())

    def test_leaves_a_healthy_screen_alone_and_stops_cleanly(self) -> None:
        health = FakeHealth({"ok": True, "version": "1.0.21", "kioskAge": 2.0})
        self.addCleanup(health.close)
        proc, _url, tmp = self.run_watchdog(health, wait=3)
        self.assertIsNone(proc.returncode, "a screen that checks in must not be restarted")
        self.assertTrue(self.chrome_alive(tmp))
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=15), 0)
        time.sleep(0.3)
        self.assertFalse(self.chrome_alive(tmp))

    def test_waits_while_the_server_is_down_or_too_old_to_say(self) -> None:
        proc, _url, tmp = self.run_watchdog(None, wait=3)
        self.assertIsNone(proc.returncode, "a down server is the start page's job, not a restart")
        proc.kill()
        old = FakeHealth({"ok": True, "version": "1.0.20"})
        self.addCleanup(old.close)
        proc, _url, _tmp = self.run_watchdog(old, wait=3)
        self.assertIsNone(proc.returncode)
        proc.kill()

    def test_watchdog_can_be_turned_off(self) -> None:
        kiosk = (ROOT / "scripts/kiosk.sh").read_text()
        self.assertIn('FLIGHT_TRACKER_WATCHDOG:-1', kiosk)
        self.assertNotIn('exec "$chrome"', kiosk)


class ServerHeartbeatTests(unittest.TestCase):
    def test_health_reports_how_long_since_the_screen_checked_in(self) -> None:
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

        def get(path: str) -> dict:
            with urllib.request.urlopen(base + path, timeout=3) as response:
                return json.loads(response.read())

        deadline = time.monotonic() + 20
        while True:
            try:
                health = get("/api/health")
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        self.assertIn("kioskAge", health)
        self.assertIsNone(health["kioskAge"])
        self.assertEqual(get("/api/kiosk/ping"), {"ok": True})
        age = get("/api/health")["kioskAge"]
        self.assertIsInstance(age, float)
        self.assertLess(age, 5)


class DisplayPageTests(unittest.TestCase):
    def test_display_page_checks_in_while_it_paints(self) -> None:
        main = (ROOT / "src/main.ts").read_text()
        self.assertIn("function startKioskHeartbeat()", main)
        self.assertIn("/api/kiosk/ping", main)
        # 1.0.25: every 3 s (KIOSK_PING_MS); 1.0.21 to 1.0.24 used 5 s.
        self.assertIn("window.setInterval(beat, KIOSK_PING_MS)", main)
        boot = main[main.index("async function boot()"):]
        self.assertLess(boot.index("startKioskHeartbeat()"), boot.index("buildChrome()"))

    def test_built_bundle_has_the_heartbeat(self) -> None:
        bundles = list((ROOT / "dist/assets").glob("index-*.js"))
        self.assertTrue(bundles)
        self.assertTrue(any("/api/kiosk/ping" in path.read_text(encoding="utf-8") for path in bundles))

    def test_display_page_is_dark_before_its_stylesheet_loads(self) -> None:
        for page in (ROOT / "index.html", ROOT / "dist/index.html"):
            head = page.read_text().split("</head>")[0]
            self.assertIn("<style>html, body { background: #050607; }</style>", head)

    def test_version_is_at_least_1021(self) -> None:
        # 1.0.22 moved on; test_v1022 pins the exact number.
        version = (ROOT / "VERSION").read_text().strip()
        self.assertGreaterEqual(tuple(int(x) for x in version.split(".")), (1, 0, 21))


@unittest.skipUnless(shutil.which("google-chrome") or shutil.which("chromium"), "Chromium is not installed")
class StartPageInBrowserTests(unittest.TestCase):
    def test_start_page_opens_the_display_once_the_server_answers(self) -> None:
        chrome = shutil.which("google-chrome") or shutil.which("chromium")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        port, devtools = _free_port(), _free_port()
        target = f"http://127.0.0.1:{port}/?kiosk=1"
        start = (ROOT / "scripts/kiosk-boot.html").resolve().as_uri() + "?next=" + urllib.parse.quote(target, safe=":/?=")
        browser = subprocess.Popen(
            [chrome, "--headless=new", "--no-sandbox", "--disable-gpu", f"--user-data-dir={tmp / 'profile'}",
             f"--remote-debugging-port={devtools}", "--no-first-run", start],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (browser.kill(), browser.wait(timeout=10)))

        def pages() -> list[dict]:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{devtools}/json", timeout=2) as response:
                    return [p for p in json.loads(response.read()) if p.get("type") == "page"]
            except OSError:
                return []

        time.sleep(3)
        self.assertTrue(any("kiosk-boot.html" in p["url"] for p in pages()), pages())

        class Display(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                body = b"<!doctype html><title>display</title>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A003
                return

        server = ThreadingHTTPServer(("127.0.0.1", port), Display)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if any(p["url"] == target and p.get("title") == "display" for p in pages()):
                return
            time.sleep(0.5)
        self.fail(f"start page did not open the display: {pages()}")


if __name__ == "__main__":
    unittest.main()
