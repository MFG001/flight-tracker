"""TFR color by kind: FAA type text and 14 CFR section."""
from __future__ import annotations

import json
import math
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

import tfr  # noqa: E402


def detail_xml(rule: str) -> str:
    return (
        f"<X><Not><codeType>{rule}</codeType>"
        "<dateEffective>2020-01-01T00:00:00</dateEffective><dateExpire>2099-01-01T00:00:00</dateExpire>"
        "<aseTFRArea><valDistVerUpper>3000</valDistVerUpper><uomDistVerUpper>FT</uomDistVerUpper>"
        "<valDistVerLower>0</valDistVerLower><uomDistVerLower>FT</uomDistVerLower></aseTFRArea></Not></X>"
    )


class ColorTests(unittest.TestCase):
    def test_by_type_text(self):
        self.assertEqual(tfr.tfr_color("VIP"), "#FF0080")
        self.assertEqual(tfr.tfr_color("SECURITY"), "#FF0080")
        self.assertEqual(tfr.tfr_color("HAZARDS"), "#FF8C00")
        self.assertEqual(tfr.tfr_color("SPACE OPERATIONS"), "#00D8FF")
        self.assertEqual(tfr.tfr_color("SPACE"), "#00D8FF")
        self.assertEqual(tfr.tfr_color("AIRSHOW"), "#FFD400")
        self.assertEqual(tfr.tfr_color("SPORTING EVENT"), "#FFD400")
        self.assertEqual(tfr.tfr_color("UAS PUBLIC GATHERING"), "#C0C0C0")
        self.assertEqual(tfr.tfr_color("SPECIAL"), "#C0C0C0")
        self.assertEqual(tfr.tfr_color(""), "#C0C0C0")

    def test_by_cfr_section(self):
        self.assertEqual(tfr.tfr_color("", "91.141"), "#FF0080")
        self.assertEqual(tfr.tfr_color("", "99.7"), "#FF0080")
        self.assertEqual(tfr.tfr_color("", "91.137(a)(2)"), "#FF8C00")
        self.assertEqual(tfr.tfr_color("", "91.143"), "#00D8FF")
        self.assertEqual(tfr.tfr_color("", "91.145"), "#FFD400")
        self.assertEqual(tfr.tfr_color("TFR", "SPECIAL"), "#C0C0C0")

    def test_short_labels_used_on_screen(self):
        self.assertEqual(tfr.tfr_color(tfr.type_label("HAZARDS")), "#FF8C00")
        self.assertEqual(tfr.tfr_color(tfr.type_label("SPACE OPERATIONS")), "#00D8FF")

    def test_rule_read_from_detail(self):
        self.assertEqual(tfr.parse_detail(detail_xml("91.137(a)(3)"))["rule"], "91.137(a)(3)")
        self.assertEqual(tfr.parse_detail(detail_xml("44812"))["rule"], "")


def circle(lat, lon, nm, n=32):
    return [[lon + nm / 60 * math.sin(2 * math.pi * i / n) / math.cos(math.radians(lat)),
             lat + nm / 60 * math.cos(2 * math.pi * i / n)] for i in range(n + 1)]


class ViewColorTests(unittest.TestCase):
    def test_view_includes_color_per_tfr(self):
        kinds = [("9/0001", "VIP", "91.141"), ("9/0002", "HAZARDS", "91.137(a)(1)"),
                 ("9/0003", "SPACE OPERATIONS", "91.143"), ("9/0004", "SPECIAL", "91.145"),
                 ("9/0005", "UAS PUBLIC GATHERING", "44812")]
        lst = [{"notam_id": n, "type": t} for n, t, _ in kinds]
        feats = [{"type": "Feature", "id": f"V_TFR_LOC.{n}",
                  "geometry": {"type": "Polygon", "coordinates": [circle(40.64 + 0.08 * i, -73.78, 1.5)]}}
                 for i, (n, _, _) in enumerate(kinds)]
        rules = {n.replace("/", "_"): r for n, _, r in kinds}

        def fetch(url, limit):
            if url == tfr.LIST_URL:
                return json.dumps(lst).encode()
            if url == tfr.SHAPES_URL:
                return json.dumps({"type": "FeatureCollection", "features": feats}).encode()
            return detail_xml(rules[url.rsplit("detail_", 1)[1][:-4]]).encode()

        cache = tfr.TfrCache(fetch=fetch)
        cache.refresh()
        view = cache.view(40.64, -73.78, 20)
        colors = {t["id"]: t["color"] for t in view["tfrs"]}
        self.assertEqual(colors, {
            "9/0001": "#FF0080", "9/0002": "#FF8C00", "9/0003": "#00D8FF",
            "9/0004": "#FFD400", "9/0005": "#C0C0C0",
        })


if __name__ == "__main__":
    unittest.main()
