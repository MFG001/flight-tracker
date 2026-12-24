"""Christmas Eve Santa sleigh: live window, visit cadence, altitude, and toggle."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ESBUILD = ROOT / "node_modules" / "esbuild"

from server.logic import DEFAULT_CONFIG, sanitize_config  # noqa: E402


SCRIPT = r"""
import {
  SANTA_ALT_MAX_FT,
  SANTA_ALT_MIN_FT,
  SANTA_CALLSIGN,
  SANTA_CLEAR_PX,
  SANTA_TRAIL_START_PX,
  SANTA_DEST,
  SANTA_GS_MAX_KT,
  SANTA_GS_MIN_KT,
  SANTA_OWNER,
  SANTA_TRAIL_PX,
  SANTA_TYPE,
  christmasEveVisits,
  isChristmasEveLocal,
  parseSantaPreview,
  recordSantaTrail,
  santaAircraft,
  santaFlightTrail,
  santaIconAxes,
  santaPoseAt,
  santaShouldShow,
  visitActiveAt,
} from "./src/santa.ts";
import { formatOwner } from "./src/format.ts";
import { haversineNm } from "./src/geo.ts";

const window = {
  dec23_0000: isChristmasEveLocal(new Date(2026, 11, 23, 0, 0, 0)),
  dec23_2359: isChristmasEveLocal(new Date(2026, 11, 23, 23, 59, 0)),
  dec24_0000: isChristmasEveLocal(new Date(2026, 11, 24, 0, 0, 0)),
  dec24_2359: isChristmasEveLocal(new Date(2026, 11, 24, 23, 59, 0)),
  dec25_0000: isChristmasEveLocal(new Date(2026, 11, 25, 0, 0, 0)),
};

const visits = christmasEveVisits(2026);
const visitsAgain = christmasEveVisits(2026);
const visitsOtherYear = christmasEveVisits(2027);
const durations = visits.map((v) => v.endMs - v.startMs);
const breaks = visits.slice(1).map((v, i) => v.startMs - visits[i].endMs);

function activeAt(h, m, s = 0) {
  return visitActiveAt(new Date(2026, 11, 24, h, m, s));
}

let sawOn = false;
let sawOff = false;
for (let minute = 0; minute < 24 * 60; minute += 1) {
  if (activeAt(Math.floor(minute / 60), minute % 60)) sawOn = true;
  else sawOff = true;
}

const alts = [];
const speeds = [];
for (let i = 0; i < 240; i += 1) {
  const pose = santaPoseAt(new Date(2026, 11, 24, 0, 0, i * 30));
  alts.push(pose.altFt);
  speeds.push(pose.gsKt);
}
const sample = santaAircraft(santaPoseAt(new Date(2026, 11, 24, 18, 0, 0)), { name: "KJFK", lat: 40.64, lon: -73.78 }, 20);

function firstActive() {
  const visit = visits[0];
  const minute = Math.floor(visit.startMs / 60000) + 1;
  return new Date(2026, 11, 24, Math.floor(minute / 60), minute % 60, 0);
}

const onEve = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview(""), firstActive());
const offToggle = santaShouldShow({ santa: { enabled: false } }, parseSantaPreview(""), firstActive());
const missingToggle = santaShouldShow({}, parseSantaPreview(""), firstActive());
const offDec23Start = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview(""), new Date(2026, 11, 23, 0, 0, 0));
const offDec23End = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview(""), new Date(2026, 11, 23, 23, 59, 0));
const visitDec23 = visitActiveAt(new Date(2026, 11, 23, 12, 0, 0));
const visitDec25 = visitActiveAt(new Date(2026, 11, 25, 0, 0, 0));
const previewOffDay = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview("santa=preview"), new Date(2026, 11, 23, 15, 0, 0));
const previewToggleOff = santaShouldShow({ santa: { enabled: false } }, parseSantaPreview("santa=preview"), new Date(2026, 11, 24, 12, 0, 0));
const afterMidnight = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview("santaNow=2026-12-25T00:00:00"), new Date(2026, 11, 24, 12, 0, 0));
const forcedEve = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview("santaNow=2026-12-24T12:00:00"), new Date(2026, 11, 23, 8, 0, 0));

const left = santaPoseAt(new Date(2026, 11, 24, 18, 0, 0), true);
const right = santaPoseAt(new Date(2026, 11, 24, 18, 0, 0), false);

