"""TFR labels closer to their shapes, and tapping a TFR label shows its details.

The radar checks draw the real radar code against a stand-in for the canvas
and record where each TFR label is drawn, so they run without a browser.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ESBUILD = ROOT / "node_modules" / ".bin" / "esbuild"
sys.path.insert(0, str(ROOT / "server"))

import tfr  # noqa: E402
sys.path.insert(0, str(ROOT / "server" / "tests"))
import test_tfr  # noqa: E402

HARNESS = r"""
import { RadarView } from "__RADAR__";
const texts = [];
let screen = null;
function makeCtx(canvas) {
  const state = { canvas, fillStyle: "#000", font: "", globalAlpha: 1, lineWidth: 1, strokeStyle: "#000" };
  const fns = {
    measureText: (t) => ({ width: String(t).length * 8 }),
    isPointInPath: (x, y) => inside(x, y),
    createRadialGradient: () => ({ addColorStop() {} }),
    createLinearGradient: () => ({ addColorStop() {} }),
    getImageData: (x, y, w, h) => ({ data: new Uint8ClampedArray(w * h * 4) }),
    getLineDash: () => [],
    fillText: (t, x, y) => { if (canvas === screen && /^(SECURITY|VIP|HAZARD)/.test(String(t))) texts.push({ t: String(t), x, y }); },
  };
  return new Proxy(state, {
    get(t, k) { if (k in fns) return fns[k]; if (k in t) return t[k]; return () => undefined; },
    set(t, k, v) { t[k] = v; return true; },
  });
}
class FakeCanvas {
  constructor(isScreen = false) { this._w = 300; this._h = 150; this.isScreen = isScreen; this.style = {}; this.ctx = makeCtx(this); }
  get width() { return this._w; }
  set width(v) { this._w = v; }
  get height() { return this._h; }
  set height(v) { this._h = v; }
  getContext() { return this.ctx; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 720, height: 720, right: 720, bottom: 720 }; }
}
globalThis.document = { createElement: () => new FakeCanvas(), getElementById: () => null, fonts: { status: "loaded" } };
globalThis.getComputedStyle = () => ({ display: "block", visibility: "visible" });

const LAT = 40.64, LON = -73.78;
// Screen geometry of the current test, filled in before drawing.
let circles = [];
function inside(x, y) { return circles.some((c) => Math.hypot(x - c.x, y - c.y) <= c.r); }
function circle(lat, lon, nm, n = 60) {
  const ring = [];
  for (let i = 0; i <= n; i += 1) {
    const a = (2 * Math.PI * i) / n;
    ring.push([lat + (nm / 60) * Math.cos(a), lon + (nm / 60) * Math.sin(a) / Math.cos((LAT * Math.PI) / 180)]);
  }
  return ring;
}
const scene = (tfrs, o = {}) => ({
  style: "dark", rangeNm: 20, centerLat: LAT, centerLon: LON, mapUpDeg: 0, aircraft: [], selectedId: null,
  homeLat: LAT, homeLon: LON, homeName: "HOME", weather: { enabled: false, opacity: 0.6, frameId: null, maxZoom: 7 },
  units: "aviation", capture: false, minZoom: 0, maxZoom: 19, labels: false, sweep: false, sweepPeriodMs: 4000,
  rings: 4, trails: [], iconSet: "maverick", watchOn: false, beyond: [], tfrs, zooming: false, ...o,
});
const out = {};
function run(name, w, h, list, circlesPx) {
  screen = new FakeCanvas(true);
  const radar = new RadarView(screen);
  radar.resize(w, h, 1);
  circles = circlesPx;
  texts.length = 0;
  for (let i = 0; i < 3; i += 1) radar.draw(scene(list), () => null, 1000 + i * 33);
  const labels = {};
  for (const e of texts) labels[e.t.split(" ")[1]] = { x: e.x, y: e.y - 1 };
  const hits = {};
  for (const [id, p] of Object.entries(labels)) {
    hits[id] = radar.hitTestTfr(p.x, p.y);
    hits[id + " above"] = radar.hitTestTfr(p.x, p.y - 18);   // finger padding above the label
  }
  hits.far = radar.hitTestTfr(w / 2, h - 4);
  out[name] = { labels, hits, recorded: radar.tfrLabelHits.map((h) => h.id) };
}
// Pixels per NM on the round screen: ring radius (324 - 28) / 20 NM.
const PPN = 296 / 20;
const px = (lat, lon) => ({ x: 360 + (lon - LON) * Math.cos((LAT * Math.PI) / 180) * 60 * PPN, y: 360 - (lat - LAT) * 60 * PPN });

// 1. A 6 NM circle near the middle: the label goes to the middle of the circle.
{
  const c = px(LAT + 0.02, LON - 0.02);
  run("middle", 720, 720, [{ id: "4/0001", type: "SECURITY", label: "SECURITY 4/0001", alt: "SFC-3000 FT", rings: [circle(LAT + 0.02, LON - 0.02, 6)] }], [{ ...c, r: 6 * PPN }]);
  out.middle.center = { ...c, r: 6 * PPN };
}
// 2. A 4 NM circle near the top right edge of the round screen: the label stays
//    close to the circle and wholly inside the round screen.
{
  const c = px(40.86, -73.55);
  run("edge", 720, 720, [{ id: "6/0003", type: "VIP", label: "VIP 6/0003", alt: "SFC-3000 FT", rings: [circle(40.86, -73.55, 4)] }], [{ ...c, r: 4 * PPN }]);
  out.edge.center = { ...c, r: 4 * PPN };
}
// 3. No TFRs: no label boxes to tap.
{
  screen = new FakeCanvas(true);
  const radar = new RadarView(screen);
  radar.resize(720, 720, 1);
  radar.draw(scene([]), () => null, 1000);
  out.none = { recorded: radar.tfrLabelHits.length, hit: radar.hitTestTfr(360, 360) };
}
console.log(JSON.stringify(out));
"""

DETAIL_XML = """<X><Not><dateEffective>2026-12-19T20:45:00</dateEffective><dateExpire>2026-12-22T22:00:00</dateExpire>
<txtDescrUSNS>USNS TEXT</txtDescrUSNS>
<txtDescrTraditional>!FDC 6/3916 ZLA CA..AIRSPACE SAN DIEGO, CALIFORNIA..TEMPORARY
   FLIGHT   RESTRICTIONS.</txtDescrTraditional>
