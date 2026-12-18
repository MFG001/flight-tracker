"""TFR timing: only TFRs active now are shown; upcoming (starts later) and expired TFRs are hidden."""
from __future__ import annotations

import json
import math
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

import tfr  # noqa: E402


def epoch(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


def detail_xml(start: str, expire: str) -> str:
    return (
        f"<X><Not><dateEffective>{start}</dateEffective><dateExpire>{expire}</dateExpire>"
        "<aseTFRArea><valDistVerUpper>3000</valDistVerUpper><uomDistVerUpper>FT</uomDistVerUpper>"
        "<valDistVerLower>0</valDistVerLower><uomDistVerLower>FT</uomDistVerLower></aseTFRArea></Not></X>"
    )


def circle(lat, lon, nm, n=32):
    return [[lon + nm / 60 * math.sin(2 * math.pi * i / n) / math.cos(math.radians(lat)),
             lat + nm / 60 * math.cos(2 * math.pi * i / n)] for i in range(n + 1)]


class FakeClock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def make_cache(dets, clock):
    ids = list(dets)
    lst = [{"notam_id": n, "type": "VIP"} for n in ids]
    feats = [{"type": "Feature", "id": f"V_TFR_LOC.{n}",
              "geometry": {"type": "Polygon", "coordinates": [circle(40.64 + 0.06 * i, -73.78, 1.5)]}}
             for i, n in enumerate(ids)]

    def fetch(url, limit):
        if url == tfr.LIST_URL:
            return json.dumps(lst).encode()
        if url == tfr.SHAPES_URL:
            return json.dumps({"type": "FeatureCollection", "features": feats}).encode()
        start, expire = dets[url.rsplit("detail_", 1)[1][:-4].replace("_", "/")]
        return detail_xml(start, expire).encode()

    cache = tfr.TfrCache(fetch=fetch, clock=clock)
    cache.refresh()
    return cache


class ExpiredTests(unittest.TestCase):
    def test_expired_only_after_end(self):
        d = tfr.parse_detail(detail_xml("2027-01-01T00:00:00", "2027-06-01T00:00:00"))
        self.assertFalse(tfr.is_expired(d, epoch("2026-12-01T00:00:00")))  # upcoming
        self.assertFalse(tfr.is_expired(d, epoch("2027-03-01T00:00:00")))  # active
        self.assertTrue(tfr.is_expired(d, epoch("2027-06-02T00:00:00")))
        self.assertFalse(tfr.is_expired(None, epoch("2027-06-02T00:00:00")))
        self.assertFalse(tfr.is_expired(tfr.parse_detail(detail_xml("", "")), epoch("2099-01-01T00:00:00")))


class ViewTimingTests(unittest.TestCase):
    def test_view_hides_upcoming_and_sends_times(self):
        clock = FakeClock(epoch("2026-12-09T18:00:00"))
        dets = {
            "9/0001": ("2026-12-01T00:00:00", "2099-01-01T00:00:00"),  # active
            "9/0002": ("2026-12-10T14:00:00", "2099-01-01T00:00:00"),  # upcoming
            "9/0003": ("", ""),                                        # no times
            "9/0004": ("2026-12-01T00:00:00", "2026-12-05T00:00:00"),  # expired
        }
        view = make_cache(dets, clock).view(40.64, -73.78, 20)
        got = {t["id"]: (t["start"], t["end"]) for t in view["tfrs"]}
        # 9/0002 has not started yet and 9/0004 has ended: both hidden. 9/0003 has no times: shown.
        self.assertEqual(set(got), {"9/0001", "9/0003"})
        self.assertEqual(got["9/0001"], (epoch("2026-12-01T00:00:00"), epoch("2099-01-01T00:00:00")))
        self.assertEqual(got["9/0003"], (None, None))
        for t in view["tfrs"]:
            self.assertNotIn("color", t)

    def test_upcoming_tfr_appears_once_it_starts(self):
        clock = FakeClock(epoch("2026-12-09T18:00:00"))
        cache = make_cache({"9/0002": ("2026-12-10T14:00:00", "2099-01-01T00:00:00")}, clock)
        self.assertEqual(cache.view(40.64, -73.78, 20)["tfrs"], [])
        clock.t = epoch("2026-12-10T14:00:00")
        self.assertEqual([t["id"] for t in cache.view(40.64, -73.78, 20)["tfrs"]], ["9/0002"])

    def test_screen_does_not_draw_upcoming_tfrs(self):
        main = (ROOT / "src" / "main.ts").read_text()
        self.assertIn("tfrShapes.filter((t) => !tfrUpcoming(t, Date.now() / 1000))", main)

    def test_section_parsing_removed(self):
        self.assertFalse(hasattr(tfr, "tfr_color"))
        self.assertNotIn("rule", tfr.parse_detail(detail_xml("", "")))


class FrontEndTests(unittest.TestCase):
    def test_skyvector_colors(self):
        radar = (ROOT / "src" / "radar.ts").read_text()
        self.assertIn('const TFR_LINE = "#FF0000";', radar)
        self.assertIn('const TFR_LATER = "#FF6000";', radar)
        self.assertIn("export function tfrUpcoming(tfr: TfrShape, nowSec: number): boolean", radar)
        self.assertIn('return typeof tfr.start === "number" && nowSec < tfr.start;', radar)
        # Rechecked with the current time, so the cached picture is rebuilt when a TFR starts.
        self.assertIn("Date.now() / 1000", radar)
        css = (ROOT / "src" / "style.css").read_text()
        self.assertIn("#chip-tfr { color: #FF0000;", css)


if __name__ == "__main__":
    unittest.main()