console.log(JSON.stringify({
  window,
  visits,
  same: JSON.stringify(visits) === JSON.stringify(visitsAgain),
  yearDiffers: JSON.stringify(visits) !== JSON.stringify(visitsOtherYear),
  durations,
  breaks,
  sawOn,
  sawOff,
  altMin: Math.min(...alts),
  altMax: Math.max(...alts),
  speedMin: Math.min(...speeds),
  speedMax: Math.max(...speeds),
  SANTA_ALT_MIN_FT,
  SANTA_ALT_MAX_FT,
  SANTA_GS_MIN_KT,
  SANTA_GS_MAX_KT,
  SANTA_CALLSIGN,
  SANTA_TYPE,
  SANTA_OWNER,
  SANTA_DEST,
  sampleCallsign: sample.callsign,
  sampleType: sample.typeCode,
  sampleOwner: sample.owner,
  sampleDest: sample.destination,
  formattedOwner: formatOwner(sample.owner),
  sampleSpeed: sample.gsKt,
  onEve,
  offToggle,
  missingToggle,
  offDec23Start,
  offDec23End,
  visitDec23,
  visitDec25,
  previewOffDay,
  previewToggleOff,
  afterMidnight,
  forcedEve,
  leftFacing: left.facingLeft,
  rightFacing: right.facingLeft,
  leftVx: left.vx,
  rightVx: right.vx,
  liveTrail: liveTrailReport(),
  recordedTrail: recordedTrailReport(),
  path: pathReport(),
  trailBehind: trailBehindReport(),
  axes: {
    NE: santaIconAxes(1, -1),
    SE: santaIconAxes(1, 1),
    SW: santaIconAxes(-1, 1),
    NW: santaIconAxes(-1, -1),
    right: santaIconAxes(2, 0),
    left: santaIconAxes(-2, 0),
  },
}));

function liveTrailReport() {
  const when = firstActive();
  const home = { name: "KJFK", lat: 40.64, lon: -73.78 };
  const rangeNm = 20;
  const ringPx = 296;
  const preview = parseSantaPreview("");
  const show = santaShouldShow({ santa: { enabled: true }, trails: { enabled: false } }, preview, when);
  const trail = santaFlightTrail(when, home, rangeNm, ringPx, preview.facingLeft);
  const head = santaAircraft(santaPoseAt(when, preview.facingLeft), home, rangeNm);
  const pxPerNm = ringPx / rangeNm;
  const distances = trail.map((point) => haversineNm(head.lat, head.lon, point.lat, point.lon) * pxPerNm);
  return {
    show,
    previewForce: preview.force,
    trailsEnabled: false,
    count: trail.length,
    minPx: distances.length ? Math.min(...distances) : 0,
    maxPx: distances.length ? Math.max(...distances) : 0,
    clearPx: SANTA_CLEAR_PX,
    trailStartPx: SANTA_TRAIL_START_PX,
    trailPx: SANTA_TRAIL_PX,
  };
}

function pathReport() {
  const visit = visits[0];
  let minSpeed = Infinity;
  let maxTurn = 0;
  let reverse = 0;
  let prev = santaPoseAt(new Date(2026, 11, 24, 0, 0, 0, visit.startMs + 2000));
  for (let ms = visit.startMs + 3000; ms < visit.endMs - 1000; ms += 500) {
    const pose = santaPoseAt(new Date(2026, 11, 24, 0, 0, 0, ms));
    const speed = Math.hypot(pose.vx, pose.vy);
    if (speed < minSpeed) minSpeed = speed;
    const prevSpeed = Math.hypot(prev.vx, prev.vy) || 1;
    const dot = (pose.vx * prev.vx + pose.vy * prev.vy) / (speed * prevSpeed || 1);
    const turn = Math.acos(Math.max(-1, Math.min(1, dot))) * 180 / Math.PI;
    if (turn > maxTurn) maxTurn = turn;
    if (dot < 0) reverse += 1;
    prev = pose;
  }
  return { minSpeed, maxTurn, reverse };
}

