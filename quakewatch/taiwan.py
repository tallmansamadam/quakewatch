"""Taiwan: detection from ExpTech's TREM-net, a dense network with a fast public feed.

The feed gives each sensor's peak acceleration twice a second instead of the
recording itself, so an event is sized from how hard the ground shakes.

The data is free for non-commercial use, with credit, and unofficial. Taiwan's
Meteorological Act leaves earthquake warnings to the public to the Central
Weather Administration, so what is worked out here stays on this computer.
https://exptech.dev/docs/api/start/license/
"""
import base64
import csv
import gzip
import io
import json
import logging
import math
import time
import urllib.request
from collections import deque

import numpy as np

from . import physics as ph
from .engine import Engine, Station, StationPick

log = logging.getLogger("quakewatch")

STATIONS = ("https://static.core-tnn1.exptech.dev/resource/station",
            "https://static.core-tyo1.exptech.dev/resource/station")
STREAM = "https://api.lb.exptech.dev/api/v1/trem/sse/rts?mode=live"
AGENT = {"User-Agent": "QuakeWatch"}
CREDIT = {"text": "Sensors: ExpTech Studio TREM, non-commercial, unofficial; CWA prevails",
          "title": "資料來源：ExpTech Studio TREM（exptech.dev）・非商業使用・"
                   "非官方資訊，以中央氣象署發布為準",
          "url": "https://exptech.dev/docs/api/start/license/"}

SILENT_S = 10             # two frames a second are normal, so this means a dead line
NOISE_FRAMES = 60         # how much of the recent past tells what is normal for a sensor
MIN_NOISE_FRAMES = 6
SKIP_FRAMES = 2           # the newest frames may already be the earthquake
RISE, RISE_GAL = 1.6, 0.5 # a pick is this much above normal, as a factor and in gal
SURGE = 3.0               # so much above the last seconds is a new wave, not the old one
SURGE_OVER_S = 4.0
BEYOND = 4.0              # times the expected shaking that a known event may still explain
HOLD_S = 8.0              # how long a later wave may still prove to be a new earthquake
QUIET_S = 12              # a sensor can pick again after this long back at normal
LOCATE_WITH = 16          # the first picks settle the location, and this keeps it fast


def covers(lat, lon):
    return 21.5 <= lat <= 25.7 and 119.2 <= lon <= 122.6


def pga(mag, r_km):
    """Peak acceleration in gal at a hypocentral distance (Wu, Shin & Chang, 2001)."""
    return 10 ** (0.00215 + 0.581 * mag - np.log10(r_km + 0.00871 * 10 ** (0.5 * mag))
                  - 0.00414 * r_km)


_MAGS = np.arange(2.0, 8.51, 0.05)


def magnitude(gal, r_km):
    return float(np.interp(gal, pga(_MAGS, r_km), _MAGS))


def basin(mag, lat, lon):
    """Extra shaking on the deep, soft ground of the Taipei Basin.

    Small earthquakes show none. On 30 September 2026 a magnitude 6.0 at 190 km
    shook Taipei about four times as hard as other places, for its distance. One
    earthquake is thin evidence, so this uses twice.
    """
    if not (24.97 <= lat <= 25.15 and 121.38 <= lon <= 121.63):
        return 1.0
    return float(np.interp(mag, (5.5, 6.5), (1.0, 2.0)))


def p_share(depth_km):
    """How hard the P wave shakes compared with the S wave, from recordings of 2026."""
    return float(np.interp(depth_km, (30, 90), (0.35, 1.0)))


def intensity(gal):
    """Modified Mercalli intensity from peak acceleration (Worden et al., 2012)."""
    x = math.log10(max(gal, 0.1))
    return float(np.clip(1.78 + 1.55 * x if x <= 1.57 else -1.60 + 3.70 * x, 1, 10))


def fetch_sites():
    """{device id: (site name, lat, lon)}. Devices at one address make one site."""
    for url in STATIONS:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT),
                                        timeout=10) as r:
                return parse_sites(r.read().decode("utf-8"))
        except (OSError, ValueError, KeyError) as e:
            error = e
    raise OSError(f"Taiwan station list: {error}")


