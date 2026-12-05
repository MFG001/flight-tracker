"""1.0.24: planes stop juggling as they cross the screen.

1.0.23 fixed the restart of each plane's estimate, but on a Pi in busy skies
the screen still looked skippy: drawing every plane outline each frame was too
slow for the Pi's software drawing (about 9 frames a second), adsb.fi's own
answer delay was ignored (each report then nudged planes a little forward or
back), slow planes snapped small corrections, and labels swapped sides or
blinked as planes moved. These tests cover each part of the fix.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

import adsbfi  # noqa: E402
import flighttracker  # noqa: E402
from server.tests.test_v103 import node_ts_ok, run_ts  # noqa: E402

RADAR = (ROOT / "src/radar.ts").read_text(encoding="utf-8")
ICONS = (ROOT / "src/icons.ts").read_text(encoding="utf-8")
MAIN = (ROOT / "src/main.ts").read_text(encoding="utf-8")

PRELUDE = """
import { MotionSmoother } from "./src/smooth.ts";
const NM = 1 / 60;
const mv = (lat, lon, trk, nm) => {
  const r = trk * Math.PI / 180;
  return [lat + nm * NM * Math.cos(r), lon + nm * NM * Math.sin(r) / Math.cos(lat * Math.PI / 180)];
};
const plane = (o = {}) => ({ id: "A", callsign: "A", lat: 40.6, lon: -73.8, altFt: 5000, ground: false,
  gsKt: 360, track: 90, vsFpm: 0, squawk: null, category: null, seenSec: 0, ...o });
const nmBetween = (a, b) => Math.hypot((a.lat - b.lat) * 60, (a.lon - b.lon) * 60 * Math.cos(a.lat * Math.PI / 180));
"""

LABELS = """
import { placeLabels, HOP_AFTER_MS, SHOW_AFTER_MS } from "./src/labelplace.ts";
const opts = (memory, now, obstacles = []) => ({ cx: 360, cy: 360, radius: 340, memory, now, obstacles });
const item = (id, x, y, o = {}) => ({ id, x, y, w: 60, h: 18, distNm: 5, ...o });
const at = (out, id) => out.find((r) => r.id === id) ?? null;
"""


class AdsbfiLagTests(unittest.TestCase):
    """adsb.fi's own "now" trails the moment it answers by 0.3-1.5 s, varying."""

    def setUp(self) -> None:
        self.client = FeedApp.make("adsbfi").adsbfi

    def lag(self, wall: float, doc_now: object) -> float:
        self.client.wall = lambda: wall
        return self.client._note_lag({"now": doc_now})

    def test_only_the_extra_delay_beyond_the_freshest_answer_counts(self) -> None:
        self.assertEqual(self.lag(1000.0, 1000.0 - 0.3), 0.0)
        self.assertAlmostEqual(self.lag(1005.0, 1005.0 - 1.4), 1.1, places=3)
        self.assertAlmostEqual(self.lag(1010.0, 1010.0 - 0.3), 0.0, places=3)

    def test_a_pi_clock_that_is_off_by_a_steady_amount_does_not_matter(self) -> None:
        skew = 47.0  # the Pi clock is 47 s fast
        self.assertEqual(self.lag(2000.0 + skew, 2000.0 - 0.5), 0.0)
        self.assertAlmostEqual(self.lag(2005.0 + skew, 2005.0 - 1.0), 0.5, places=3)

    def test_clock_jumps_and_junk_never_give_a_wild_age(self) -> None:
        self.lag(3000.0, 3000.0)
        self.assertEqual(self.lag(3005.0 + 3600, 3005.0), 0.0)  # clock jumped an hour: history resets
        for junk in (None, "soon", float("nan"), float("inf")):
            self.assertEqual(self.lag(3010.0 + 3600, junk), 0.0)
        self.assertLessEqual(self.lag(3015.0 + 3600, 3015.0 - 25), 10.0)

    def test_the_extra_delay_reaches_the_screen_as_feed_age(self) -> None:
        app = FeedApp.make("adsbfi")
        clock = [1000.0]
        wall = [1_765_000_000.0]
        docs = [wall[0] - 0.2, wall[0] + 6.0 - 1.4]  # adsb.fi sends milliseconds
        app.adsbfi.clock = lambda: clock[0]
        app.adsbfi.wall = lambda: wall[0]
        app.adsbfi.fetch = lambda *a: {"now": docs.pop(0) * 1000, "ac": [{"hex": "AB0001", "flight": "T1", "lat": 40.7, "lon": -73.7, "gs": 300, "track": 90, "alt_baro": 5000, "seen_pos": 0.5}]}
        self.assertEqual(app.aircraft(False, 20)["feedAgeSec"], 0)
        clock[0] += 6.0
        wall[0] += 6.0
        self.assertAlmostEqual(app.aircraft(False, 20)["feedAgeSec"], 1.2, places=2)


