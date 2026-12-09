"""1.0.28: installs rolled back, and the page stopped after about 2920 s.

Installs: the updaters in 1.0.25 to 1.0.27 read only the first 4096 bytes of
/api/health after switching versions. /api/health carried the last 15 screen
log lines, so once a unit had logged 15 restarts the answer was over 4096
bytes, could not be read, and every update ended with "Update to Version X
failed." and a rollback. /api/health is now small and the screen log comes
only with ?log=1.

The page: the check-in every 3 s never read its answer. Chromium keeps one
shared-memory file handle open per unread answer until garbage collection,
so the page's process reached its 1024 open-file limit after about 2920 s
and its fetches stopped. Every answer is now read.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from server.tests.test_v1025 import FakeServer, _get, _post, _start_server  # noqa: E402
from server import harden, updater  # noqa: E402


def wait_healthy_1025(url: str, version: str) -> bool:
    """The check 1.0.25's updater runs after switching (one try)."""
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            body = json.loads(response.read(4096).decode("utf-8"))
        return isinstance(body, dict) and body.get("ok") is True and body.get("version") == version
    except Exception:
        return False


DETAIL = "page memory 12.3 MB; page had been up 2923s; 3015 MB free; " + "x" * 300


class HealthStaysSmallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "cache").mkdir()
        events = [{"at": 1765000000 + i, "reason": "page-crashed", "detail": DETAIL, "version": "1.0.25"} for i in range(40)]
        (self.tmp / "cache" / "kiosk-events.json").write_text(json.dumps(events))
        self.proc, self.port = _start_server(self.tmp)

    def tearDown(self) -> None:
        self.proc.terminate()
        self.proc.wait(10)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_old_updaters_can_read_health_with_a_full_screen_log(self) -> None:
        url = f"http://127.0.0.1:{self.port}/api/health"
        with urllib.request.urlopen(url, timeout=5) as response:
            raw = response.read()
        self.assertLess(len(raw), 2048)
        body = json.loads(raw)
        self.assertNotIn("kioskLog", body)
        self.assertIn("kioskAge", body)
        version = (ROOT / "VERSION").read_text().strip()
        self.assertTrue(wait_healthy_1025(url, version))

    def test_setup_page_still_gets_the_screen_log(self) -> None:
        log = _get(self.port, "/api/health?log=1")["kioskLog"]
        self.assertEqual(len(log), 15)
        self.assertEqual(log[0]["reason"], "page-crashed")
        _post(self.port, "/api/kiosk/event", {"reason": "panel-off"})
        self.assertEqual(_get(self.port, "/api/health?log=1")["kioskLog"][0]["reason"], "panel-off")
        html = (ROOT / "setup/index.html").read_text()
        self.assertIn('api("/api/health?log=1")', html)


class UpdaterHealthTests(unittest.TestCase):
    def test_reads_a_long_answer(self) -> None:
        fake = FakeServer({"ok": True, "version": "9.9.9", "pad": "y" * 20000})
        try:
            self.assertTrue(updater._wait_healthy(fake.url, "9.9.9", 3))
            self.assertTrue(harden.wait_healthy(fake.url, "9.9.9", 3))
        finally:
            fake.close()

    def test_rollback_says_what_was_seen(self) -> None:
        fake = FakeServer({"ok": True, "version": "1.0.25"})
        try:
            why: list[str] = []
            self.assertFalse(updater._wait_healthy(fake.url, "1.0.28", 1, why))
            self.assertEqual(why, ["answered as Version 1.0.25"])
            text = updater._health_failure("1.0.28", 60, why, 0, lambda since: "unused")
            self.assertEqual(text, "Update to Version 1.0.28 failed. Version 1.0.28 answered as Version 1.0.25 within 60 s.")
        finally:
            fake.close()
        why = []
        self.assertFalse(updater._wait_healthy("http://127.0.0.1:9/api/health", "1.0.28", 0.5, why))
        text = updater._health_failure("1.0.28", 60, why, 0, lambda since: "Traceback: ImportError: x")
        self.assertIn("did not answer within 60 s.", text)
        self.assertIn("Service log: Traceback: ImportError: x", text)


class PageReadsEveryAnswerTests(unittest.TestCase):
    main = (ROOT / "src/main.ts").read_text()

    def test_check_ins_read_their_answers(self) -> None:
        self.assertIn("async function drain(response: Response)", self.main)
        self.assertIn("await response.arrayBuffer();", self.main)
        beat = self.main[self.main.index("const beat = () => {"):self.main.index("window.setInterval(beat, KIOSK_PING_MS);")]
        self.assertIn("await drain(response);", beat)
        self.assertIn("return r.arrayBuffer();", self.main)
        self.assertNotIn("if (!response.ok) return;", self.main)
        for call in ('fetch("/api/kiosk/event"', 'fetch("/api/activity"'):
            start = self.main.index(call)
            self.assertIn(".then(drain)", self.main[start:start + 400])

    def test_built_page_reads_worker_answers(self) -> None:
        bundle = next((ROOT / "dist/assets").glob("index-*.js")).read_text()
        self.assertIn("arrayBuffer()", bundle)
        self.assertIn("/api/kiosk/ping?from=worker", bundle)


if __name__ == "__main__":
    unittest.main()