def parse_sites(text):
    sites, first = {}, {}
    for row in csv.DictReader(io.StringIO(text)):
        lat, lon = float(row["lat"]), float(row["lon"])
        name = first.setdefault((round(lat, 2), round(lon, 2)), (row["id"], lat, lon))
        sites[row["id"]] = name
    if not sites:
        raise ValueError("no stations listed")
    return sites


class Shake(StationPick):
    """A pick that remembers the strongest shaking since."""

    def __init__(self, station, when, noise):
        super().__init__(station, when, [])
        self.noise, self.frames = noise, []

    def measurable(self):
        return len(self.frames) > 1 and max(g for _, g in self.frames) > 2 * self.noise

    def strong(self):
        return False

    def peak(self, start, end):
        """Strongest shaking between two times, or None."""
        return max((g for t, g in self.frames if start <= t <= end), default=None)


class ShakeEngine(Engine):
    depths = (8.0, 20.0, 35.0, 60.0, 90.0, 120.0)      # Taiwan has deep earthquakes too
    mohos = (32.0,)
    fresh_s = 10.0

    def __init__(self, sites, settings=None, on_alert=None):
        super().__init__([], settings, on_alert)
        self.sites = sites
        self.stations = {n: Station(n, lat, lon) for n, lat, lon in set(sites.values())}
        self._all = list(self.stations.values())
        self._lat = np.array([s.lat for s in self._all])
        self._lon = np.array([s.lon for s in self._all])
        self._recent = {n: deque(maxlen=NOISE_FRAMES) for n in self.stations}
        self._picks = {}              # site -> Shake still going on
        self._calm = {}               # site -> when it was last above normal
        self._last = 0.0
        self._held = []               # picks that look like later waves of a known event
        self._moved = set()           # events with new picks to locate from

    def frame(self, ts, readings, now):
        """One snapshot of the network. readings: {device: {"pga": gal, ...}}"""
        with self.lock:
            if ts <= self._last:
                return
            step, self._last = min(ts - self._last, 1.0), ts
            found = {}
            for device, r in readings.items():
                site = self.sites.get(device)
                if site and r.get("pga") is not None and r.get("i", 0) > -3:
                    # Two sensors at one address must agree.
                    found[site[0]] = min(r["pga"], found.get(site[0], math.inf))
            new = []
            for name, gal in found.items():
                st = self.stations[name]
                st.data_time, st.arrival = ts, now
                recent, pick = self._recent[name], self._picks.get(name)
                normal = (float(np.median(list(recent)[:-SKIP_FRAMES]))
                          if len(recent) >= MIN_NOISE_FRAMES else None)
                above = normal is not None and gal > max(RISE * normal, normal + RISE_GAL)
                if above:
                    self._calm[name] = ts
                if pick:
                    before = pick.peak(ts - SURGE_OVER_S - 1.5, ts - 1.5)
                    pick.frames.append((ts, gal))
                    if (before and gal > max(SURGE * before, 3 * pick.noise)
                            and ts - pick.time > SURGE_OVER_S + 1.5):
                        pick = None
                        above = True
                if pick:
                    if ts - self._calm[name] > QUIET_S:
                        del self._picks[name]
                elif above:
                    # The peak was somewhere in the time this reading covers.
                    sp = self._picks[name] = Shake(st, ts - step / 2, normal or gal)
                    sp.frames.append((ts, gal))
                    st.last_pick = ts
                    new.append(sp)
                if not pick and not above:
                    recent.append(gal)
            # Strongest first: the clearest onset is timed best.
            for sp in sorted(new, key=lambda sp: -sp.frames[-1][1]):
                if self._explained(sp):
                    self._held.append(sp)
                else:
                    self._place(sp, now)
            # An earthquake starts faintly: these may have outgrown the explanation.
            held, self._held = self._held, []
            for sp in held:
                if ts - sp.time < HOLD_S:
                    if self._explained(sp):
                        self._held.append(sp)
                    else:
                        self._place(sp, now)
            for e in self.events:
                if e.id in self._moved and e.status == "active":
                    self._settle(e)
            self._moved.clear()
            self._refresh(now)

    def _explained(self, sp):
        """Is this only a later wave of an earthquake already being followed?

        Many sensors miss the faint first wave and pick a later one instead. Only
        shaking well beyond what that earthquake can cause may start a new event.
        """
        for e in self.events:
            if e.status != "active" or len(e.picks) < 6 or not e.magnitude:
                continue
            dist = float(ph.distance_km(e.lat, e.lon, sp.station.lat, sp.station.lon))
            first = e.origin + float(ph.p_travel_time(dist, e.depth, e.moho))
            last = e.origin + float(ph.s_travel_time(dist, e.depth, e.moho)) + 25
            likely = float(pga(e.magnitude, math.hypot(dist, e.depth)))
            if (first + 3 < sp.time < last
                    and max(g for _, g in sp.frames) < max(BEYOND * likely, 3 * sp.noise)):
                return True
        return False

    def _relocate(self, e, now):
        self._moved.add(e.id)         # once per frame is enough, and keeps up

    def _settle(self, e):
        first = sorted(e.picks.values(), key=lambda p: p.time)[:LOCATE_WITH]
        e.lat, e.lon, e.origin, res, (e.depth, e.moho) = self._locate(first)
        e.residual = float(np.mean(np.abs(res)))

    def _size(self, e):
        mags = []
        for sp in e.picks.values():
            dist = float(ph.distance_km(e.lat, e.lon, sp.station.lat, sp.station.lon))
            r = math.hypot(dist, e.depth)
            if r > 250:
                continue
            p = e.origin + float(ph.p_travel_time(dist, e.depth, e.moho))
            s = e.origin + float(ph.s_travel_time(dist, e.depth, e.moho))
            early = sp.peak(p - 2, s - 1)
            late = sp.peak(s - 1, s + 20) if self._last > s + 2 else None
            found = [magnitude(g, r) for g in (early and early / p_share(e.depth), late) if g]
            if found:
                mags.append(max(found) if late is None else magnitude(late, r))
        if len(mags) < 3:
            return
        mags = np.array(mags)
        keep = np.abs(mags - np.median(mags)) <= 1.0
        e.n_mag = int(keep.sum())
        if e.n_mag:
            e.magnitude = round(float(mags[keep].mean()), 2)
            e.magnitude_std = round(float(mags[keep].std()), 2)

    def feed(self):
        return {"kind": "sensors", "credit": CREDIT}

    def home_view(self, e):
        view = super().home_view(e)
        if e.magnitude is not None:
            s = self.settings
            gal = (float(pga(e.magnitude, math.hypot(view["distance_km"], e.depth)))
                   * basin(e.magnitude, s.home_lat, s.home_lon))
            view["intensity"] = round(intensity(gal), 1)
        return view