function trailBehindReport() {
  const home = { name: "KJFK", lat: 40.64, lon: -73.78 };
  const rangeNm = 20;
  const ringPx = 296;
  const visit = visits[0];
  const found = { NE: null, SE: null, SW: null, NW: null };
  for (let ms = visit.startMs + 4000; ms < visit.endMs - 4000; ms += 400) {
    const when = new Date(2026, 11, 24, 0, 0, 0, ms);
    const pose = santaPoseAt(when);
    const dx = pose.vx;
    const dy = pose.vy;
    let quad = null;
    if (dx > 0.02 && dy < -0.02) quad = "NE";
    else if (dx > 0.02 && dy > 0.02) quad = "SE";
    else if (dx < -0.02 && dy > 0.02) quad = "SW";
    else if (dx < -0.02 && dy < -0.02) quad = "NW";
    if (!quad || found[quad]) continue;
    const trail = santaFlightTrail(when, home, rangeNm, ringPx, null);
    const head = santaAircraft(pose, home, rangeNm);
    const noseEast = pose.vx;
    const noseNorth = -pose.vy;
    const dots = trail.map((point) => {
      const east = (point.lon - head.lon) * Math.cos(head.lat * Math.PI / 180);
      const north = point.lat - head.lat;
      return east * noseEast + north * noseNorth;
    });
    found[quad] = {
      count: trail.length,
      maxDot: dots.length ? Math.max(...dots) : 0,
      allBehind: dots.length > 0 && dots.every((dot) => dot < 0),
    };
    if (found.NE && found.SE && found.SW && found.NW) break;
  }
  return found;
}

function recordedTrailReport() {
  const home = { name: "KJFK", lat: 40.64, lon: -73.78 };
  let points = [];
  const start = firstActive();
  for (let i = 0; i < 40; i += 1) {
    const when = new Date(start.getTime() + i * 250);
    const ac = santaAircraft(santaPoseAt(when), home, 20);
    points = recordSantaTrail(points, ac.lat, ac.lon, 1000 + i * 250, 120000);
  }
  return { count: points.length, moved: points.length > 2 };
}
"""


@unittest.skipUnless(shutil.which("node") and ESBUILD.exists(), "node and esbuild (npm ci) are needed")
class SantaLogicTests(unittest.TestCase):
    data: dict

    @classmethod
    def setUpClass(cls) -> None:
        script = """