_TMP = tempfile.TemporaryDirectory()


class FeedApp:
    @staticmethod
    def make(mode: str) -> flighttracker.App:
        tmp = Path(tempfile.mkdtemp(dir=_TMP.name))
        cfg = json.loads((ROOT / "data/config.example.json").read_text())
        cfg["feed"]["mode"] = mode
        cfg["feed"]["fallbackDemo"] = False
        (tmp / "config.json").write_text(json.dumps(cfg))
        args = argparse.Namespace(
            host="127.0.0.1", port=0, http_port=0, demo=False,
            config=str(tmp / "config.json"), cache=str(tmp / "cache"),
            dist=str(ROOT / "dist"), sample=str(ROOT / "data/sample-aircraft.json"),
        )
        return flighttracker.App(args)


@unittest.skipUnless(node_ts_ok(), "node with type stripping is not installed")
class GentleCorrectionTests(unittest.TestCase):
    def test_a_slow_plane_glides_a_small_correction_instead_of_snapping(self) -> None:
        # 110 kt MLAT target, report lands 0.3 NM to the side: 1.0.23 snapped it (about 5 px).
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
s.update([plane({ gsKt: 110, track: 0 })], 0, 0);
const before = s.place(plane(), 5000);
const [lat, lon] = mv(...mv(40.6, -73.8, 0, 110 / 3600 * 5), 90, 0.3);
s.update([plane({ lat, lon, gsKt: 110, track: 0 })], 5000, 0);
let worst = 0, last = s.place(plane(), 5000);
for (let ms = 5033; ms <= 25000; ms += 33) { const p = s.place(plane(), ms); worst = Math.max(worst, nmBetween(p, last)); last = p; }
console.log(JSON.stringify({ first: nmBetween(before, s.place(plane(), 5000)), worst }));
""")
        self.assertLess(out["first"], 1e-6)
        self.assertLess(out["worst"], 0.002, out)  # no frame moves more than ~0.1 px beyond travel

    def test_track_noise_is_averaged_but_a_real_turn_is_not(self) -> None:
        out = run_ts(PRELUDE + """
const s = new MotionSmoother();
const [la, lo] = mv(40.6, -73.8, 90, 0.5);
s.update([plane({ track: 90 })], 0, 0);
s.update([plane({ lat: la, lon: lo, track: 94 })], 5000, 0);
const small = s.place(plane(), 20000).track;
const t = new MotionSmoother();
t.update([plane({ track: 90 })], 0, 0);
t.update([plane({ lat: la, lon: lo, track: 130 })], 5000, 0);
const turn = t.place(plane(), 20000).track;
console.log(JSON.stringify({ small, turn }));
""")
        self.assertAlmostEqual(out["small"], 92, delta=0.5)
        self.assertAlmostEqual(out["turn"], 130, delta=0.5)

    def test_speed_noise_does_not_make_planes_pulse(self) -> None:
        out = run_ts(PRELUDE + """
