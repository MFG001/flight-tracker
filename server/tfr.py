"""Flight Tracker: active FAA Temporary Flight Restrictions (TFRs) drawn on the map.

Source: the FAA's own TFR site, tfr.faa.gov (public, no key):
  * https://tfr.faa.gov/tfrapi/getTfrList        JSON list of active TFRs
  * https://tfr.faa.gov/geoserver/TFR/ows ...    GeoJSON outlines (circles are already polygons)
  * https://tfr.faa.gov/download/detail_<id>.xml XML detail: altitudes and dates

The outlines come from one request and are cached. Altitudes and dates come
from the small detail file of each TFR, fetched only when that TFR is near the
view, and cached too. Every request has a timeout and a size limit. If the FAA
site fails, the last good data is kept and the status says so.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
from datetime import datetime, timezone
from typing import Any, Callable

LIST_URL = "https://tfr.faa.gov/tfrapi/getTfrList"
SHAPES_URL = (
    "https://tfr.faa.gov/geoserver/TFR/ows?service=WFS&version=1.1.0&request=GetFeature"
    "&typeName=TFR:V_TFR_LOC&outputFormat=application/json&srsname=EPSG:4326"
)
DETAIL_URL = "https://tfr.faa.gov/download/detail_{id}.xml"
ALLOWED_HOST = "tfr.faa.gov"

REFRESH_SECONDS = 12 * 60        # outlines and list: every 12 minutes
RETRY_SECONDS = 2 * 60           # after a failure, try again sooner
KEEP_STALE_SECONDS = 2 * 60 * 60  # last good data is still drawn for up to 2 hours
DETAIL_REFRESH_SECONDS = 60 * 60
TIMEOUT_SECONDS = 10
MAX_BYTES = 6_000_000
MAX_DETAIL_BYTES = 400_000
MAX_DETAIL_FETCHES_PER_CALL = 6
MAX_SHOWN = 40

TYPE_NAMES = {
    "HAZARDS": "HAZARD",
    "VIP": "VIP",
    "SECURITY": "SECURITY",
    "SPACE OPERATIONS": "SPACE",
    "UAS PUBLIC GATHERING": "UAS EVENT",
    "SPECIAL": "SPECIAL",
}

Fetcher = Callable[[str, int], bytes]


# ---- parsing (pure functions, unit tested) ---------------------------------

def parse_list(text: str) -> dict[str, dict[str, str]]:
    """getTfrList JSON -> {notam_id: {"type", "state", "description"}}."""
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("TFR list is not a list")
    out: dict[str, dict[str, str]] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        notam = str(item.get("notam_id") or "").strip()
        if notam:
            out[notam] = {
                "type": str(item.get("type") or "").strip(),
                "state": str(item.get("state") or "").strip(),
                "description": str(item.get("description") or "").strip(),
            }
    return out


def _ring(coords: Any) -> list[tuple[float, float]] | None:
    pts: list[tuple[float, float]] = []
    if not isinstance(coords, list):
        return None
    for pair in coords:
        try:
            lon, lat = float(pair[0]), float(pair[1])
        except (TypeError, ValueError, IndexError):
            return None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        pts.append((lat, lon))
    return pts if len(pts) >= 3 else None


def parse_shapes(text: str) -> dict[str, list[list[tuple[float, float]]]]:
    """GeoJSON FeatureCollection -> {notam_id: [ring, ...]} with rings as (lat, lon).

    Polygon and MultiPolygon outer rings are kept. Features with no shape are skipped.
    A TFR made of several areas has several rings under one id.
    """
    data = json.loads(text)
    feats = data.get("features") if isinstance(data, dict) else None
    if not isinstance(feats, list):
        raise ValueError("TFR shapes are not a FeatureCollection")
    out: dict[str, list[list[tuple[float, float]]]] = {}
    for feat in feats:
        if not isinstance(feat, dict):
            continue
        fid = str(feat.get("id") or "")
        notam = fid.split(".", 1)[1] if "." in fid else fid
        geom = feat.get("geometry")
        if not notam or not isinstance(geom, dict):
            continue
        kind = geom.get("type")
        polys = [geom.get("coordinates")] if kind == "Polygon" else geom.get("coordinates") if kind == "MultiPolygon" else []
        for poly in polys or []:
            if isinstance(poly, list) and poly:
                ring = _ring(poly[0])
                if ring:
                    out.setdefault(notam, []).append(ring)
    return out


def _parse_time(value: str) -> float | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "")).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _vertical(val: str, uom: str) -> int | None:
    try:
        n = float(val)
    except (TypeError, ValueError):
        return None
    return int(round(n * 100)) if (uom or "").upper() == "FL" else int(round(n))


def _alt_text(feet: int | None, upper: bool) -> str:
    if feet is None:
        return ""
    if feet <= 0:
        return "SFC"
    if feet >= 18000 or (upper and feet >= 17999):
        return f"FL{int(round(feet / 100)):03d}"
    return f"{feet} FT"


def parse_detail(text: str) -> dict[str, Any]:
    """Detail XML -> {"lowerFt","upperFt","alt","start","end"}. Times are UTC epoch seconds or None."""
    root = ET.fromstring(text)
    uppers: list[int] = []
    lowers: list[int] = []
    for area in root.iter("aseTFRArea"):
        up = _vertical((area.findtext("valDistVerUpper") or ""), area.findtext("uomDistVerUpper") or "FT")
        lo = _vertical((area.findtext("valDistVerLower") or ""), area.findtext("uomDistVerLower") or "FT")
        if up is not None:
            uppers.append(up)
        if lo is not None:
            lowers.append(lo)
    upper = max(uppers) if uppers else None
    lower = min(lowers) if lowers else None
    start = end = None
    note = next(root.iter("Not"), None)
    if note is not None:
        start = _parse_time(note.findtext("dateEffective") or "")
        end = _parse_time(note.findtext("dateExpire") or "")
    alt = ""
    if upper is not None:
        alt = f"{_alt_text(lower if lower is not None else 0, False)}-{_alt_text(upper, True)}"
    rule = ""
    for code in root.iter("codeType"):
        text = (code.text or "").strip()
        if re.match(r"^(91\.\d{3}|99\.\d)", text):
            rule = text
            break
    return {"lowerFt": lower, "upperFt": upper, "alt": alt, "start": start, "end": end, "rule": rule}


# TFR colors by kind. SkyVector draws every TFR the same way (red when active,
# orange when it starts later), so these are the fallback colors chosen for us:
# security/VIP red-magenta, hazard/fire orange, space cyan, airshow/sports yellow,
# anything else light gray.
TFR_SECURITY = "#FF0080"
TFR_HAZARD = "#FF8C00"
TFR_SPACE = "#00D8FF"
TFR_AIRSHOW = "#FFD400"
TFR_OTHER = "#C0C0C0"


def tfr_color(kind: str, rule: str = "") -> str:
    """Color for one TFR from its FAA type text and 14 CFR section (e.g. "91.137(a)(1)")."""
    kind = (kind or "").strip().upper()
    rule = (rule or "").strip()
    if kind in ("VIP", "SECURITY") or rule.startswith("91.141") or rule.startswith("99.7"):
        return TFR_SECURITY
    if kind.startswith("HAZARD") or rule.startswith("91.137"):
        return TFR_HAZARD
    if kind.startswith("SPACE") or rule.startswith("91.143"):
        return TFR_SPACE
    if "AIRSHOW" in kind or "AIR SHOW" in kind or "SPORT" in kind or "STADIUM" in kind or rule.startswith("91.145"):
        return TFR_AIRSHOW
    return TFR_OTHER


def is_active(detail: dict[str, Any] | None, now: float) -> bool:
    """No detail yet counts as active (the FAA list only holds current and upcoming ones)."""
    if not detail:
        return True
    start, end = detail.get("start"), detail.get("end")
    if start is not None and now < start:
        return False
    if end is not None and now > end:
        return False
    return True


def type_label(raw: str) -> str:
    raw = (raw or "").strip().upper()
    if not raw:
        return "TFR"
    return TYPE_NAMES.get(raw, raw[:14])


def bbox(rings: list[list[tuple[float, float]]]) -> tuple[float, float, float, float]:
    lats = [p[0] for r in rings for p in r]
    lons = [p[1] for r in rings for p in r]
    return min(lats), min(lons), max(lats), max(lons)


def overlaps_view(box: tuple[float, float, float, float], lat: float, lon: float, range_nm: float) -> bool:
    """True when the TFR's box touches the square view around (lat, lon). range_nm is the ring radius."""
    reach = range_nm * 1.45  # the round screen shows a little beyond the outer ring
    dlat = reach / 60.0
    dlon = reach / (60.0 * max(0.2, math.cos(math.radians(lat))))
    s, w, n, e = box
    return not (n < lat - dlat or s > lat + dlat or e < lon - dlon or w > lon + dlon)