import { build } from "esbuild";
const out = await build({
  stdin: { contents: %s, resolveDir: process.cwd(), loader: "ts" },
  bundle: true, write: false, format: "esm", platform: "node",
});
await import("data:text/javascript;base64," + Buffer.from(out.outputFiles[0].text).toString("base64"));
""" % json.dumps(SCRIPT)
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr or result.stdout)
        cls.data = json.loads(result.stdout.strip().splitlines()[-1])

    def test_live_window_is_christmas_eve_local_until_midnight(self) -> None:
        window = self.data["window"]
        self.assertFalse(window["dec23_0000"])
        self.assertFalse(window["dec23_2359"])
        self.assertTrue(window["dec24_0000"])
        self.assertTrue(window["dec24_2359"])
        self.assertFalse(window["dec25_0000"])
        self.assertFalse(self.data["offDec23Start"])
        self.assertFalse(self.data["offDec23End"])
        self.assertFalse(self.data["visitDec23"])
        self.assertFalse(self.data["visitDec25"])
        self.assertFalse(self.data["afterMidnight"])
        self.assertTrue(self.data["onEve"])

    def test_visits_last_about_30_minutes_with_random_breaks(self) -> None:
        self.assertTrue(self.data["same"])
        self.assertTrue(self.data["yearDiffers"])
        self.assertGreaterEqual(len(self.data["visits"]), 8)
        for duration in self.data["durations"]:
            self.assertGreaterEqual(duration, 28 * 60 * 1000)
            self.assertLessEqual(duration, 32 * 60 * 1000)
        self.assertTrue(self.data["breaks"])
        for brk in self.data["breaks"]:
            self.assertGreaterEqual(brk, 8 * 60 * 1000)
            self.assertLessEqual(brk, 26 * 60 * 1000)
        self.assertTrue(self.data["sawOn"])
        self.assertTrue(self.data["sawOff"])

    def test_altitude_stays_between_500_and_45000_ft(self) -> None:
        self.assertGreaterEqual(self.data["altMin"], self.data["SANTA_ALT_MIN_FT"])
        self.assertLessEqual(self.data["altMax"], self.data["SANTA_ALT_MAX_FT"])
        self.assertGreater(self.data["altMax"] - self.data["altMin"], 1000)

    def test_callsign_is_red1_and_speed_varies(self) -> None:
        self.assertEqual(self.data["SANTA_CALLSIGN"], "RED1")
        self.assertEqual(self.data["sampleCallsign"], "RED1")
        self.assertEqual(self.data["sampleType"], "SLEIGH")
        self.assertEqual(self.data["SANTA_OWNER"], "Santa")
        self.assertEqual(self.data["sampleOwner"], "Santa")
        self.assertEqual(self.data["formattedOwner"], "Santa")
        self.assertEqual(self.data["SANTA_DEST"], "North Pole")
        self.assertEqual(self.data["sampleDest"], "North Pole")
        main = (ROOT / "src/main.ts").read_text(encoding="utf-8")
        self.assertIn('["OWNER", formatOwner(item.owner), "wide"]', main)
        self.assertIn('item.destination || "North Pole"', main)
        self.assertIn('["DEST", destination, "wide"]', main)
        self.assertGreaterEqual(self.data["speedMin"], self.data["SANTA_GS_MIN_KT"])
        self.assertLessEqual(self.data["speedMax"], self.data["SANTA_GS_MAX_KT"])
        self.assertGreater(self.data["speedMax"] - self.data["speedMin"], 40)
        self.assertGreaterEqual(self.data["sampleSpeed"], self.data["SANTA_GS_MIN_KT"])
        self.assertLessEqual(self.data["sampleSpeed"], self.data["SANTA_GS_MAX_KT"])

    def test_toggle_off_hides_santa_even_on_christmas_eve(self) -> None:
        self.assertFalse(self.data["offToggle"])
        self.assertFalse(self.data["previewToggleOff"])
        self.assertTrue(self.data["previewOffDay"])
        self.assertTrue(self.data["missingToggle"])
        self.assertTrue(self.data["leftFacing"])
        self.assertFalse(self.data["rightFacing"])
        self.assertLess(self.data["leftVx"], 0)
        self.assertGreater(self.data["rightVx"], 0)

    def test_live_dec24_trail_shows_when_normal_trails_are_off(self) -> None:
        live = self.data["liveTrail"]
        self.assertTrue(live["show"])
        self.assertFalse(live["previewForce"])
        self.assertFalse(live["trailsEnabled"])
        self.assertGreaterEqual(live["count"], 8)
        self.assertGreaterEqual(live["minPx"], live["trailStartPx"] - 1)
        self.assertLessEqual(live["minPx"], live["trailStartPx"] + 6)
        self.assertGreaterEqual(live["maxPx"], live["trailPx"] * 0.7)
        self.assertEqual(live["trailStartPx"], 35)
        recorded = self.data["recordedTrail"]
        self.assertTrue(recorded["moved"])
        self.assertGreater(recorded["count"], 2)
        main = (ROOT / "src/main.ts").read_text(encoding="utf-8")
        self.assertIn("santaFlightTrail", main)
        self.assertIn("Record even when normal aircraft trails are off", main)
        self.assertNotIn("if (!config.trails?.enabled) {\n    santaTrail", main)
        trail_fn = main[main.index("function santaTrailPoints"):main.index("function santaPrevPosition")]
        self.assertNotIn("config.trails", trail_fn)
        draw = (ROOT / "src/santa-draw.ts").read_text(encoding="utf-8")
        self.assertIn("starSize = 8.5 + 5 * fade", draw)
        self.assertIn("starR * 1.4", draw)
        self.assertIn("alpha * 0.28", draw)
        self.assertIn("lineWidth = 1.5", draw)
        self.assertIn("Math.max(0.42, 1 - point.age * 0.58)", draw)

    def test_icon_keeps_reindeer_in_front_and_santa_upright(self) -> None:
        axes = self.data["axes"]
        for name, dx, dy in (("NE", 1, -1), ("SE", 1, 1), ("SW", -1, 1), ("NW", -1, -1), ("right", 2, 0), ("left", -2, 0)):
            row = axes[name]
            speed = (dx * dx + dy * dy) ** 0.5
            self.assertAlmostEqual(row["nose"]["x"], dx / speed, places=5, msg=name)
            self.assertAlmostEqual(row["nose"]["y"], dy / speed, places=5, msg=name)
            self.assertAlmostEqual(row["sleigh"]["x"], -dx / speed, places=5, msg=name)
            self.assertAlmostEqual(row["sleigh"]["y"], -dy / speed, places=5, msg=name)
            self.assertLessEqual(row["up"]["y"], 1e-9, msg=name)
            self.assertEqual(row["facingLeft"], dx < 0, msg=name)
        radar = (ROOT / "src/radar.ts").read_text(encoding="utf-8")
        self.assertIn("santaScreenMotion", radar)
        self.assertIn("santaIconOrientation(motion.dx, motion.dy)", radar)
        self.assertIn("paintSantaIcon(ctx, orient.facingLeft, SANTA_ICON_LENGTH_PX, orient.rotation)", radar)
        draw = (ROOT / "src/santa-draw.ts").read_text(encoding="utf-8")
        self.assertIn("ctx.rotate(rotation)", draw)
        self.assertIn("if (facingLeft) ctx.scale(-1, 1)", draw)

    def test_path_keeps_moving_without_reversing(self) -> None:
        path = self.data["path"]
        self.assertGreater(path["minSpeed"], 0.002)
        self.assertLess(path["maxTurn"], 80)
        self.assertEqual(path["reverse"], 0)
        santa = (ROOT / "src/santa.ts").read_text(encoding="utf-8")
        self.assertIn("orbitalPose", santa)
        self.assertNotIn("smootherstep", santa)

    def test_trail_stays_behind_the_sleigh_in_all_four_quadrants(self) -> None:
        behind = self.data["trailBehind"]
        for name in ("NE", "SE", "SW", "NW"):
            row = behind[name]
            self.assertIsNotNone(row, name)
            self.assertGreaterEqual(row["count"], 6, name)
            self.assertTrue(row["allBehind"], name)
            self.assertLess(row["maxDot"], 0, name)
        radar = (ROOT / "src/radar.ts").read_text(encoding="utf-8")
        self.assertIn("dx * noseX + dy * noseY < 0", radar)
        santa = (ROOT / "src/santa.ts").read_text(encoding="utf-8")
        self.assertIn("dEast * noseEast + dNorth * noseNorth >= 0", santa)
        self.assertIn("SANTA_TRAIL_START_PX", santa)
        self.assertIn("SANTA_TRAIL_START_PX", radar)
        self.assertIn("distPx < SANTA_TRAIL_START_PX", santa)


class SantaConfigTests(unittest.TestCase):
    def test_default_config_turns_santa_on(self) -> None:
        self.assertEqual(DEFAULT_CONFIG["santa"], {"enabled": True})
        cfg, errors = sanitize_config(deepcopy(DEFAULT_CONFIG))
        self.assertEqual(errors, [])
        self.assertTrue(cfg["santa"]["enabled"])

    def test_missing_santa_field_stays_on(self) -> None:
        payload = deepcopy(DEFAULT_CONFIG)
        payload.pop("santa")
        cfg, errors = sanitize_config(payload)
        self.assertEqual(errors, [])
        self.assertTrue(cfg["santa"]["enabled"])

    def test_toggle_off_is_saved(self) -> None:
        payload = deepcopy(DEFAULT_CONFIG)
        payload["santa"] = {"enabled": False}
        cfg, errors = sanitize_config(payload)
        self.assertEqual(errors, [])
        self.assertFalse(cfg["santa"]["enabled"])

    def test_setup_page_has_santa_toggle_on_by_default(self) -> None:
        html = (ROOT / "setup/index.html").read_text(encoding="utf-8")
        self.assertIn('id="santa-on"', html)
        self.assertIn("checked", html[html.index('id="santa-on"') - 40:html.index('id="santa-on"') + 80])
        self.assertIn("SAVE SANTA", html)
        self.assertIn("Santa sleigh on Christmas Eve", html)
        self.assertIn("from Dec 24 00:00 local time", html)
        self.assertIn("stops at midnight Dec 25", html)
        self.assertNotIn("Dec 23", html)
        self.assertIn('saveSlice({ santa: { enabled: on } })', html)

    def test_screen_uses_sleigh_icon_and_star_trail(self) -> None:
        main = (ROOT / "src/main.ts").read_text(encoding="utf-8")
        radar = (ROOT / "src/radar.ts").read_text(encoding="utf-8")
        self.assertIn("santaShouldShow", main)
        self.assertIn("santaTrailPoints", main)
        self.assertIn("santaFlightTrail", main)
        self.assertIn("paintSantaIcon", radar)
        self.assertIn("paintSantaTrail", radar)
        self.assertIn("santaPrevLat", main)
        self.assertIn("santaIconOrientation", radar)
        santa = (ROOT / "src/santa.ts").read_text(encoding="utf-8")
        self.assertIn("SANTA_ICON_LENGTH_PX = 95", santa)
        self.assertIn('SANTA_CALLSIGN = "RED1"', santa)
        self.assertIn("callsign: SANTA_CALLSIGN", santa)
        self.assertIn("SANTA_CLEAR_PX", radar)
        self.assertIn("isSanta(aircraft) ? SANTA_CALLSIGN", radar)
        self.assertNotIn("paintSantaLabel", radar)
        self.assertNotIn("SANTA1", santa)
        self.assertNotIn("SANTA1", radar)
        self.assertNotIn("SANTA1", main)
        self.assertIn("SANTA_CALLSIGN", main)
        self.assertTrue((ROOT / "src/santa-sleigh.svg").is_file())
        svg = (ROOT / "src/santa-sleigh.svg").read_text(encoding="utf-8")
        self.assertIn("#FF2424", svg)
        self.assertIn("#00E65A", svg)


if __name__ == "__main__":
    unittest.main()
