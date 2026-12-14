"""Range-button "restart" and ~10 s freezes on the round screen (after 1.0.29).

Two costs left a Pi with too little time to draw:
  * the TFR label search (outline points, a grid over each TFR, and spots
    just outside it) was redone on every frame, 30 times a second;
  * during a range change the map, weather and TFR picture was rebuilt on
    every frame, and the rings layer was reallocated on every frame.

These tests draw the real radar code against a counting stand-in for the
canvas, so they run without a browser.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"

HARNESS = r"""
import { RadarView, ZOOM_PLATE_MS, TFR_LABEL_PICK_MS } from "__RADAR__";
const counts = { pip: 0, plateFills: 0, offscreenSizeSets: 0, tfrText: 0, scaled: 0 };
let clock = 1000;
globalThis.performance = { now: () => clock };
let screen = null;
function makeCtx(canvas) {
  const state = { canvas, fillStyle: "#000", font: "", globalAlpha: 1, lineWidth: 1, strokeStyle: "#000" };
  const fns = {
    measureText: (t) => ({ width: String(t).length * 8 }),
    isPointInPath: () => { counts.pip += 1; return true; },
    createRadialGradient: () => ({ addColorStop() {} }),
    createLinearGradient: () => ({ addColorStop() {} }),
    getImageData: (x, y, w, h) => ({ data: new Uint8ClampedArray(w * h * 4) }),
    getLineDash: () => [],
    fillRect: () => { if (canvas !== screen && state.fillStyle === "#070b10") counts.plateFills += 1; },
    fillText: (t) => { if (String(t).startsWith("SECURITY 6/1234")) counts.tfrText += 1; },
    scale: (sx) => { if (canvas === screen && sx !== 1) counts.scaled += 1; },
  };
  return new Proxy(state, {
    get(t, k) { if (k in fns) return fns[k]; if (k in t) return t[k]; return () => undefined; },
    set(t, k, v) { t[k] = v; return true; },
  });
}
class FakeCanvas {
  constructor(isScreen = false) { this._w = 300; this._h = 150; this.isScreen = isScreen; this.style = {}; this.ctx = makeCtx(this); }
  get width() { return this._w; }
  set width(v) { if (!this.isScreen) counts.offscreenSizeSets += 1; this._w = v; }
  get height() { return this._h; }
  set height(v) { if (!this.isScreen) counts.offscreenSizeSets += 1; this._h = v; }
  getContext() { return this.ctx; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 720, height: 720, right: 720, bottom: 720 }; }
}
globalThis.document = { createElement: () => new FakeCanvas(), getElementById: () => null, fonts: { status: "loaded" } };
globalThis.getComputedStyle = () => ({ display: "block", visibility: "visible" });

screen = new FakeCanvas(true);
const radar = new RadarView(screen);
radar.resize(720, 720, 1);
const LAT = 40.64, LON = -73.78;
const ring = [];
for (let i = 0; i <= 90; i += 1) {
  const a = (2 * Math.PI * i) / 90;
  ring.push([LAT + (30 / 60) * Math.cos(a), LON + (30 / 60) * Math.sin(a) / Math.cos((LAT * Math.PI) / 180)]);  // [lat, lon]
}
const tfr = () => ({ id: "6/1234", type: "SECURITY", label: "SECURITY 6/1234", alt: "SFC-17999FT", rings: [ring.map((p) => [...p])] });
const scene = (o = {}) => ({
  style: "dark", rangeNm: 20, centerLat: LAT, centerLon: LON, mapUpDeg: 0, aircraft: [], selectedId: null,
  homeLat: LAT, homeLon: LON, homeName: "HOME", weather: { enabled: false, opacity: 0.6, frameId: null, maxZoom: 7 },
  units: "aviation", capture: false, minZoom: 0, maxZoom: 19, labels: false, sweep: false, sweepPeriodMs: 4000,
  rings: 4, trails: [], iconSet: "maverick", watchOn: false, beyond: [], tfrs: [tfr()], zooming: false, ...o,
});
const tiles = () => null;
const out = { ZOOM_PLATE_MS, TFR_LABEL_PICK_MS };
const step = (s, ms = 33) => { radar.draw(s, tiles, clock); clock += ms; };

