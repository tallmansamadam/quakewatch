"""Score the on-site alarm on real recordings from low-cost sensors.

    python benchmark/local_sensors.py

Uses the OpenEEW archive by Grillo (CC BY-SA 4.0, https://openeew.com): MEMS
accelerometers in Mexico and Chile, 2017-2020. About 200 MB is downloaded to
.cache/openeew. Each sensor is treated as if it stood in your own home, alone.
"""
import argparse
import datetime as dt
import json
import random
import shutil
import statistics
import time
import urllib.error
import urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import numpy as np

from quakewatch import fdsn, local
from quakewatch import physics as ph

BASE = "https://grillo-openeew.s3.amazonaws.com/"
CACHE = Path(".cache/openeew")
AREAS = {"mx": (17, -98.5, 600), "cl": (-33, -71, 900)}
SPLIT = 1546300800                # 2019-01-01: the alarm level was set on data before it
CHUNK, NETWORK_S = 8, 0.1         # samples per packet, delay on a home network


def fetch(key):
    path = CACHE / key.replace("/", "_").replace("=", "-")
    if not path.exists():
        if shutil.disk_usage(".").free < 3e9:
            raise SystemExit("less than 3 GB of disk space left")
        for attempt in range(3):
            try:
                with urllib.request.urlopen(BASE + key, timeout=30) as r:
                    body = r.read()
                break
            except urllib.error.HTTPError as e:
                if e.code not in (403, 404):
                    raise
                body = b""            # this sensor was off
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(1)
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return path.read_text()


def keys(country, device, start, end):
    for t in range(int(start // 300 * 300), int(end) + 1, 300):
        u = dt.datetime.fromtimestamp(t, dt.timezone.utc)
        yield (f"records/country_code={country}/device_id={device}/year={u:%Y}/month={u:%m}"
               f"/day={u:%d}/hour={u:%H}/{u:%M}.jsonl")


def build_cases():
    devices = [json.loads(line) for c in AREAS
               for line in fetch(f"devices/country_code={c}/devices.jsonl").splitlines()]
    cases, rng = [], random.Random(5)
    for country, (lat, lon, radius) in AREAS.items():
        for q in fdsn.fetch_catalogue(lat, lon, radius, "2017-12-01T00:00:00",
                                      "2020-07-15T00:00:00", 4.8, max_depth=100):
            for d in devices:
                if (d["country_code"] == country
                        and d["effective_from"] <= q[0] <= d["effective_to"]
                        and ph.distance_km(q[1], q[2], d["latitude"], d["longitude"]) < 250):
                    cases.append((d, q, list(keys(country, d["device_id"], q[0] - 60, q[0] + 100))))
    for country, device in sorted({(d["country_code"], d["device_id"]) for d in devices}):
        for _ in range(12):
            t = rng.uniform(1.513e9, 1.594e9)
            d = [d for d in devices if d["device_id"] == device
                 and d["country_code"] == country and d["effective_from"] <= t <= d["effective_to"]]
            if d:
                cases.append((d[0], None, [next(keys(country, device, t, t))]))
    return cases


def run_case(case, loss):
    device, quake, names = case
    rows = sorted((json.loads(line) for n in names for line in fetch(n).splitlines()),
                  key=lambda r: r["device_t"])
    if len(rows) < 60 or (quake and rows[0]["device_t"] > quake[0] - 25):
        return None
    xyz = [np.array([r[a] for a in "xyz"], float) / 100 for r in rows]          # gal to m/s^2
    vertical = "xyz".index(device["vertical_axis"])
    step = float(np.median(np.diff([r["device_t"] for r in rows]))) / xyz[0].shape[1]
    sensor = local.Sensor(local.SensorConfig("s", "", 1.0, rows[0]["sr"]))
    rng, alarms = np.random.default_rng(1), []
    for r, a in zip(rows, xyz):
        for j in range(0, a.shape[1], CHUNK):
            if rng.random() < loss:
                continue
            t = r["device_t"] + j * step
            now = t + CHUNK * step + NETWORK_S
            sensor.add(t, a[vertical, j:j + CHUNK], now)
            if sensor.alarmed == now and (not alarms or now - alarms[-1] > local.HOLD_S):
                alarms.append(now)
    out = {"device": device["country_code"] + device["device_id"], "time": rows[0]["device_t"],
           "seconds": len(rows) * xyz[0].shape[1] * step}
    if not quake:
        return {**out, "kind": "quiet", "alarms": len(alarms)}
    t = np.concatenate([r["device_t"] + np.arange(a.shape[1]) * step for r, a in zip(rows, xyz)])
    a = np.concatenate(xyz, axis=1)
    gal = 100 * np.sqrt(((a - np.median(a, axis=1, keepdims=True)) ** 2).sum(axis=0))
    dist = float(ph.distance_km(quake[1], quake[2], device["latitude"], device["longitude"]))
    depth = max(quake[5], 1)
    first = quake[0] + float(ph.p_travel_time(dist, depth)) - 8
    last = quake[0] + float(ph.s_travel_time(dist, depth)) + 60
    during = (t > first) & (t < last)
    if during.sum() < 500:
        return None
    peak = np.log10(max(gal[during].max(), 0.01))
    # Intensity from peak acceleration, Worden et al. (2012); V starts at 61 gal.
    mmi = 1.78 + 1.55 * peak if peak < 1.57 else -1.60 + 3.70 * peak
    strong = t[during & (gal >= 61)]
    alarm = next((x for x in alarms if first < x < last), None)
    return {**out, "kind": "quake", "time": quake[0], "magnitude": quake[3],
            "distance_km": round(dist), "intensity": round(float(mmi), 1),
            "alarmed": alarm is not None,
            "lead_s": round(float(strong[0]) - alarm, 1) if alarm and len(strong) else None}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--loss", type=float, default=0, help="share of packets to lose")
    p.add_argument("--output", default="benchmark/local-sensors.jsonl")
    args = p.parse_args()
    cases = build_cases()
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(fetch, dict.fromkeys(k for c in cases for k in c[2])))
    with ProcessPoolExecutor(8) as pool:
        results = [r for r in pool.map(run_case, cases, [args.loss] * len(cases), chunksize=8) if r]
    Path(args.output).write_text("".join(json.dumps(r) + "\n" for r in results),
                                 encoding="utf-8", newline="\n")
    for name, keep in (("before 2019", lambda r: r["time"] < SPLIT),
                       ("2019 onward", lambda r: r["time"] >= SPLIT)):
        quakes = [r for r in results if r["kind"] == "quake" and keep(r)]
        quiet = [r for r in results if r["kind"] == "quiet" and keep(r)]
        strong = [r for r in quakes if r["intensity"] >= 5]
        leads = [r["lead_s"] for r in strong if r["lead_s"] is not None]
        print(f"\n{name}: {len(quakes)} recordings of {len({r['time'] for r in quakes})} quakes")
        print(f"  intensity V+: {sum(r['alarmed'] for r in strong)} of {len(strong)} alarmed, "
              f"{sum(x > 0 for x in leads)} before strong shaking; seconds of warning: "
              f"median {statistics.median(leads):.1f}, {min(leads):.1f} to {max(leads):.1f}")
        for low, high in ((4, 5), (3, 4), (0, 3)):
            g = [r for r in quakes if low <= r["intensity"] < high]
            print(f"  intensity {low}-{high}: {sum(r['alarmed'] for r in g)} of {len(g)} alarmed")
        print(f"  quiet: {sum(r['alarms'] for r in quiet)} alarms in "
              f"{sum(r['seconds'] for r in quiet) / 3600:.1f} h")


if __name__ == "__main__":
    main()