// Truth: east at 0.1 NM/s. Reports every 5 s with 0.01 NM noise and +/-1.2 s age error.
let seed = 11; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
const s = new MotionSmoother(); const truth = (t) => mv(40.6, -73.8, 90, 0.1 * t);
let last = null, worst = 0, next = 0, back = 0;
for (let ms = 0; ms <= 120000; ms += 33) {
  if (ms >= next) {
    const seen = 0.5 + rnd(); const [lat, lon] = truth(ms / 1000 - seen);
    s.update([plane({ lat: lat + (rnd() - 0.5) * 0.02 * NM, lon, seenSec: seen + (rnd() - 0.5) * 0.4 })], ms, 0);
    next += 5000;
  }
  const p = s.place(plane(), ms);
  if (last && ms > 10000) {
    const kt = nmBetween(p, last) / 0.033 * 3600;
    worst = Math.max(worst, Math.abs(kt - 360) / 360);
    back = Math.max(back, -((p.lon - last.lon)));
  }
  last = p;
}
console.log(JSON.stringify({ worst, back }));
""")
        self.assertLess(out["worst"], 0.15, out)  # speed stays within 15% of the true speed
        self.assertLessEqual(out["back"], 0)


@unittest.skipUnless(node_ts_ok(), "node with type stripping is not installed")
class LabelJuggleTests(unittest.TestCase):
    def test_a_label_on_screen_keeps_its_side_when_a_closer_plane_arrives(self) -> None:
        out = run_ts(LABELS + """
const m = new Map();
placeLabels([item("OLD", 300, 300, { distNm: 9 })], opts(m, 0));
const first = { ...m.get("OLD") };
const out = placeLabels([item("NEW", 300, 330, { distNm: 1 }), item("OLD", 300, 300, { distNm: 9 })], opts(m, 1000));
console.log(JSON.stringify({ kept: at(out, "OLD").ox === first.ox && at(out, "OLD").oy === first.oy, newShown: !!at(out, "NEW") }));
""")
        self.assertTrue(out["kept"])
        self.assertTrue(out["newShown"])

    def test_a_label_holds_through_a_brief_clash_before_moving(self) -> None:
        out = run_ts(LABELS + """
const m = new Map();
const a = placeLabels([item("A", 300, 300)], opts(m, 0))[0];
const block = [{ ...a.box }];
const during = placeLabels([item("A", 300, 300)], opts(m, 100, block))[0];
const still = placeLabels([item("A", 300, 300)], opts(m, 100 + HOP_AFTER_MS - 50, block))[0];
const after = placeLabels([item("A", 300, 300)], opts(m, 200 + HOP_AFTER_MS, block))[0];
console.log(JSON.stringify({ held: during.ox === a.ox && during.oy === a.oy && still.ox === a.ox && still.oy === a.oy,
  moved: after && (after.ox !== a.ox || after.oy !== a.oy) }));
""")
        self.assertTrue(out["held"])
        self.assertTrue(out["moved"])

    def test_a_hidden_label_waits_before_coming_back(self) -> None:
        out = run_ts(LABELS + """
const m = new Map([["A", { ox: 14, oy: -16, hidden: true }]]);
const soon = placeLabels([item("A", 300, 300)], opts(m, 0));
const later = placeLabels([item("A", 300, 300)], opts(m, SHOW_AFTER_MS + 10));
console.log(JSON.stringify({ soon: soon.length, later: later.length }));
""")
        self.assertEqual(out, {"soon": 0, "later": 1})

    def test_still_pictures_place_labels_at_once(self) -> None:
        out = run_ts(LABELS + """
