"""1.0.29: FAA TFR parsing, caching and failure handling, the /api/tfr endpoint, and the TFR switch."""
from __future__ import annotations

import argparse
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

import tfr  # noqa: E402
from logic import sanitize_config  # noqa: E402

NOW = 1_800_000_000.0  # fixed clock for the tests (UTC epoch seconds)

LIST_JSON = json.dumps([
    {"notam_id": "6/1111", "facility": "ZNY", "state": "NY", "type": "SECURITY", "description": "near JFK"},
    {"notam_id": "6/2222", "facility": "ZMA", "state": "FL", "type": "HAZARDS", "description": "far away"},
    {"notam_id": "6/3333", "facility": "ZNY", "state": "NY", "type": "VIP", "description": "expired"},
])

def _square(lat, lon, d):
    return [[lon - d, lat - d], [lon + d, lat - d], [lon + d, lat + d], [lon - d, lat + d], [lon - d, lat - d]]

SHAPES_JSON = json.dumps({"type": "FeatureCollection", "features": [
    {"type": "Feature", "id": "V_TFR_LOC.6/1111", "geometry": {"type": "Polygon", "coordinates": [_square(40.7, -73.8, 0.1)]}},
    {"type": "Feature", "id": "V_TFR_LOC.6/2222", "geometry": {"type": "Polygon", "coordinates": [_square(25.7, -80.2, 0.1)]}},
    {"type": "Feature", "id": "V_TFR_LOC.6/3333", "geometry": {"type": "MultiPolygon", "coordinates": [[_square(40.6, -73.7, 0.05)], [_square(40.5, -73.6, 0.05)]]}},
    {"type": "Feature", "id": "V_TFR_LOC.6/4444", "geometry": None},
    {"type": "Feature", "id": "V_TFR_LOC.6/5555", "geometry": {"type": "Polygon", "coordinates": [[[200, 95], [201, 95], [201, 96]]]}},
]})

DETAIL = """<?xml version="1.0" encoding="UTF-8"?>
<XNOTAM-Update><Group><Add><Not>
<dateEffective>{start}</dateEffective>{expire}
<TfrNot><TFRAreaGroup>
<aseTFRArea><valDistVerUpper>{up}</valDistVerUpper><uomDistVerUpper>{upu}</uomDistVerUpper><valDistVerLower>0</valDistVerLower><uomDistVerLower>FT</uomDistVerLower></aseTFRArea>
<aseTFRArea><valDistVerUpper>1500</valDistVerUpper><uomDistVerUpper>FT</uomDistVerUpper><valDistVerLower>500</valDistVerLower><uomDistVerLower>FT</uomDistVerLower></aseTFRArea>
</TFRAreaGroup></TfrNot></Not></Add></Group></XNOTAM-Update>"""


def detail(start="2020-01-01T00:00:00", expire="2099-12-31T00:00:00", up="2500", upu="FT"):
    exp = f"<dateExpire>{expire}</dateExpire>" if expire else ""
    return DETAIL.format(start=start, expire=exp, up=up, upu=upu)


def epoch(text):
    return tfr._parse_time(text)


class FakeFaa:
    """Stands in for tfr.faa.gov. fail=True makes every request raise."""

    def __init__(self):
        self.fail = False
        self.calls = []
        self.details = {
            "6_1111": detail(up="2500"),
            "6_2222": detail(),
            "6_3333": detail(start="2020-01-01T00:00:00", expire="2020-02-01T00:00:00"),
        }

    def __call__(self, url, limit):
        self.calls.append(url)
        if self.fail:
            raise OSError("network down")
        if url == tfr.LIST_URL:
            return LIST_JSON.encode()
        if url == tfr.SHAPES_URL:
            return SHAPES_JSON.encode()
        key = url.rsplit("detail_", 1)[1][:-4]
        if key in self.details:
            return self.details[key].encode()
        raise OSError("404")


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


