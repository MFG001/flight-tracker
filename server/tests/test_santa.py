"""Santa sleigh on Dec 23–Dec 24 local time: live window, visit cadence, altitude, and toggle."""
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
  christmasEveVisits,
  isChristmasEveLocal,
  isSantaLiveLocal,
  parseSantaPreview,
  santaPoseAt,
  santaShouldShow,
  santaVisitsForLocalDay,
  visitActiveAt,
} from "./src/santa.ts";

const window = {
  dec22_2359: isSantaLiveLocal(new Date(2026, 11, 22, 23, 59, 0)),
  dec23_0000: isSantaLiveLocal(new Date(2026, 11, 23, 0, 0, 0)),
  dec23_2359: isSantaLiveLocal(new Date(2026, 11, 23, 23, 59, 0)),
  dec24_0000: isSantaLiveLocal(new Date(2026, 11, 24, 0, 0, 0)),
  dec24_2359: isSantaLiveLocal(new Date(2026, 11, 24, 23, 59, 0)),
  dec25_0000: isSantaLiveLocal(new Date(2026, 11, 25, 0, 0, 0)),
  eveOnlyDec23: isChristmasEveLocal(new Date(2026, 11, 23, 12, 0, 0)),
  eveOnlyDec24: isChristmasEveLocal(new Date(2026, 11, 24, 12, 0, 0)),
};

const visits = christmasEveVisits(2026);
const visitsAgain = christmasEveVisits(2026);
const visitsOtherYear = christmasEveVisits(2027);
const visitsDec23 = santaVisitsForLocalDay(new Date(2026, 11, 23, 12, 0, 0));
const visitsDec24 = santaVisitsForLocalDay(new Date(2026, 11, 24, 12, 0, 0));
const durations = visits.map((v) => v.endMs - v.startMs);
const breaks = visits.slice(1).map((v, i) => v.startMs - visits[i].endMs);
const durationsDec23 = visitsDec23.map((v) => v.endMs - v.startMs);
const breaksDec23 = visitsDec23.slice(1).map((v, i) => v.startMs - visitsDec23[i].endMs);

function scanDay(day) {
  let sawOn = false;
  let sawOff = false;
  for (let minute = 0; minute < 24 * 60; minute += 1) {
    if (visitActiveAt(new Date(2026, 11, day, Math.floor(minute / 60), minute % 60))) sawOn = true;
    else sawOff = true;
  }
  return { sawOn, sawOff };
}

const eveScan = scanDay(24);
const dec23Scan = scanDay(23);
const sawOn = eveScan.sawOn;
const sawOff = eveScan.sawOff;

const alts = [];
for (let i = 0; i < 240; i += 1) {
  const pose = santaPoseAt(new Date(2026, 11, 24, 0, 0, i * 30));
  alts.push(pose.altFt);
}
const altsDec23 = [];
for (let i = 0; i < 240; i += 1) {
  const pose = santaPoseAt(new Date(2026, 11, 23, 0, 0, i * 30));
  altsDec23.push(pose.altFt);
}

function firstActive(day, visitsForDay) {
  const visit = visitsForDay[0];
  const minute = Math.floor(visit.startMs / 60000) + 1;
  return new Date(2026, 11, day, Math.floor(minute / 60), minute % 60, 0);
}

function santaNowParam(when) {
  const pad = (n) => String(n).padStart(2, "0");
  return `santaNow=2026-12-${pad(when.getDate())}T${pad(when.getHours())}:${pad(when.getMinutes())}:00`;
}

const onEve = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview(""), firstActive(24, visitsDec24));
const onDec23 = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview(""), firstActive(23, visitsDec23));
const offToggle = santaShouldShow({ santa: { enabled: false } }, parseSantaPreview(""), firstActive(24, visitsDec24));
const offToggleDec23 = santaShouldShow({ santa: { enabled: false } }, parseSantaPreview(""), firstActive(23, visitsDec23));
const missingToggle = santaShouldShow({}, parseSantaPreview(""), firstActive(24, visitsDec24));
const beforeWindow = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview(""), new Date(2026, 11, 22, 23, 59, 0));
const previewOffDay = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview("santa=preview"), new Date(2026, 11, 22, 15, 0, 0));
const previewToggleOff = santaShouldShow({ santa: { enabled: false } }, parseSantaPreview("santa=preview"), new Date(2026, 11, 24, 12, 0, 0));
const afterMidnight = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview("santaNow=2026-12-25T00:00:00"), new Date(2026, 11, 24, 12, 0, 0));
const forcedDec23 = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview(santaNowParam(firstActive(23, visitsDec23))), new Date(2026, 11, 22, 8, 0, 0));
const forcedEve = santaShouldShow({ santa: { enabled: true } }, parseSantaPreview(santaNowParam(firstActive(24, visitsDec24))), new Date(2026, 11, 22, 8, 0, 0));
const visitOnDec22 = visitActiveAt(new Date(2026, 11, 22, 12, 0, 0));
const visitOnDec25 = visitActiveAt(new Date(2026, 11, 25, 0, 0, 0));

const left = santaPoseAt(new Date(2026, 11, 24, 18, 0, 0), true);
const right = santaPoseAt(new Date(2026, 11, 24, 18, 0, 0), false);