// 1. Steady view: the label search runs once, the label is drawn every frame.
step(scene());
out.pipFirst = counts.pip;
for (let i = 0; i < 59; i += 1) step(scene({ tfrs: [tfr()] }));   // a new TFR object each frame, as after a poll
out.pipAfter60 = counts.pip;
out.tfrText60 = counts.tfrText;
step(scene({ centerLat: LAT + 0.05 }));
out.pipAfterMove = counts.pip;
step(scene());

// 2. Range change: picture rebuilt at most every ZOOM_PLATE_MS, then once when it settles.
clock += 2000;
step(scene({ rangeNm: 20 }));
const fillsBefore = counts.plateFills;
const sizeBefore = counts.offscreenSizeSets;
const zoomFrames = 30;
for (let i = 1; i <= zoomFrames; i += 1) step(scene({ rangeNm: 20 - (10 * i) / zoomFrames, zooming: true }));
out.zoomFrames = zoomFrames;
out.zoomRebuilds = counts.plateFills - fillsBefore;
out.zoomScaledFrames = counts.scaled;
out.zoomSizeSets = counts.offscreenSizeSets - sizeBefore;
step(scene({ rangeNm: 10, zooming: false }));
out.settleRebuilds = counts.plateFills - fillsBefore - out.zoomRebuilds;
step(scene({ rangeNm: 10, zooming: false }));
out.afterSettleRebuilds = counts.plateFills - fillsBefore - out.zoomRebuilds - out.settleRebuilds;
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node") and ESBUILD.exists(), "node and esbuild (npm ci) are needed")
class RadarFrameCostTests(unittest.TestCase):
    result: dict

    @classmethod
    def setUpClass(cls) -> None:
        work = Path(tempfile.mkdtemp(prefix="ft-freeze-"))
        cls.addClassCleanup(shutil.rmtree, work, True)
        bundle = work / "radar.mjs"
        subprocess.run(
            [str(ESBUILD), str(ROOT / "src" / "radar.ts"), "--bundle", "--format=esm", "--platform=node",
             "--log-level=error", f"--outfile={bundle}"],
            cwd=ROOT, check=True, capture_output=True, text=True, timeout=120,
        )
        script = work / "run.mjs"
        script.write_text(HARNESS.replace("__RADAR__", bundle.as_uri()), encoding="utf-8")
        done = subprocess.run(["node", str(script)], cwd=work, capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.result = json.loads(done.stdout.strip().splitlines()[-1])

    def test_tfr_label_search_is_not_redone_every_frame(self) -> None:
        r = self.result
        self.assertGreater(r["pipFirst"], 0, r)
        # 1.0.29 searched again on all 60 frames (about 60x the first count).
        self.assertEqual(r["pipAfter60"], r["pipFirst"], r)

    def test_tfr_label_is_still_drawn_on_every_frame(self) -> None:
        self.assertEqual(self.result["tfrText60"], 60, self.result)

    def test_tfr_label_search_runs_again_when_the_view_moves(self) -> None:
        r = self.result
        self.assertGreater(r["pipAfterMove"], r["pipAfter60"], r)

    def test_range_change_does_not_rebuild_the_picture_every_frame(self) -> None:
        r = self.result
        frames_ms = r["zoomFrames"] * 33
        # 1.0.29 rebuilt it on all 30 frames.
        self.assertLessEqual(r["zoomRebuilds"], frames_ms // r["ZOOM_PLATE_MS"] + 1, r)
        self.assertGreater(r["zoomScaledFrames"], 0, r)  # the last picture is scaled in between

    def test_picture_is_rebuilt_once_when_the_range_settles(self) -> None:
        r = self.result
        self.assertEqual(r["settleRebuilds"], 1, r)
        self.assertEqual(r["afterSettleRebuilds"], 0, r)

    def test_rings_layer_is_not_reallocated_during_a_range_change(self) -> None:
        self.assertEqual(self.result["zoomSizeSets"], 0, self.result)


class SourceTests(unittest.TestCase):
    def test_screen_passes_range_change_state(self) -> None:
        main = (ROOT / "src/main.ts").read_text(encoding="utf-8")
        self.assertIn("zooming: rangeShown !== rangeNm", main)

    def test_built_screen_matches_source(self) -> None:
        # The tracked dist/ must be rebuilt from this source.
        js = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "dist/assets").glob("index-*.js"))
        self.assertIn("zooming", js)


if __name__ == "__main__":
    unittest.main()