class ParseTests(unittest.TestCase):
    def test_list(self):
        listing = tfr.parse_list(LIST_JSON)
        self.assertEqual(listing["6/1111"]["type"], "SECURITY")
        with self.assertRaises(ValueError):
            tfr.parse_list('{"not": "a list"}')
        with self.assertRaises(ValueError):
            tfr.parse_list("<html>")

    def test_shapes_keep_polygons_and_skip_bad_ones(self):
        shapes = tfr.parse_shapes(SHAPES_JSON)
        self.assertEqual(sorted(shapes), ["6/1111", "6/2222", "6/3333"])
        self.assertEqual(len(shapes["6/3333"]), 2)  # two areas under one NOTAM
        lat, lon = shapes["6/1111"][0][0]  # (lat, lon) order
        self.assertAlmostEqual(lat, 40.6)
        self.assertAlmostEqual(lon, -73.9)
        with self.assertRaises(ValueError):
            tfr.parse_shapes('{"features": "nope"}')

    def test_detail_altitude_and_dates(self):
        d = tfr.parse_detail(detail(up="180", upu="FL"))
        self.assertEqual(d["upperFt"], 18000)
        self.assertEqual(d["lowerFt"], 0)
        self.assertEqual(d["alt"], "SFC-FL180")
        d = tfr.parse_detail(detail(up="2500"))
        self.assertEqual(d["alt"], "SFC-2500 FT")
        self.assertEqual(d["start"], epoch("2020-01-01T00:00:00"))
        self.assertIsNone(tfr.parse_detail(detail(expire=""))["end"])
        with self.assertRaises(ET_ERRORS):
            tfr.parse_detail("<not xml")

    def test_active_window(self):
        d = tfr.parse_detail(detail(start="2027-01-01T00:00:00", expire="2027-06-01T00:00:00"))
        self.assertFalse(tfr.is_active(d, epoch("2026-12-31T23:00:00")))
        self.assertTrue(tfr.is_active(d, epoch("2027-03-01T00:00:00")))
        self.assertFalse(tfr.is_active(d, epoch("2027-06-02T00:00:00")))
        self.assertTrue(tfr.is_active(None, NOW))  # no detail yet: still shown

    def test_view_overlap(self):
        box = (40.6, -73.9, 40.8, -73.7)
        self.assertTrue(tfr.overlaps_view(box, 40.64, -73.78, 20))
        self.assertTrue(tfr.overlaps_view(box, 41.0, -73.78, 20))  # touches the edge of the view
        self.assertFalse(tfr.overlaps_view(box, 25.7, -80.2, 20))

    def test_type_label(self):
        self.assertEqual(tfr.type_label("UAS PUBLIC GATHERING"), "UAS EVENT")
        self.assertEqual(tfr.type_label(""), "TFR")

    def test_fetch_refuses_other_hosts(self):
        for url in ("http://tfr.faa.gov/x", "https://example.com/x", "file:///etc/passwd"):
            with self.assertRaises(ValueError):
                tfr.default_fetch(url, 10)


import xml.etree.ElementTree as _ET  # noqa: E402
ET_ERRORS = _ET.ParseError


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.faa = FakeFaa()
        self.clock = Clock()
        self.cache = tfr.TfrCache(fetch=self.faa, clock=self.clock)

    def view(self, lat=40.64, lon=-73.78, rng=20):
        self.cache.maybe_refresh_async = lambda: None  # tests refresh by hand
        return self.cache.view(lat, lon, rng)

    def test_only_tfrs_in_view_and_active_are_returned(self):
        self.assertTrue(self.cache.refresh())
        got = self.view()
        self.assertTrue(got["ok"])
        ids = [t["id"] for t in got["tfrs"]]
        self.assertEqual(ids, ["6/1111"])  # 6/2222 is far away, 6/3333 expired in 2020
        t = got["tfrs"][0]
        self.assertEqual(t["label"], "SECURITY 6/1111")
        self.assertEqual(t["alt"], "SFC-2500 FT")
        self.assertEqual(len(t["rings"][0]), 5)
        self.assertEqual(self.view(25.7, -80.2, 20)["tfrs"][0]["id"], "6/2222")

    def test_details_are_cached(self):
        self.cache.refresh()
        self.view()
        before = len(self.faa.calls)
        self.view()
        self.assertEqual(len(self.faa.calls), before)

    def test_failure_before_any_data_says_unavailable(self):
        self.faa.fail = True
        self.assertFalse(self.cache.refresh())
        got = self.view()
        self.assertFalse(got["ok"])
        self.assertFalse(got["available"])
        self.assertEqual(got["error"], "TFR data unavailable")
        self.assertEqual(got["tfrs"], [])

    def test_nothing_fetched_yet_is_pending_not_an_error(self):
        got = self.view()
        self.assertTrue(got["pending"])
        self.assertEqual(got["error"], "")

    def test_failure_keeps_last_good_data(self):
        self.cache.refresh()
        self.view()  # details are read while the FAA site still answers
        self.faa.fail = True
        self.clock.t += tfr.REFRESH_SECONDS + 5
        self.assertFalse(self.cache.refresh())
        got = self.view()
        self.assertEqual([t["id"] for t in got["tfrs"]], ["6/1111"])  # still drawn
        self.assertTrue(got["available"])
        self.assertFalse(got["ok"])  # but flagged as out of date
        self.assertTrue(got["error"])

    def test_old_data_is_dropped_after_two_hours(self):
        self.cache.refresh()
        self.faa.fail = True
        self.clock.t += tfr.KEEP_STALE_SECONDS + 60
        self.cache.refresh()
        got = self.view()
        self.assertEqual(got["tfrs"], [])
        self.assertEqual(got["error"], "TFR data unavailable")

    def test_garbage_from_the_faa_keeps_old_data(self):
        self.cache.refresh()
        good = self.faa.__call__
        self.cache.fetch = lambda url, limit: b"<html>maintenance</html>"
        self.assertFalse(self.cache.refresh())
        self.cache.fetch = good
        self.assertEqual([t["id"] for t in self.view()["tfrs"]], ["6/1111"])

    def test_bad_detail_file_still_draws_the_shape(self):
        self.faa.details["6_1111"] = "<broken"
        self.cache.refresh()
        got = self.view()
        self.assertEqual([t["id"] for t in got["tfrs"]], ["6/1111"])
        self.assertEqual(got["tfrs"][0]["alt"], "")