def thin(ring: list[tuple[float, float]], max_points: int = 90) -> list[tuple[float, float]]:
    if len(ring) <= max_points:
        return ring
    step = len(ring) / max_points
    return [ring[int(i * step)] for i in range(max_points)]


# ---- network + cache --------------------------------------------------------

def default_fetch(url: str, limit: int) -> bytes:
    parts = urlparse(url)
    if parts.scheme != "https" or parts.hostname != ALLOWED_HOST:
        raise ValueError("TFR source must be https://tfr.faa.gov")
    request = urllib.request.Request(url, headers={"User-Agent": "FlightTracker/1.0.29", "Accept": "*/*"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - host checked above
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("TFR response too large")
    return data


class TfrCache:
    """Outlines for every active TFR, refreshed every REFRESH_SECONDS in the background."""

    def __init__(self, fetch: Fetcher = default_fetch, clock: Callable[[], float] = time.time):
        self.fetch = fetch
        self.clock = clock
        self.lock = threading.Lock()
        self.tfrs: dict[str, dict[str, Any]] = {}
        self.details: dict[str, tuple[float, dict[str, Any] | None]] = {}
        self.good_at = 0.0       # last time outlines were fetched OK
        self.tried_at = 0.0
        self.error = ""
        self.running = False

    # -- refresh ---------------------------------------------------------
    def refresh(self) -> bool:
        """Fetch list and outlines now. Keeps the old data when anything fails."""
        now = self.clock()
        try:
            listing = parse_list(self.fetch(LIST_URL, MAX_BYTES).decode("utf-8", "replace"))
            shapes = parse_shapes(self.fetch(SHAPES_URL, MAX_BYTES).decode("utf-8", "replace"))
        except Exception as exc:  # network, JSON, or format problem: keep the last good data
            with self.lock:
                self.tried_at = now
                self.error = f"{type(exc).__name__}: {exc}"[:200]
            return False
        fresh: dict[str, dict[str, Any]] = {}
        for notam, rings in shapes.items():
            meta = listing.get(notam, {})
            fresh[notam] = {
                "id": notam,
                "type": type_label(meta.get("type", "")),
                "rings": rings,
                "box": bbox(rings),
            }
        with self.lock:
            self.tfrs = fresh
            self.good_at = now
            self.tried_at = now
            self.error = ""
        return True

    def maybe_refresh_async(self) -> None:
        now = self.clock()
        with self.lock:
            wait = REFRESH_SECONDS if not self.error and self.good_at else RETRY_SECONDS
            due = now - max(self.tried_at, 0.0) >= wait
            if self.running or not due:
                return
            self.running = True
        threading.Thread(target=self._run, name="flight-tracker-tfr", daemon=True).start()

    def _run(self) -> None:
        try:
            self.refresh()
        finally:
            with self.lock:
                self.running = False

    # -- details (altitude and dates) -------------------------------------
    def _detail(self, notam: str, budget: list[int]) -> dict[str, Any] | None:
        now = self.clock()
        with self.lock:
            cached = self.details.get(notam)
        if cached and now - cached[0] < DETAIL_REFRESH_SECONDS:
            return cached[1]
        if budget[0] <= 0:
            return cached[1] if cached else None
        budget[0] -= 1
        try:
            url = DETAIL_URL.format(id=notam.replace("/", "_"))
            detail = parse_detail(self.fetch(url, MAX_DETAIL_BYTES).decode("utf-8", "replace"))
        except Exception:
            detail = cached[1] if cached else None
            with self.lock:
                self.details[notam] = (now - DETAIL_REFRESH_SECONDS + 120, detail)  # retry in 2 minutes
            return detail
        with self.lock:
            self.details[notam] = (now, detail)
        return detail

    # -- answer for the display -------------------------------------------------
    def view(self, lat: float, lon: float, range_nm: float, fetch_details: bool = True) -> dict[str, Any]:
        self.maybe_refresh_async()
        now = self.clock()
        with self.lock:
            age = now - self.good_at if self.good_at else None
            tfrs = list(self.tfrs.values())
            failing = bool(self.error)
            pending = not self.good_at and not self.error
        have = age is not None and age <= KEEP_STALE_SECONDS
        # "ok" means the data is current. After a failure the old shapes stay on the map.
        ok = have and not failing and age is not None and age <= REFRESH_SECONDS * 3
        shapes: list[dict[str, Any]] = []
        if have:
            budget = [MAX_DETAIL_FETCHES_PER_CALL if fetch_details else 0]
            near = [t for t in tfrs if overlaps_view(t["box"], lat, lon, range_nm)]
            near.sort(key=lambda t: t["id"])
            for t in near:
                detail = self._detail(t["id"], budget)
                if not is_active(detail, now):
                    continue
                alt = (detail or {}).get("alt", "")
                shapes.append({
                    "id": t["id"],
                    "type": t["type"],
                    "color": tfr_color(t["type"], (detail or {}).get("rule", "")),
                    "label": f"{t['type']} {t['id']}",
                    "alt": alt,
                    "rings": [[[round(p[0], 4), round(p[1], 4)] for p in thin(r)] for r in t["rings"]],
                })
                if len(shapes) >= MAX_SHOWN:
                    break
        return {
            "ok": bool(ok),
            "available": bool(have),
            "pending": bool(pending),
            "updated": self.good_at or None,
            "error": "" if (ok or pending) else ("TFR data unavailable" if not have else "TFR data may be out of date"),
            "tfrs": shapes,
        }
