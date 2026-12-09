"""Destination lookup by callsign: parsing, caching, and graceful failure."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

import route  # noqa: E402


def answer(iata="ABQ", icao="KABQ", city="Albuquerque"):
    return json.dumps({"response": {"flightroute": {"destination": {
        "iata_code": iata, "icao_code": icao, "municipality": city}}}}).encode()


class FakeApi:
    def __init__(self):
        self.calls = []
        self.mode = "ok"

    def __call__(self, url):
        self.calls.append(url)
        if self.mode == "down":
            raise OSError("network down")
        if self.mode == "unknown" or url.endswith("ZZZ999"):
            return 404, b'{"response":"unknown callsign"}'
        if self.mode == "garbage":
            return 200, b"<html>oops</html>"
        if self.mode == "no-iata":
            return 200, answer(iata="", icao="EGLL", city="London")
        return 200, answer()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class ParseTests(unittest.TestCase):
    def test_destination_code_and_city(self):
        self.assertEqual(route.parse_route(200, answer()), {"code": "ABQ", "city": "Albuquerque"})

    def test_icao_when_no_iata(self):
        self.assertEqual(route.parse_route(200, answer(iata="", icao="egll", city="London")), {"code": "EGLL", "city": "London"})

    def test_unknown_or_bad_answer(self):
        self.assertIsNone(route.parse_route(404, b""))
        with self.assertRaises(ValueError):
            route.parse_route(200, b"<html>")
        self.assertIsNone(route.parse_route(200, b'{"response":"unknown callsign"}'))
        self.assertIsNone(route.parse_route(200, b'{"response":{"flightroute":{"destination":null}}}'))

    def test_callsign_cleaning(self):
        self.assertEqual(route.clean_callsign(" skw4012 "), "SKW4012")
        self.assertEqual(route.clean_callsign("NKS123"), "NKS123")  # Spirit airline, not a registration
        for bad in ("", None, "12345", "ABCDEF", "A", "AB CD12", "../../etc", "DAL546;x", "N123AB"):
            self.assertIsNone(route.clean_callsign(bad), bad)

    def test_fetch_refuses_other_hosts(self):
        for url in ("http://api.adsbdb.com/x", "https://example.com/x"):
            with self.assertRaises(ValueError):
                route.default_fetch(url)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.clock = Clock()
        self.cache = route.RouteCache(fetch=self.api, clock=self.clock)

    def test_lookup_and_cache(self):
        self.assertEqual(self.cache.lookup("SKW4012")["destination"], {"code": "ABQ", "city": "Albuquerque"})
        self.cache.lookup("skw4012")
        self.assertEqual(len(self.api.calls), 1)
        self.clock.t += route.FOUND_TTL + 1
        self.cache.lookup("SKW4012")
        self.assertEqual(len(self.api.calls), 2)

    def test_unknown_route_is_cached_and_shows_nothing(self):
        self.assertIsNone(self.cache.lookup("ZZZ999")["destination"])
        self.cache.lookup("ZZZ999")
        self.assertEqual(len(self.api.calls), 1)
        self.clock.t += route.UNKNOWN_TTL + 1
        self.cache.lookup("ZZZ999")
        self.assertEqual(len(self.api.calls), 2)

    def test_network_failure_shows_nothing_and_retries_soon(self):
        self.api.mode = "down"
        self.assertEqual(self.cache.lookup("SKW4012"), {"callsign": "SKW4012", "destination": None})
        self.api.mode = "ok"
        self.cache.lookup("SKW4012")
        self.assertEqual(len(self.api.calls), 1)  # still inside the short error wait
        self.clock.t += route.ERROR_TTL + 1
        self.assertEqual(self.cache.lookup("SKW4012")["destination"]["code"], "ABQ")

    def test_garbage_answer_shows_nothing(self):
        self.api.mode = "garbage"
        self.assertIsNone(self.cache.lookup("SKW4012")["destination"])

    def test_registration_callsign_is_not_looked_up(self):
        self.assertIsNone(self.cache.lookup("N123AB")["destination"])
        self.assertIsNone(self.cache.lookup("")["destination"])
        self.assertEqual(self.api.calls, [])

    def test_cache_is_bounded(self):
        for i in range(route.MAX_ENTRIES + 20):
            self.cache.lookup(f"AB{i}")
        self.assertLessEqual(len(self.cache.entries), route.MAX_ENTRIES)


class FrontEndTests(unittest.TestCase):
    def test_detail_shows_destination_only_when_known(self):
        main = (ROOT / "src" / "main.ts").read_text()
        self.assertIn('if (destination) fields.push(["DEST", destination, "wide"]);', main)
        self.assertIn("/api/route?callsign=", main)


if __name__ == "__main__":
    unittest.main()