class ServerTests(unittest.TestCase):
    """/api/tfr serves the display; the TFR switch is saved with the other settings."""

    @classmethod
    def setUpClass(cls):
        import flighttracker as ft
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        args = argparse.Namespace(host="127.0.0.1", port=0, http_port=0, demo=True, config=str(base / "config.json"),
                                  cache=str(base / "cache"), dist=str(ROOT / "dist"), sample=str(ROOT / "data" / "sample-aircraft.json"))
        cls.app = ft.App(args)
        cls.faa = FakeFaa()
        cls.app.tfr = tfr.TfrCache(fetch=cls.faa)
        cls.app.tfr.maybe_refresh_async = lambda: None
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ft.make_handler(cls.app))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.app.gpio.close()
        cls.tmp.cleanup()

    @classmethod
    def call(cls, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=15)
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers={"Content-Type": "application/json"})
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, data

    def config(self):
        return json.loads(self.call("GET", "/api/config")[1])

    def save(self, **patch):
        cfg = self.config()
        cfg.update(patch)
        return self.call("POST", "/api/config", cfg)

    def test_tfr_api_answers_and_fails_soft(self):
        self.app.tfr.refresh()
        status, data = self.call("GET", "/api/tfr?lat=40.64&lon=-73.78&range=20")
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertTrue(body["enabled"])
        self.assertEqual([t["id"] for t in body["tfrs"]], ["6/1111"])
        status, data = self.call("GET", "/api/tfr?lat=oops&lon=&range=x")  # bad numbers fall back to home
        self.assertEqual(status, 200)

    def test_tfr_api_survives_a_broken_cache(self):
        good = self.app.tfr

        class Broken:
            def view(self, *a, **k):
                raise RuntimeError("boom")

        self.app.tfr = Broken()
        try:
            status, data = self.call("GET", "/api/tfr")
        finally:
            self.app.tfr = good
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertEqual(body["tfrs"], [])
        self.assertEqual(body["error"], "TFR data unavailable")

    def test_tfr_toggle_defaults_on_and_hides_shapes(self):
        self.app.tfr.refresh()
        self.assertTrue(self.config()["tfr"]["enabled"])
        self.assertEqual(self.save(tfr={"enabled": False})[0], 200)
        body = json.loads(self.call("GET", "/api/tfr?lat=40.64&lon=-73.78&range=20")[1])
        self.assertFalse(body["enabled"])
        self.assertEqual(body["tfrs"], [])
        self.assertEqual(self.save(tfr={"enabled": True})[0], 200)
        self.assertTrue(json.loads(self.call("GET", "/api/tfr?lat=40.64&lon=-73.78&range=20")[1])["enabled"])


class ConfigTests(unittest.TestCase):
    HOME = {"name": "KJFK", "lat": 40.6399, "lon": -73.7787}

    def test_defaults(self):
        cfg, errors = sanitize_config({"home": self.HOME, "rangeNm": 20})
        self.assertEqual(errors, [])
        self.assertEqual(cfg["tfr"], {"enabled": True})

    def test_tfr_setting(self):
        cfg, _ = sanitize_config({"home": self.HOME, "rangeNm": 20, "tfr": {"enabled": False}})
        self.assertFalse(cfg["tfr"]["enabled"])
        _cfg, errors = sanitize_config({"home": self.HOME, "rangeNm": 20, "tfr": "yes"})
        self.assertTrue(errors)


class FrontEndTests(unittest.TestCase):
    """The display and setup page sources carry the TFR drawing, chip, and switch."""

    def test_sources(self):
        main = (ROOT / "src" / "main.ts").read_text()
        self.assertIn("every(5000, pollTfr);", main)
        self.assertIn("tfrs: config.tfr?.enabled !== false ? tfrShapes.filter((t) => !tfrUpcoming(t, Date.now() / 1000)) : undefined", main)
        index = (ROOT / "index.html").read_text()
        self.assertIn('id="chip-tfr" hidden>TFR DATA UNAVAILABLE', index)
        radar = (ROOT / "src" / "radar.ts").read_text()
        self.assertIn("private drawTfrs(", radar)
        self.assertIn("scene.tfrs && scene.tfrs.length ? scene.tfrs.map(", radar)
        setup = (ROOT / "setup" / "index.html").read_text()
        self.assertIn('id="tfr-on"', setup)
        # The TFR switch is in the ALERTS card and is saved with SAVE ALERTS; there is no separate TFR card.
        alerts = setup[setup.index('<section id="alerts"'):]
        alerts = alerts[:alerts.index("</section>")]
        self.assertIn('id="tfr-on"', alerts)
        self.assertNotIn('<section id="tfr"', setup)
        self.assertNotIn('id="tfr-save"', setup)
        self.assertIn("saveSlice({ alerts: want, tfr: { enabled: $(\"tfr-on\").checked } })", setup)


if __name__ == "__main__":
    unittest.main()