const m = new Map([["A", { ox: 14, oy: -16, hidden: true }]]);
console.log(JSON.stringify({ n: placeLabels([item("A", 300, 300)], opts(m, undefined)).length }));
""")
        self.assertEqual(out["n"], 1)


class DrawingCostTests(unittest.TestCase):
    def test_planes_are_stamped_from_pre_turned_pictures(self) -> None:
        self.assertIn("export function paintAircraftIconFast(", ICONS)
        self.assertIn("export const SPRITE_STEP_DEG = 2;", ICONS)
        self.assertIn("paintAircraftIconFast(", RADAR)
        self.assertNotIn("paintAircraftIcon(", RADAR)

    def test_rings_and_compass_are_drawn_once_and_reused(self) -> None:
        self.assertIn("this.overlayKey !== key", RADAR)

    def test_page_layout_is_not_read_every_frame(self) -> None:
        self.assertIn("private readElementBox(", RADAR)
        self.assertIn("private readBottomHudBox(", RADAR)
        self.assertEqual(RADAR.count("getComputedStyle("), 2)

    def test_labels_are_cached_pictures_that_glide(self) -> None:
        self.assertIn("this.labelSprite(", RADAR)
        self.assertIn("export const LABEL_GLIDE_MS = 70;", RADAR)

    def test_overlapping_planes_keep_a_steady_draw_order(self) -> None:
        self.assertIn("export function drawOrder<", RADAR)
        self.assertIn("drawOrder(", MAIN)
        body = RADAR.split("export function drawOrder<", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("a.id === selectedId", body)
        self.assertIn("a.id < b.id", body)

    def test_maverick_is_still_the_only_icon_set(self) -> None:
        self.assertIn('export type IconSetId = "maverick";', ICONS)

    def test_version_is_at_least_1024_everywhere(self) -> None:
        # 1.0.25 moved on; test_v1025 pins the exact number.
        def key(text: str) -> tuple[int, ...]:
            return tuple(int(x) for x in text.split("."))

        self.assertGreaterEqual(key((ROOT / "VERSION").read_text().strip()), (1, 0, 24))
        self.assertGreaterEqual(key(json.loads((ROOT / "package.json").read_text())["version"]), (1, 0, 24))
        lock = json.loads((ROOT / "package-lock.json").read_text())
        self.assertEqual(lock["version"], lock["packages"][""]["version"])

    def test_changed_files_use_screen_not_glass(self) -> None:
        for name in ("src/smooth.ts", "src/labelplace.ts", "src/icons.ts", "src/radar.ts", "server/adsbfi.py",
                     "scripts/measure-smoothness.mjs", "scripts/sim_feed_server.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("glass", text.lower().replace("glasses", ""), name)


@unittest.skipUnless(shutil.which("google-chrome") or shutil.which("chromium"), "Chrome is not installed")
@unittest.skipUnless(shutil.which("node") and (ROOT / "node_modules/puppeteer-core").is_dir(), "puppeteer-core is not installed")
class BusySkyInChromeTests(unittest.TestCase):
    def test_busy_noisy_sky_keeps_up_on_a_pi_like_cpu(self) -> None:
        env = dict(os.environ)
        env.setdefault("CHROME", shutil.which("google-chrome") or shutil.which("chromium") or "")
        out = subprocess.run(
            ["node", "scripts/measure-smoothness.mjs", "--seconds", "20", "--cpu", "6", "--count", "110",
             "--noise", "0.02", "--lag-jitter", "1.2", "--mlat", "0.15", "--background", "dark", "--weather", "--json"],
            cwd=ROOT, capture_output=True, text=True, timeout=180, env=env,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        m = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertGreater(m["onScope"], 60, m)
        self.assertGreater(m["fps"], 20, m)          # 1.0.23: about 9
        self.assertLess(m["jumpPx"], 1.0, m)         # 1.0.23: about 1.5
        self.assertEqual(m["backwardFrames"], 0, m)
        self.assertLess(m["labelBlinksPerMin"], 180, m)  # 1.0.23: about 235
        self.assertLess(m["labelHopsPerMin"], 220, m)    # 1.0.23: about 260


if __name__ == "__main__":
    unittest.main()
