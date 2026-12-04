"""1.0.23: planes move smoothly between traffic reports.

Up to 1.0.22 each plane crawled forward for a second and then snapped back to
the last reported position (the display server repeats its cached list to polls
that come every second), and it jumped ahead whenever a fresh report arrived.
This release anchors the estimate to when a position was true and blends each
new report in without a jump or a step back (src/smooth.ts).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

import flighttracker  # noqa: E402
from server.tests.test_v103 import node_ts_ok, run_ts  # noqa: E402

MAIN = (ROOT / "src/main.ts").read_text(encoding="utf-8")

PRELUDE = """
import { MotionSmoother, SNAP_NM } from "./src/smooth.ts";
const NM = 1 / 60;
const mv = (lat, lon, trk, nm) => {
  const r = trk * Math.PI / 180;
  return [lat + nm * NM * Math.cos(r), lon + nm * NM * Math.sin(r) / Math.cos(lat * Math.PI / 180)];
};
const plane = (o = {}) => ({ id: "A", callsign: "A", lat: 40.6, lon: -73.8, altFt: 5000, ground: false,
  gsKt: 360, track: 90, vsFpm: 0, squawk: null, category: null, seenSec: 0, ...o });
const nmBetween = (a, b) => Math.hypot((a.lat - b.lat) * 60, (a.lon - b.lon) * 60 * Math.cos(a.lat * Math.PI / 180));
"""


@unittest.skipUnless(node_ts_ok(), "node with type stripping is not installed")
class SmootherTests(unittest.TestCase):
    def test_estimate_is_anchored_to_when_the_position_was_true(self) -> None:
        # 360 kt = 0.1 NM per second. A report 2 s old plus a 1 s old feed is 0.3 NM behind.
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
const p = plane({ seenSec: 2 });
s.update([p], 10000, 1);
const at = s.place(p, 10000);
console.log(JSON.stringify({ nm: nmBetween(p, at), dEast: at.lon > p.lon }));
""")
        self.assertAlmostEqual(out["nm"], 0.3, places=3)
        self.assertTrue(out["dEast"])

    def test_a_repeated_report_does_not_restart_the_estimate(self) -> None:
        # The server hands the same cached list to every poll for ~5 s.
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
const p = plane({ seenSec: 0.5 });
s.update([p], 0, 0);
const before = s.place(p, 990);
s.update([{ ...p, seenSec: 1.5 }], 1000, 0);   // same position, a second later
const after = s.place(p, 1010);
console.log(JSON.stringify({ stepNm: nmBetween(before, after), lonUp: after.lon > before.lon }));
""")
        self.assertTrue(out["lonUp"])
        self.assertLess(out["stepNm"], 0.1 * 0.02 * 1.5)  # 20 ms of travel, no snap back

    def test_frames_never_step_back_or_jump_across_noisy_reports(self) -> None:
        out = run_ts(PRELUDE + """