def decode(data):
    return json.loads(gzip.decompress(base64.b64decode(data)))


def open_feed(config, settings, on_alert):
    """on_alert is not used: these alarms must not leave this computer (see above)."""
    if on_alert:
        log.warning("webhooks stay silent in Taiwan, where only the weather agency may send "
                    "out earthquake warnings")
    h, radius = config["home"], config["network"]["radius_km"]
    sites = {device: site for device, site in fetch_sites().items()
             if ph.distance_km(h["lat"], h["lon"], site[1], site[2]) <= radius}
    engine = ShakeEngine(sites, settings)

    def run(stop):
        ahead = None
        for ts, readings in stream(stop):
            now = time.time()
            if ahead is None:         # is this computer's clock wrong?
                ahead = now - ts if abs(now - ts) > 2 else 0.0
            try:
                engine.frame(ts + ahead, readings, now)
            except Exception:
                log.exception("could not process a reading")

    return engine, run


def stream(stop, url=STREAM):
    """Yield (time, readings) for ever, reconnecting when the line drops."""
    wait = 3
    while not stop.is_set():
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT),
                                        timeout=SILENT_S) as r:
                for line in r:
                    if stop.is_set():
                        return
                    if line.startswith(b"data:") and b"{" not in line:
                        frame = decode(line[5:])
                        wait = 3
                        yield frame["ts"] / 1000, frame["stations"]
            log.warning("the Taiwan feed ended; connecting again")
        except (OSError, ValueError, KeyError, EOFError) as e:
            log.warning("Taiwan feed: %s; connecting again in %d s", e, wait)
        stop.wait(wait)
        wait = min(wait * 2, 60)
