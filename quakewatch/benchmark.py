"""Scores the detector on many past earthquakes, quiet periods and distant quakes.

The sample is drawn with a fixed seed, so two versions of the detector can be
compared on exactly the same cases. Results are appended to a JSON-lines file
as they finish, and a rerun continues where the last one stopped.
"""
import json
import logging
import random
import urllib.error
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np

from . import fdsn, physics, replay
from .engine import Engine, Settings
from .timefmt import iso, parse

log = logging.getLogger("quakewatch")

# name: (latitude, longitude, radius km, data centre)
REGIONS = {
    "Southern California": (36.0, -118.0, 250, "earthscope"),
    "Northern California": (38.5, -122.5, 250, "earthscope"),
    "Nevada": (38.5, -118.5, 200, "earthscope"),
    "Utah": (40.7, -112.0, 250, "earthscope"),
    "Oklahoma": (36.0, -97.5, 200, "earthscope"),
    "Alaska": (61.5, -150.0, 300, "earthscope"),
    "Hawaii": (19.4, -155.3, 200, "earthscope"),
    "Puerto Rico": (18.0, -66.8, 200, "earthscope"),
    "Costa Rica": (9.8, -84.0, 250, "earthscope"),
    "Chile": (-33.0, -71.0, 300, "earthscope"),
    "Italy": (42.8, 13.2, 200, "ingv"),
    "Greece": (38.3, 22.0, 250, "noa"),
    "New Zealand": (-41.7, 174.0, 250, "geonet"),
}
FIRST, LAST = "2015-01-01T00:00:00", "2026-12-01T00:00:00"
ALERT_MAGNITUDE = 4.5
MAX_STATIONS = 50
MIN_STATIONS = 8            # with recordings; fewer is not a fair test
LATENCY_S = 5.0


def build_cases(per_region=20, quiet_per_region=4, distant=40, seed=2026,
                first=FIRST, last=LAST):
    rng = random.Random(seed)
    cases, seen = [], set()
    for name, (lat, lon, radius, _) in REGIONS.items():
        quakes = fdsn.fetch_catalogue(lat, lon, radius, first, last, 4.5, max_depth=60)
        big = [q for q in quakes if q[3] >= 6]
        rest = [q for q in quakes if q[3] < 6]
        rng.shuffle(rest)
        for t, qlat, qlon, mag, place, depth in big + rest[:max(per_region - len(big), 0)]:
            if t in seen:                       # two regions can overlap
                continue
            seen.add(t)
            cases.append({"kind": "quake", "region": name, "time": t, "lat": qlat,
                          "lon": qlon, "magnitude": mag, "depth": depth, "place": place})
        for _ in range(quiet_per_region):
            cases.append({"kind": "quiet", "region": name, "seconds": 900,
                          "time": float(rng.randrange(int(parse(first)), int(parse(last))))})
    great = fdsn.fetch_catalogue(0, 0, 20000, first, last, 7.2)
    rng.shuffle(great)
    for t, qlat, qlon, mag, place, depth in great[:distant]:
        far = [n for n, r in REGIONS.items()
               if 2000 < physics.distance_km(qlat, qlon, r[0], r[1]) < 10000]
        if far:
            cases.append({"kind": "distant", "region": rng.choice(far), "time": t,
                          "lat": qlat, "lon": qlon, "magnitude": mag, "depth": depth,
                          "place": place})
    for c in cases:
        c["id"] = f"{c['kind']}-{c['region'].replace(' ', '')}-{c['time']:.0f}"
    return cases


def _first_p(case, lat, lon):
    from obspy.taup import TauPyModel
    degrees = float(physics.distance_km(case["lat"], case["lon"], lat, lon)) / 111.2
    arrivals = TauPyModel("iasp91").get_travel_times(max(case["depth"], 0), degrees)
    return case["time"] + arrivals[0].time


