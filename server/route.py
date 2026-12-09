"""Flight Tracker: destination airport for a flight, looked up by callsign.

ADS-B does not carry a route, so the destination comes from adsbdb.com
(https://api.adsbdb.com/v0/callsign/<callsign>), a free public service that needs
no key. It is a community project, not an official source.

Results are cached per callsign. A callsign with no known route is remembered
too, so it is not asked again soon. If the lookup fails, nothing is shown.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

API_URL = "https://api.adsbdb.com/v0/callsign/{callsign}"
ALLOWED_HOST = "api.adsbdb.com"
TIMEOUT_SECONDS = 6
MAX_BYTES = 200_000

FOUND_TTL = 12 * 60 * 60     # a known route is kept for 12 hours
UNKNOWN_TTL = 60 * 60        # "no route" is kept for 1 hour
ERROR_TTL = 2 * 60           # after a network error, try again in 2 minutes
MAX_ENTRIES = 500

CALLSIGN_RE = re.compile(r"^[A-Z0-9]{2,8}$")
US_REG_RE = re.compile(r"^N[0-9]")

Fetcher = Callable[[str], tuple[int, bytes]]


def clean_callsign(raw: str | None) -> str | None:
    value = (raw or "").strip().upper()
    if not CALLSIGN_RE.match(value):
        return None
    # Must have both letters and digits, like an airline flight (SKW4012).
    if not re.search(r"[A-Z]", value) or not re.search(r"[0-9]", value):
        return None
    # A US registration used as the callsign (N123AB) is not an airline flight.
    if US_REG_RE.match(value):
        return None
    return value


def parse_route(status: int, body: bytes) -> dict[str, str] | None:
    """adsbdb answer -> {"code", "city"} for the destination, or None when there is none."""
    if status != 200:
        return None
    data = json.loads(body.decode("utf-8", "replace"))
    response = data.get("response") if isinstance(data, dict) else None
    route = response.get("flightroute") if isinstance(response, dict) else None
    dest = route.get("destination") if isinstance(route, dict) else None
    if not isinstance(dest, dict):
        return None
    code = str(dest.get("iata_code") or "").strip().upper() or str(dest.get("icao_code") or "").strip().upper()
    if not code:
        return None
    city = str(dest.get("municipality") or "").strip()
    return {"code": code, "city": city}


def default_fetch(url: str) -> tuple[int, bytes]:
    parts = urlparse(url)
    if parts.scheme != "https" or parts.hostname != ALLOWED_HOST:
        raise ValueError("Route source must be https://api.adsbdb.com")
    request = urllib.request.Request(url, headers={"User-Agent": "FlightTracker", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - host checked above
            return response.status, response.read(MAX_BYTES)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


class RouteCache:
    def __init__(self, fetch: Fetcher = default_fetch, clock: Callable[[], float] = time.monotonic):
        self.fetch = fetch
        self.clock = clock
        self.lock = threading.Lock()
        # callsign -> (expires_at, result or None)
        self.entries: dict[str, tuple[float, dict[str, str] | None]] = {}
        self.inflight: set[str] = set()

    def lookup(self, raw: str | None) -> dict[str, Any]:
        """{"callsign", "destination": {"code","city"} | None}. Never raises."""
        callsign = clean_callsign(raw)
        if not callsign:
            return {"callsign": (raw or "").strip().upper(), "destination": None}
        now = self.clock()
        with self.lock:
            hit = self.entries.get(callsign)
            if hit and hit[0] > now:
                return {"callsign": callsign, "destination": hit[1]}
            if callsign in self.inflight:
                # Another request is already asking; answer with what we have (maybe nothing).
                return {"callsign": callsign, "destination": hit[1] if hit else None}
            self.inflight.add(callsign)
        result: dict[str, str] | None = None
        ttl = ERROR_TTL
        try:
            status, body = self.fetch(API_URL.format(callsign=callsign))
            if status == 200 or status == 404:
                result = parse_route(status, body)
                ttl = FOUND_TTL if result else UNKNOWN_TTL
        except Exception:
            result = None
            ttl = ERROR_TTL
        with self.lock:
            self.inflight.discard(callsign)
            self.entries[callsign] = (self.clock() + ttl, result)
            if len(self.entries) > MAX_ENTRIES:
                oldest = min(self.entries, key=lambda key: self.entries[key][0])
                del self.entries[oldest]
        return {"callsign": callsign, "destination": result}