console.log(JSON.stringify({
  window,
  visits,
  same: JSON.stringify(visits) === JSON.stringify(visitsAgain),
  yearDiffers: JSON.stringify(visits) !== JSON.stringify(visitsOtherYear),
  visitsDec23,
  visitsDec24Match: JSON.stringify(visits) === JSON.stringify(visitsDec24),
  daysDiffer: JSON.stringify(visitsDec23) !== JSON.stringify(visitsDec24),
  durations,
  breaks,
  durationsDec23,
  breaksDec23,
  sawOn,
  sawOff,
  sawOnDec23: dec23Scan.sawOn,
  sawOffDec23: dec23Scan.sawOff,
  altMin: Math.min(...alts, ...altsDec23),
  altMax: Math.max(...alts, ...altsDec23),
  SANTA_ALT_MIN_FT,
  SANTA_ALT_MAX_FT,
  onEve,
  onDec23,
  offToggle,
  offToggleDec23,
  missingToggle,
  beforeWindow,
  previewOffDay,
  previewToggleOff,
  afterMidnight,
  forcedDec23,
  forcedEve,
  visitOnDec22,
  visitOnDec25,
  leftFacing: left.facingLeft,
  rightFacing: right.facingLeft,
  leftVx: left.vx,
  rightVx: right.vx,
}));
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

    def test_live_window_is_dec23_through_christmas_eve_until_midnight(self) -> None:
        window = self.data["window"]
        self.assertFalse(window["dec22_2359"])
        self.assertTrue(window["dec23_0000"])
        self.assertTrue(window["dec23_2359"])
        self.assertTrue(window["dec24_0000"])
        self.assertTrue(window["dec24_2359"])
        self.assertFalse(window["dec25_0000"])
        self.assertFalse(window["eveOnlyDec23"])
        self.assertTrue(window["eveOnlyDec24"])
        self.assertFalse(self.data["afterMidnight"])
        self.assertFalse(self.data["beforeWindow"])
        self.assertFalse(self.data["visitOnDec22"])
        self.assertFalse(self.data["visitOnDec25"])
        self.assertTrue(self.data["onDec23"])
        self.assertTrue(self.data["onEve"])
        self.assertTrue(self.data["forcedDec23"])
        self.assertTrue(self.data["forcedEve"])

    def test_visits_last_about_30_minutes_with_random_breaks(self) -> None:
        self.assertTrue(self.data["same"])
        self.assertTrue(self.data["yearDiffers"])
        self.assertTrue(self.data["visitsDec24Match"])
        self.assertTrue(self.data["daysDiffer"])
        self.assertGreaterEqual(len(self.data["visits"]), 8)
        self.assertGreaterEqual(len(self.data["visitsDec23"]), 8)
        for duration in self.data["durations"] + self.data["durationsDec23"]:
            self.assertGreaterEqual(duration, 28 * 60 * 1000)
            self.assertLessEqual(duration, 32 * 60 * 1000)
        self.assertTrue(self.data["breaks"])
        self.assertTrue(self.data["breaksDec23"])
        for brk in self.data["breaks"] + self.data["breaksDec23"]:
            self.assertGreaterEqual(brk, 8 * 60 * 1000)
            self.assertLessEqual(brk, 26 * 60 * 1000)
        self.assertTrue(self.data["sawOn"])
        self.assertTrue(self.data["sawOff"])
        self.assertTrue(self.data["sawOnDec23"])
        self.assertTrue(self.data["sawOffDec23"])

    def test_altitude_stays_between_500_and_45000_ft(self) -> None:
        self.assertGreaterEqual(self.data["altMin"], self.data["SANTA_ALT_MIN_FT"])
        self.assertLessEqual(self.data["altMax"], self.data["SANTA_ALT_MAX_FT"])
        self.assertGreater(self.data["altMax"] - self.data["altMin"], 1000)

    def test_toggle_off_hides_santa_even_on_dec23_and_christmas_eve(self) -> None:
        self.assertFalse(self.data["offToggle"])
        self.assertFalse(self.data["offToggleDec23"])
        self.assertFalse(self.data["previewToggleOff"])
        self.assertTrue(self.data["previewOffDay"])
        self.assertTrue(self.data["missingToggle"])
        self.assertTrue(self.data["leftFacing"])
        self.assertFalse(self.data["rightFacing"])
        self.assertLess(self.data["leftVx"], 0)
        self.assertGreater(self.data["rightVx"], 0)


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
        self.assertIn("Santa sleigh on Dec 23 and Christmas Eve", html)
        self.assertIn("From Dec 23 00:00 local time through Christmas Eve", html)
        self.assertIn("stops at midnight Dec 25", html)
        self.assertIn('saveSlice({ santa: { enabled: on } })', html)

    def test_screen_uses_sleigh_icon_and_star_trail(self) -> None:
        main = (ROOT / "src/main.ts").read_text(encoding="utf-8")
        radar = (ROOT / "src/radar.ts").read_text(encoding="utf-8")
        self.assertIn("santaShouldShow", main)
        self.assertIn("santaTrailPoints", main)
        self.assertIn("paintSantaIcon", radar)
        self.assertIn("paintSantaTrail", radar)
        self.assertTrue((ROOT / "src/santa-sleigh.svg").is_file())
        svg = (ROOT / "src/santa-sleigh.svg").read_text(encoding="utf-8")
        self.assertIn("#FF2424", svg)
        self.assertIn("#00E65A", svg)


if __name__ == "__main__":
    unittest.main()