def run_case(case, cache, latency=LATENCY_S):
    lat, lon, radius, center = REGIONS[case["region"]]
    result = dict(case)
    if case["kind"] == "quake":
        start, end = case["time"] - 45, case["time"] + 75
        lat, lon, radius = case["lat"], case["lon"], 200
    elif case["kind"] == "distant":
        p = _first_p(case, lat, lon)
        start, end = p - 90, p + 240
    else:
        start, end = case["time"], case["time"] + case["seconds"]
    channels = fdsn.fetch_channels(lat, lon, radius, iso(start), iso(end), "*", center,
                                   MAX_STATIONS, cache)
    traces = fdsn.fetch_waveforms(channels, iso(start), iso(end), center,
                                  cache if case["kind"] != "quiet" else None)
    have = {t[0] for t in traces}
    channels = [c for c in channels if c.key in have]
    stations = {c.station: (c.lat, c.lon) for c in channels}
    result["stations"] = len(stations)
    if len(stations) < MIN_STATIONS:
        return {**result, "outcome": "untestable"}
    # Every event is judged as if home were nearby, so only size matters.
    settings = Settings("benchmark", lat, lon, alert_magnitude=ALERT_MAGNITUDE,
                        alert_intensity=0.0)
    engine = Engine(channels, settings)
    replay.run(engine, traces, replay.Clock(), latency_s=latency)

    known = fdsn.fetch_catalogue(lat, lon, radius + 300, iso(start - 60), iso(end), 0)
    result["false_alerts"], result["oversized"] = [], []
    for e in engine.events:
        near = [q for q in known if abs(q[0] - e.origin) < 20
                and physics.distance_km(q[1], q[2], e.lat, e.lon) < 200]
        if e.alerted is None:
            continue
        row = {"time": e.origin, "lat": e.lat, "lon": e.lon,
               "magnitude": e.alert_info["magnitude"], "stations": e.alert_info["stations"],
               "period": e.period}
        if not near:
            result["false_alerts"].append(row)
        elif max(q[3] for q in near) < ALERT_MAGNITUDE - 1:
            result["oversized"].append({**row, "true": max(q[3] for q in near)})
    if case["kind"] != "quake":
        return {**result, "outcome": "done"}

    dist = sorted(float(physics.distance_km(lat, lon, *p)) for p in stations.values())
    result["fourth_station_km"] = round(dist[3], 1)
    bearing = np.sort([np.degrees(np.arctan2((b - lon) * np.cos(np.radians(lat)), a - lat))
                       for a, b in stations.values()])
    result["gap"] = round(float(np.max(np.diff(np.append(bearing, bearing[0] + 360)))))
    match = [e for e in engine.events if abs(e.origin - case["time"]) < 15
             and physics.distance_km(e.lat, e.lon, lat, lon) < 100]
    if not match:
        near = [e for e in engine.events if abs(e.origin - case["time"]) < 40]
        return {**result, "outcome": "mislocated" if near else "missed"}
    e = max(match, key=lambda e: (e.alerted is not None, len(e.picks)))
    result.update(
        detected_after=round(e.detected - case["time"], 1),
        found_magnitude=e.magnitude, status=e.status, period=e.period,
        location_error=round(float(physics.distance_km(e.lat, e.lon, lat, lon)), 1))
    if e.alerted is None:
        return {**result, "outcome": "no_alert"}
    since = e.alerted - case["time"]
    reach = np.arange(0, 400, 1.0)
    shaken = reach[physics.s_travel_time(reach, max(case["depth"], 1)) <= since]
    return {**result, "outcome": "alerted", "alerted_after": round(since, 1),
            "alert_magnitude": e.alert_info["magnitude"],
            "blind_km": float(shaken[-1]) if len(shaken) else 0.0}


def _safe(case, cache, latency=LATENCY_S):
    for attempt in range(3):
        try:
            return run_case(case, cache, latency)
        except urllib.error.HTTPError as e:
            if e.code == 404:                   # some centres say "no data" this way
                return {**case, "outcome": "untestable", "stations": 0}
            error = repr(e)
        except Exception as e:
            error = repr(e)
    return {**case, "outcome": "error", "error": error}


def run(path, cache, workers=3, limit=None, latency=LATENCY_S, **sample):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cases = build_cases(**sample)
    done = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r["outcome"] != "error":
                done[r["id"]] = r
    todo = [c for c in cases if c["id"] not in done]
    random.Random(1).shuffle(todo)
    todo = todo[:limit]
    print(f"{len(cases)} cases, {len(done)} already done, running {len(todo)}", flush=True)
    with (ProcessPoolExecutor(workers) as pool,
          open(path, "a", encoding="utf-8", newline="\n") as out):
        futures = [pool.submit(_safe, c, cache, latency) for c in todo]
        for n, f in enumerate(as_completed(futures), 1):
            r = f.result()
            done[r["id"]] = r
            out.write(json.dumps(r) + "\n")
            out.flush()
            if n % 20 == 0 or n == len(todo):
                print(f"  {n}/{len(todo)}", flush=True)
    return [done[c["id"]] for c in cases if c["id"] in done]


def summary(results):
    """Plain-text scorecard."""
    out = []
    quakes = [r for r in results if r["kind"] == "quake"]
    tested = [r for r in quakes if r["outcome"] not in ("untestable", "error")]
    out.append(f"Earthquakes: {len(quakes)} sampled, {len(tested)} testable "
               f"({sum(r['outcome'] == 'error' for r in quakes)} errors)")
    out.append("size        tested found alerted  missed  size error      detect  blind")
    for lo, hi in ((4.5, 5), (5, 5.5), (5.5, 6), (6, 6.5), (6.5, 10)):
        g = [r for r in tested if lo <= r["magnitude"] < hi]
        if not g:
            continue
        found = [r for r in g if "detected_after" in r]
        alerted = [r for r in g if r["outcome"] == "alerted"]
        err = [r["found_magnitude"] - r["magnitude"] for r in found
               if r["found_magnitude"] is not None]
        mid = lambda v: f"{np.median(v):.1f}" if len(v) else "-"      # noqa: E731
        out.append(f"M{lo:.1f}-{hi:<5.1f} {len(g):6d} {len(found):5d} {len(alerted):7d} "
                   f"{len(g) - len(found):7d}  "
                   + (f"{np.mean(err):+.2f} +/- {np.std(err):.2f}" if err else "-" * 14)
                   + f" {mid([r['detected_after'] for r in found]):>6} s"
                   + f" {mid([r['blind_km'] for r in alerted]):>5} km")
    out.append("\nregion                tested found alerted")
    for name in REGIONS:
        g = [r for r in tested if r["region"] == name]
        out.append(f"{name:21s} {len(g):6d} {sum('detected_after' in r for r in g):5d} "
                   f"{sum(r['outcome'] == 'alerted' for r in g):7d}")
    for kind, label in (("quake", "during earthquakes"), ("quiet", "in quiet periods"),
                        ("distant", "from great distant earthquakes")):
        g = [r for r in results if r["kind"] == kind and "false_alerts" in r]
        hours = f", {len(g) * 0.25:.1f} hours" if kind == "quiet" else ""
        out.append(f"False alerts {label}: {sum(len(r['false_alerts']) for r in g)} "
                   f"in {len(g)} windows{hours}; small quakes oversized into alerts: "
                   f"{sum(len(r['oversized']) for r in g)}")
    return "\n".join(out)