<aseTFRArea><valDistVerUpper>4999</valDistVerUpper><uomDistVerUpper>FT</uomDistVerUpper>
<valDistVerLower>0</valDistVerLower><uomDistVerLower>FT</uomDistVerLower></aseTFRArea></Not></X>"""


class TfrDescriptionTests(unittest.TestCase):
    def test_detail_keeps_the_notam_text(self) -> None:
        d = tfr.parse_detail(DETAIL_XML)
        self.assertEqual(d["notam"], "!FDC 6/3916 ZLA CA..AIRSPACE SAN DIEGO, CALIFORNIA..TEMPORARY FLIGHT RESTRICTIONS.")
        self.assertEqual(d["alt"], "SFC-4999 FT")

    def test_detail_falls_back_to_the_usns_text(self) -> None:
        d = tfr.parse_detail(DETAIL_XML.replace("<txtDescrTraditional>!FDC 6/3916 ZLA CA..AIRSPACE SAN DIEGO, CALIFORNIA..TEMPORARY\n   FLIGHT   RESTRICTIONS.</txtDescrTraditional>", ""))
        self.assertEqual(d["notam"], "USNS TEXT")

    def test_detail_without_text(self) -> None:
        self.assertEqual(tfr.parse_detail("<X><Not></Not></X>")["notam"], "")


class TfrViewTextTests(unittest.TestCase):
    def test_view_sends_the_place_and_the_notam_text(self) -> None:
        faa = test_tfr.FakeFaa()
        faa.details["6_1111"] = test_tfr.detail().replace("</Not>", "<txtDescrTraditional>!FDC 6/1111 TEST NOTAM</txtDescrTraditional></Not>")
        cache = tfr.TfrCache(fetch=faa)
        cache.refresh()
        cache.maybe_refresh_async = lambda: None
        got = cache.view(40.64, -73.78, 20)["tfrs"][0]
        self.assertEqual(got["description"], "near JFK")
        self.assertEqual(got["notam"], "!FDC 6/1111 TEST NOTAM")


class TfrDetailSourceTests(unittest.TestCase):
    def test_screen_opens_tfr_details_from_a_label_tap(self) -> None:
        main = (ROOT / "src/main.ts").read_text(encoding="utf-8")
        self.assertIn("radar.hitTestTfr(", main)
        self.assertIn("openTfrDetail(tfrHit)", main)
        self.assertIn('document.querySelector("#td-close")', main)
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="tfr-detail"', html)
        self.assertIn('id="td-text"', html)

    def test_built_screen_has_tfr_details(self) -> None:
        js = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "dist/assets").glob("index-*.js"))
        self.assertIn("tfr-detail", js)


@unittest.skipUnless(shutil.which("node") and ESBUILD.exists(), "node and esbuild (npm ci) are needed")
class TfrLabelPlacementTests(unittest.TestCase):
    result: dict

    @classmethod
    def setUpClass(cls) -> None:
        work = Path(tempfile.mkdtemp(prefix="ft-tfr-labels-"))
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

    def test_label_sits_at_the_middle_of_its_tfr(self) -> None:
        r = self.result["middle"]
        label = r["labels"]["4/0001"]
        c = r["center"]
        self.assertLess(abs(label["x"] - c["x"]), 12, r)
        self.assertLess(abs(label["y"] - c["y"]), 12, r)

    def test_edge_tfr_label_stays_near_its_shape_and_inside_the_screen(self) -> None:
        r = self.result["edge"]
        label = r["labels"]["6/0003"]
        c = r["center"]
        box_w = len("VIP 6/0003 · SFC-3000 FT") * 8 + 16
        # The label overlaps the circle across its width, and is level with its middle.
        self.assertLess(label["x"] - box_w / 2, c["x"] + c["r"], r)
        self.assertGreater(label["x"] + box_w / 2, c["x"] - c["r"], r)
        self.assertLess(abs(label["y"] - c["y"]), c["r"], r)
        for sx in (-1, 1):
            for sy in (-1, 1):
                self.assertLessEqual(((label["x"] + sx * box_w / 2 - 360) ** 2 + (label["y"] + sy * 12 - 360) ** 2) ** 0.5, 354.5, r)

    def test_tapping_a_tfr_label_finds_that_tfr(self) -> None:
        for name, tid in (("middle", "4/0001"), ("edge", "6/0003")):
            hits = self.result[name]["hits"]
            self.assertEqual(hits[tid], tid, self.result[name])
            self.assertEqual(hits[tid + " above"], tid, self.result[name])
            self.assertIsNone(hits["far"], self.result[name])
            self.assertEqual(self.result[name]["recorded"], [tid])

    def test_no_tfrs_means_nothing_to_tap(self) -> None:
        self.assertEqual(self.result["none"], {"recorded": 0, "hit": None})


if __name__ == "__main__":
    unittest.main()