// Truth flies east at 0.1 NM/s. Every 5 s a report arrives, 0.3-2 s old, with position and speed noise.
let seed = 5; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
const s = new MotionSmoother();
const truth = (t) => mv(40.6, -73.8, 90, 0.1 * t);
let worstBack = 0, worstJump = 0, worstErr = 0, last = null, nextReport = 0;
for (let ms = 0; ms <= 120000; ms += 33) {
  if (ms >= nextReport) {
    const seen = 0.3 + rnd() * 1.7;
    const [lat, lon] = truth(ms / 1000 - seen);
    const noise = (rnd() - 0.5) * 0.01; // 0.005 NM
    s.update([plane({ lat: lat + noise * NM, lon, seenSec: seen, gsKt: 360 + (rnd() - 0.5) * 12 })], ms, 0);
    nextReport += 5000;
  }
  const shown = s.place(plane({ lat: 0, lon: 0 }), ms);
  const [tl, tn] = truth(ms / 1000);
  if (ms > 6000) worstErr = Math.max(worstErr, nmBetween(shown, { lat: tl, lon: tn }));
  if (last) {
    const eastNm = (shown.lon - last.lon) * 60 * Math.cos(40.6 * Math.PI / 180);
    const expect = 0.1 * 0.033;
    worstBack = Math.max(worstBack, -eastNm);
    worstJump = Math.max(worstJump, eastNm - expect);
  }
  last = shown;
}
console.log(JSON.stringify({ worstBack, worstJump, worstErr }));
""")
        self.assertLessEqual(out["worstBack"], 1e-9, "an icon must never step backward")
        self.assertLess(out["worstJump"], 0.0025, "no step more than a pixel or two beyond normal motion")
        self.assertLess(out["worstErr"], 0.05)

    def test_new_report_does_not_move_the_icon_at_the_instant_it_arrives(self) -> None:
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
s.update([plane({ seenSec: 0 })], 0, 0);
const shown = s.place(plane(), 5000);
const [lat, lon] = mv(40.6, -73.8, 90, 0.7); // report says: 0.2 NM further than the estimate
s.update([plane({ lat, lon, seenSec: 0 })], 5000, 0);
const right = s.place(plane(), 5000);
const later = s.place(plane(), 5000 + 12000);
const [el, eo] = mv(lat, lon, 90, 0.1 * 12);
console.log(JSON.stringify({ jump: nmBetween(shown, right), settle: nmBetween(later, { lat: el, lon: eo }) }));
""")
        self.assertLess(out["jump"], 1e-6)
        self.assertLess(out["settle"], 1e-6)

    def test_catching_up_never_goes_faster_than_the_plane(self) -> None:
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
s.update([plane()], 0, 0);
const [lat, lon] = mv(40.6, -73.8, 90, 0.5 + 0.4); // icon is 0.4 NM behind the report
s.update([plane({ lat, lon })], 5000, 0);
let worst = 0, last = s.place(plane(), 5000);
for (let ms = 5033; ms <= 20000; ms += 33) {
  const at = s.place(plane(), ms);
  worst = Math.max(worst, nmBetween(at, last) / 0.033 * 3600); // knots
  last = at;
}
console.log(JSON.stringify({ worst }));
""")
        self.assertLessEqual(out["worst"], 360 * 2.05)

    def test_a_real_jump_is_shown_as_a_jump(self) -> None:
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
s.update([plane()], 0, 0);
const [lat, lon] = mv(40.6, -73.8, 0, SNAP_NM + 1);
s.update([plane({ lat, lon })], 1000, 0);
const at = s.place(plane(), 1000);
console.log(JSON.stringify({ off: nmBetween(at, { lat, lon }) < 1e-6 }));
""")
        self.assertTrue(out["off"])

    def test_out_of_order_report_is_ignored(self) -> None:
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
s.update([plane({ seenSec: 0 })], 10000, 0);
const [lat, lon] = mv(40.6, -73.8, 270, 3);
s.update([plane({ lat, lon, seenSec: 8 })], 11000, 0); // older than the report in use
const at = s.place(plane(), 11000);
console.log(JSON.stringify({ near: nmBetween(at, { lat: 40.6, lon: -73.8 }) < 0.2 }));
""")
        self.assertTrue(out["near"])

    def test_ground_missing_and_junk_data_never_produce_nan(self) -> None:
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
const rows = [
  plane({ id: "G", ground: true, gsKt: 12 }),
  plane({ id: "N", track: null, gsKt: null }),
  plane({ id: "J", gsKt: NaN, track: Infinity, seenSec: NaN }),
  plane({ id: "S", seenSec: 9999 }),
  plane({ id: "B", lat: NaN }),
];
s.update(rows, 1000, NaN);
s.update(rows, 6000, 1e9);
const shown = rows.map((r) => s.place(r, 7000));
const finite = shown.every((r) => r.id === "B" || (Number.isFinite(r.lat) && Number.isFinite(r.lon)));
const groundStill = shown[0].lat === rows[0].lat && shown[0].lon === rows[0].lon;
const unknownUnchanged = s.place(plane({ id: "Z" }), 1) .lat === 40.6;
console.log(JSON.stringify({ finite, groundStill, unknownUnchanged }));
""")
        self.assertTrue(out["finite"])
        self.assertTrue(out["groundStill"])
        self.assertTrue(out["unknownUnchanged"])

    def test_nose_direction_turns_through_north_without_snapping(self) -> None:
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
s.update([plane({ track: 350, gsKt: 200 })], 0, 0);
const [lat, lon] = mv(40.6, -73.8, 350, 0.2);
s.update([plane({ lat, lon, track: 10, gsKt: 200 })], 1000, 0);
const start = s.place(plane(), 1000).track;
const mid = s.place(plane(), 1750).track;
const end = s.place(plane(), 4000).track;
console.log(JSON.stringify({ start, mid, end }));
""")
        self.assertAlmostEqual(out["start"], 350, delta=0.5)
        self.assertTrue(out["mid"] > 355 or out["mid"] < 5, out)
        self.assertAlmostEqual(out["end"], 10, delta=0.5)

    def test_planes_that_leave_the_list_are_forgotten(self) -> None:
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
s.update([plane({ id: "A" }), plane({ id: "B" })], 0, 0);
s.update([plane({ id: "B", lat: 41, lon: -73 })], 1000, 0);
const a = s.place(plane({ id: "A" }), 3000);
console.log(JSON.stringify({ unchanged: a.lat === 40.6 && a.lon === -73.8 }));
""")
        self.assertTrue(out["unchanged"])


