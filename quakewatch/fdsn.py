"""Station metadata, recorded waveforms and catalogue entries over HTTP."""
import hashlib
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
import warnings
from pathlib import Path

import numpy as np

from . import __version__
from .engine import Channel
from .physics import distance_km

log = logging.getLogger("quakewatch")

DATA_CENTERS = {
    "earthscope": "https://service.earthscope.org",
    "scedc": "https://service.scedc.caltech.edu",
    "ingv": "https://webservices.ingv.it",
    "noa": "https://eida.gein.noa.gr",
    "geonet": "https://service.geonet.org.nz",
}
USGS = "https://earthquake.usgs.gov/fdsnws/event/1/query"


def _get(url, data=None, timeout=180):
    req = urllib.request.Request(
        url, data=data, headers={"User-Agent": f"quakewatch/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read() if r.status != 204 else b""


def _cached(cache, suffix, fetch, *key):
    if cache is None:
        return fetch()
    cache = Path(cache)
    name = hashlib.sha256(repr(key).encode()).hexdigest()[:20] + suffix
    path = cache / name
    if path.exists():
        return path.read_bytes()
    body = fetch()
    cache.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(body)
    tmp.replace(path)
    return body


def fetch_channels(lat, lon, radius_km, start, end, networks="*",
                   center="earthscope", max_stations=120, cache=None, only=None):
    """Vertical broadband and strong-motion channels in a circle.

    `only` limits the choice to a set of channel keys.
    """
    query = urllib.parse.urlencode({
        "net": networks, "cha": "HHZ,HNZ", "level": "channel", "format": "text",
        "latitude": round(lat, 2), "longitude": round(lon, 2),
        "maxradius": round(radius_km / 111.2, 3),
        "starttime": start, "endtime": end}, safe="*,:")
    url = f"{DATA_CENTERS[center]}/fdsnws/station/1/query?{query}"
    text = _cached(cache, ".txt", lambda: _get(url), url).decode("utf-8", "replace")
    return parse_channels(text, lat, lon, max_stations, only)


def parse_channels(text, lat, lon, max_stations, only=None):
    best = {}
    for line in text.splitlines():
        f = [p.strip() for p in line.split("|")]
        if line.startswith("#") or len(f) < 17:
            continue
        try:
            ch = Channel(f[0], f[1], f[2], f[3], float(f[4]), float(f[5]),
                         float(f[11]), "acc" if f[3][1] == "N" else "vel", float(f[14]))
        except (ValueError, IndexError):
            continue
        if ch.scale == 0 or ch.fs < 40 or (only is not None and ch.key not in only):
            continue
        # One location code per site and sensor type: the lowest sample rate.
        key = (ch.station, ch.kind)
        if key not in best or (ch.fs, ch.loc) < (best[key].fs, best[key].loc):
            best[key] = ch
    sites = {ch.station: (ch.lat, ch.lon) for ch in best.values()}
    chosen = spread(sites, lat, lon, max_stations)
    return [ch for ch in best.values() if ch.station in chosen]


def spread(sites, lat, lon, count):
    """Pick stations that cover the whole area evenly.

    Simply taking the nearest ones would leave the edges blind, and distant
    earthquakes are exactly the ones there is time to warn about.
    """
    if len(sites) <= count:
        return set(sites)
    names = list(sites)
    xy = np.array([sites[n] for n in names])
    gap = -distance_km(lat, lon, xy[:, 0], xy[:, 1])      # start nearest home
    chosen, nearest = [], np.full(len(names), np.inf)
    for _ in range(count):
        i = int(np.argmax(gap))
        chosen.append(names[i])
        nearest = np.minimum(nearest, distance_km(*xy[i], xy[:, 0], xy[:, 1]))
        nearest[i] = -1
        gap = nearest
    return set(chosen)


def fetch_event(event_id):
    """Catalogue origin for a USGS event id such as ci38457511."""
    url = USGS + "?" + urllib.parse.urlencode({"eventid": event_id, "format": "geojson"})
    e = json.loads(_get(url, timeout=60))
    lon, lat, depth = e["geometry"]["coordinates"]
    p = e["properties"]
    return {"id": event_id, "time": p["time"] / 1000, "lat": lat, "lon": lon,
            "depth": depth, "magnitude": p["mag"], "title": p["title"]}


def fetch_catalogue(lat, lon, radius_km, start, end, min_magnitude, max_depth=800):
    """Catalogue events in a circle: (time, lat, lon, magnitude, place, depth)."""
    url = USGS + "?" + urllib.parse.urlencode({
        "eventtype": "earthquake", "maxdepth": max_depth,
        "format": "geojson", "latitude": lat, "longitude": lon,
        "maxradiuskm": radius_km, "starttime": start, "endtime": end,
        "minmagnitude": min_magnitude, "orderby": "time-asc"})
    return [(f["properties"]["time"] / 1000, f["geometry"]["coordinates"][1],
             f["geometry"]["coordinates"][0], f["properties"]["mag"],
             f["properties"]["place"], f["geometry"]["coordinates"][2] or 0.0)
            for f in json.loads(_get(url, timeout=60))["features"]
            if f["properties"]["mag"] is not None]


def fetch_waveforms(channels, start, end, center="earthscope", cache=None):
    """Recorded miniSEED, returned as [(key, t0, fs, counts), ...]."""
    url = f"{DATA_CENTERS[center]}/fdsnws/dataselect/1/query"
    out = []
    for i in range(0, len(channels), 40):
        lines = ["quality=B"] if center == "earthscope" else []
        lines += [f"{c.net} {c.sta} {c.loc or '--'} {c.cha} {start} {end}"
                  for c in channels[i:i + 40]]
        body = ("\n".join(lines) + "\n").encode()
        raw = _cached(cache, ".mseed", lambda: _get(url, body), url, body)
        out += decode(raw)
    return out


def decode(raw):
    """miniSEED bytes to [(key, t0, fs, counts), ...]."""
    import io

    from obspy import read
    if not raw:
        return []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        stream = read(io.BytesIO(raw), format="MSEED")
    return [((t.stats.network, t.stats.station, t.stats.location, t.stats.channel),
             t.stats.starttime.timestamp, t.stats.sampling_rate,
             np.asarray(t.data, dtype=float))
            for t in stream if t.stats.npts]
