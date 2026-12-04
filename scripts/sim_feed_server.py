#!/usr/bin/env python3
"""Display server with simulated adsb.fi traffic, for measuring plane motion.

Runs the real server and the real adsb.fi client (5 second rate limit and
cache), but the network call is replaced by a simulator. Every aircraft really
flies a smooth path. Like adsb.fi, each report is a little old (seen_pos) and
speed and track are rounded. Nothing leaves this computer.

    python3 scripts/sim_feed_server.py --port 8791 [--feed-age 1.2]
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import tempfile
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import adsbfi  # noqa: E402
import flighttracker  # noqa: E402

HOME = (40.6399, -73.7787)
NM = 1 / 60.0


def move(lat: float, lon: float, track: float, nm: float) -> tuple[float, float]:
    rad = math.radians(track)
    return (
        lat + nm * NM * math.cos(rad),
        lon + nm * NM * math.sin(rad) / math.cos(math.radians(lat)),
    )


class Sim:
    """Truth: constant-speed legs with a gentle turn on two aircraft."""

    def __init__(self, seed: int = 7, count: int = 9) -> None:
        rnd = random.Random(seed)
        self.t0 = time.time()
        self.rows = []
        for i in range(count):
            bearing = rnd.uniform(0, 360)
            dist = rnd.uniform(2, 14)
            lat, lon = move(HOME[0], HOME[1], bearing, dist)
            self.rows.append(
                {
                    "hex": f"F2{i:04X}",
                    "flight": f"SIM{100 + i}",
                    "lat": lat,
                    "lon": lon,
                    "track": rnd.uniform(0, 360),
                    "gs": rnd.choice([110, 160, 230, 310, 420, 460]),
                    "turn": rnd.choice([0, 0, 0, 0.6, -0.6]),  # deg per second
                    "alt": rnd.choice([3000, 6500, 12000, 24000, 36000]),
                    "seen": rnd.uniform(0.3, 2.2),
                }
            )

    def truth(self, row: dict, t: float) -> tuple[float, float, float]:
        lat, lon, track = row["lat"], row["lon"], row["track"]
        steps = int(t)
        for _ in range(steps):
            lat, lon = move(lat, lon, track, row["gs"] / 3600.0)
            track = (track + row["turn"]) % 360
        lat, lon = move(lat, lon, track, row["gs"] * (t - steps) / 3600.0)
        return lat, lon, track

    def document(self, feed_age: float) -> dict:
        now = time.time()
        out = []
        for row in self.rows:
            seen = row["seen"] + random.uniform(-0.15, 0.15) + feed_age
            seen = max(0.1, seen)
            lat, lon, track = self.truth(row, now - self.t0 - seen)
            out.append(
                {
                    "hex": row["hex"],
                    "flight": row["flight"],
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "track": round(track, 1),
                    "gs": round(row["gs"] + random.uniform(-3, 3), 1),
                    "alt_baro": row["alt"],
                    "category": "A3",
                    "seen_pos": round(seen, 1),
                    "type": "adsb_icao",
                }
            )
        return {"now": int(now * 1000), "ac": out}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--feed-age", type=float, default=0.0, help="extra seconds the feed is behind")
    parser.add_argument("--background", default="scope")
    parser.add_argument("--dist", default=str(ROOT / "dist"))
    parser.add_argument("--truth", help="write the truth positions as JSON on each request to /tmp path")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="ft-sim-"))
    cfg = json.loads((ROOT / "data" / "config.example.json").read_text())
    cfg["feed"]["mode"] = "adsbfi"
    cfg["feed"]["fallbackDemo"] = False
    cfg["background"] = args.background
    cfg["weather"]["enabled"] = False
    cfg["metar"] = False
    (work / "config.json").write_text(json.dumps(cfg))
    ns = argparse.Namespace(
        host="127.0.0.1", port=args.port, http_port=0, demo=False,
        config=str(work / "config.json"), cache=str(work / "cache"),
        dist=args.dist, sample=str(ROOT / "data" / "sample-aircraft.json"),
    )
    sim = Sim()
    app = flighttracker.App(ns)
    app.adsbfi.fetch = lambda url, agent, timeout: sim.document(args.feed_age)
    if args.truth:
        Path(args.truth).write_text(json.dumps({"t0": sim.t0, "rows": sim.rows}))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), flighttracker.make_handler(app))
    print(f"sim feed on http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