class PageWiringTests(unittest.TestCase):
    def test_main_uses_the_smoother_and_the_feed_age(self) -> None:
        self.assertIn('import { MotionSmoother } from "./smooth";', MAIN)
        self.assertIn("motion.update(aircraft, performance.now(), body.feedAgeSec ?? 0);", MAIN)
        self.assertIn("return motion.place(item, now);", MAIN)
        self.assertNotIn("fixMs", MAIN)
        self.assertNotIn("Math.min(4, (now - fixMs)", MAIN)

    def test_frame_loop_is_still_animation_frames_with_the_30_fps_cap(self) -> None:
        self.assertIn("requestAnimationFrame(frame);", MAIN)
        self.assertIn("const FRAME_CAP_MS = kiosk && !captureMode ? 1000 / 30 - 4 : 0;", MAIN)

    def test_kiosk_gpu_and_throttle_flags_are_unchanged(self) -> None:
        kiosk = (ROOT / "scripts/kiosk.sh").read_text()
        self.assertIn("--disable-gpu --disable-gpu-compositing", kiosk)
        self.assertIn("--disable-background-timer-throttling", kiosk)

    def test_built_bundle_has_the_smoother(self) -> None:
        bundles = list((ROOT / "dist/assets").glob("index-*.js"))
        self.assertTrue(any("feedAgeSec" in path.read_text(encoding="utf-8") for path in bundles))

    def test_version_is_at_least_1023_everywhere(self) -> None:
        # 1.0.24 moved on; test_v1024 pins the exact number.
        def key(text: str) -> tuple[int, ...]:
            return tuple(int(x) for x in text.split("."))

        floor = (1, 0, 23)
        self.assertGreaterEqual(key((ROOT / "VERSION").read_text().strip()), floor)
        self.assertGreaterEqual(key(json.loads((ROOT / "package.json").read_text())["version"]), floor)
        lock = json.loads((ROOT / "package-lock.json").read_text())
        self.assertEqual(lock["version"], lock["packages"][""]["version"])
        self.assertGreaterEqual(key(lock["version"]), floor)
        self.assertRegex((ROOT / "server/flighttracker.py").read_text(), r"FlightTracker/1\.0\.\d+ ")

    def test_new_files_use_screen_not_glass(self) -> None:
        for name in ("src/smooth.ts", "scripts/measure-smoothness.mjs", "scripts/sim_feed_server.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("glass", text.lower().replace("glasses", ""), name)


class FeedAgeTests(unittest.TestCase):
    def make_app(self, mode: str, local_path: str = "") -> flighttracker.App:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        cfg = json.loads((ROOT / "data/config.example.json").read_text())
        cfg["feed"]["mode"] = mode
        cfg["feed"]["fallbackDemo"] = False
        if local_path:
            cfg["feed"]["localPath"] = local_path
        (tmp / "config.json").write_text(json.dumps(cfg))
        args = argparse.Namespace(
            host="127.0.0.1", port=0, http_port=0, demo=False,
            config=str(tmp / "config.json"), cache=str(tmp / "cache"),
            dist=str(ROOT / "dist"), sample=str(ROOT / "data/sample-aircraft.json"),
        )
        return flighttracker.App(args)

    def test_adsbfi_reports_how_old_the_cached_list_is(self) -> None:
        app = self.make_app("adsbfi")
        clock = [1000.0]
        app.adsbfi.clock = lambda: clock[0]
        app.adsbfi.fetch = lambda *a: {"now": 1, "ac": [{"hex": "AB0001", "flight": "T1", "lat": 40.7, "lon": -73.7, "gs": 300, "track": 90, "alt_baro": 5000, "seen_pos": 0.5}]}
        first = app.aircraft(False, 20)
        self.assertEqual(first["feedAgeSec"], 0)
        clock[0] += 3.2  # inside the 5 s cache
        second = app.aircraft(False, 20)
        self.assertEqual(len(second["aircraft"]), 1)
        self.assertAlmostEqual(second["feedAgeSec"], 3.2, places=2)
        self.assertEqual(second["aircraft"][0]["lat"], first["aircraft"][0]["lat"])

    def test_local_feed_reports_file_age_and_demo_reports_zero(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        doc = tmp / "aircraft.json"
        doc.write_text(json.dumps({"now": 1, "aircraft": [{"hex": "AB0002", "lat": 40.7, "lon": -73.7, "gs": 200, "track": 10, "alt_baro": 3000}]}))
        old = time.time() - 2.0
        os.utime(doc, (old, old))
        local = self.make_app("local", str(doc)).aircraft(False, 20)
        self.assertGreater(local["feedAgeSec"], 1.5)
        self.assertLess(local["feedAgeSec"], 10)
        self.assertEqual(self.make_app("demo").aircraft(False, 20)["feedAgeSec"], 0)


@unittest.skipUnless(shutil.which("google-chrome") or shutil.which("chromium"), "Chrome is not installed")
@unittest.skipUnless(shutil.which("node") and (ROOT / "node_modules/puppeteer-core").is_dir(), "puppeteer-core is not installed")
class MotionInChromeTests(unittest.TestCase):
    def test_simulated_traffic_moves_smoothly_on_the_720_screen(self) -> None:
        env = dict(os.environ)
        env.setdefault("CHROME", shutil.which("google-chrome") or shutil.which("chromium") or "")
        out = subprocess.run(
            ["node", "scripts/measure-smoothness.mjs", "--seconds", "15", "--cpu", "4", "--feed-age", "1", "--json"],
            cwd=ROOT, capture_output=True, text=True, timeout=120, env=env,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        m = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertGreater(m["fps"], 22, m)
        self.assertLess(m["jumpPx"], 1.0, m)
        self.assertEqual(m["backwardFrames"], 0, m)
        self.assertLess(m["errorP95Px"], 2.0, m)
        # 1.0.24 replaced the stutter share with finer measures (see test_v1024).
        self.assertLess(m["gapsOver50msPerMin"], 120, m)


if __name__ == "__main__":
    unittest.main()
