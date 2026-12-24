"""Turns picks from many stations into located, sized, alertable events."""
import itertools
import logging
import math
import threading
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from . import physics as ph
from .picker import CLIP_FRACTION, PD_WINDOW_S, ChannelPicker

log = logging.getLogger("quakewatch")

ASSOC_WINDOW_S = 40.0     # how long an unexplained pick is remembered
MAX_RESIDUAL_S = 1.2      # for picks that found a new event
JOIN_RESIDUAL_S = 2.0     # for picks joining an existing one
MAX_MEAN_RESIDUAL_S = 0.6
MIN_COVERAGE = 0.5        # share of nearby live stations that must have picked
DUPLICATE_S = 4.0         # two origins closer than this are one event
BUSY_COVERAGE = 0.75      # stricter while another event is still ringing
# Two stations are enough when both shake this hard, this quickly. Noise is
# weaker and waves from distant great earthquakes are slower.
STRONG_PV = 3e-4          # peak P-wave ground velocity, m/s
STRONG_MAX_PERIOD_S = 2.2
STRONG_MIN_WINDOW_S = 0.5
STRONG_MAX_APART_KM = 100.0
STRONG_FRESH_S = 15.0
ROUGH_PICKS = 8           # a fast event with fewer picks may still be replaced
EVENT_LIFE_S = 180.0


@dataclass(frozen=True)
class Channel:
    net: str
    sta: str
    loc: str
    cha: str
    lat: float
    lon: float
    scale: float              # counts per m/s or m/s^2
    kind: str                 # "acc" or "vel"
    fs: float

    @property
    def station(self):
        return f"{self.net}.{self.sta}"

    @property
    def key(self):
        return (self.net, self.sta, self.loc, self.cha)


@dataclass
class Station:
    name: str
    lat: float
    lon: float
    data_time: float = 0.0    # end of the newest data received
    arrival: float = 0.0      # when that data reached us
    last_pick: float = 0.0


@dataclass
class StationPick:
    station: Station
    time: float
    channels: list

    def measurable(self):
        """Did this pick show ground motion clearly above the noise?"""
        return any((c.pd(PD_WINDOW_S) or 0) > 3 * c.noise_pd for c in self.channels)

    def strong(self):
        """Is this unmistakably a strong local P wave?"""
        return any(c.window >= STRONG_MIN_WINDOW_S and c.pv() >= STRONG_PV
                   and (c.period(PD_WINDOW_S) or 99) <= STRONG_MAX_PERIOD_S
                   for c in self.channels)

    def displacement(self, max_window):
        """(Pd, seconds used) from the best usable channel, or None."""
        best = None
        for c in sorted(self.channels, key=lambda c: c.kind):   # "acc" first
            pd = c.pd(max_window)
            if pd is None or c.clipped or pd < 3 * c.noise_pd:
                continue
            w = min(max_window, c.window)
            if best is None or w > best[1] + 0.5:
                best = (pd, w)
        return best


@dataclass
class Event:
    id: int
    picks: dict                       # station name -> StationPick
    lat: float = 0.0
    lon: float = 0.0
    origin: float = 0.0
    depth: float = ph.DEPTH_KM
    moho: float = ph.MOHO_KM
    residual: float = 0.0
    magnitude: float | None = None
    magnitude_std: float | None = None
    n_mag: int = 0
    period: float | None = None       # dominant P-wave period, s
    detected: float = 0.0             # when we first declared it
    updated: float = 0.0
    strong_start: bool = False        # declared by the two-station fast path
    alerted: float | None = None
    alert_info: dict | None = None
    here: dict | None = None          # an agency's own forecast for this place
    rough: bool = False               # place and size are only stand-ins
    status: str = "active"            # active, cancelled, distant, final
    history: list = field(default_factory=list)


@dataclass
class Settings:
    home_name: str = "Los Angeles"
    home_lat: float = 34.05
    home_lon: float = -118.25
    min_stations: int = 4
    alert_magnitude: float = 4.5
    alert_intensity: float = 3.0


class Engine:
    """Feed it packets with ingest(); read state with snapshot().

    `now` is always passed in, so a replay runs on the earthquake's own clock
    and measures the warning time that would really have been achieved.
    """

    depths, mohos = ph.DEPTHS_KM, ph.MOHOS_KM      # what the locator tries
    fresh_s = 60.0                                 # older data counts as no data

    def __init__(self, channels, settings=None, on_alert=None):
        self.settings = settings or Settings()
        self.on_alert = on_alert
        self.channels = {c.key: c for c in channels}
        self.stations = {}
        for c in channels:
            self.stations.setdefault(c.station, Station(c.station, c.lat, c.lon))
        self._all = list(self.stations.values())
        self._lat = np.array([s.lat for s in self._all])
        self._lon = np.array([s.lon for s in self._all])
        self._pickers = {}
        self._loose = deque()
        self.events = []
        self._ids = itertools.count(1)
        self.lock = threading.RLock()

    # ---- input -----------------------------------------------------------

    def ingest(self, key, t0, fs, counts, now):
        channel = self.channels.get(key)
        if channel is None or not len(counts):
            return
        counts = np.asarray(counts, dtype=float)
        with self.lock:
            st = self.stations[channel.station]
            st.data_time = max(st.data_time, t0 + len(counts) / fs)
            st.arrival = now
            picker = self._pickers.get(key)
            if picker is None or picker.fs != fs:
                clip = CLIP_FRACTION * 2**23 if channel.kind == "vel" else None
                picker = self._pickers[key] = ChannelPicker(fs, channel.kind, clip)
            for p in picker.process(t0, counts / channel.scale, np.abs(counts).max()):
                self._new_pick(st, p, now)
            self._fast_start(now)
            self._refresh(now)

    def tick(self, now):
        with self.lock:
            self._refresh(now)

    # ---- association -----------------------------------------------------

    def _new_pick(self, st, channel_pick, now):
        # The second channel at a site normally sees the same onset.
        known = [sp for sp in self._loose if sp.station is st]
        known += [e.picks[st.name] for e in self.events if st.name in e.picks]
        for sp in known:
            if abs(sp.time - channel_pick.time) < 2.0:
                sp.channels.append(channel_pick)
                return
        st.last_pick = channel_pick.time
        self._place(StationPick(st, channel_pick.time, [channel_pick]), now)

    def _place(self, sp, now):
        """Give a new pick to an event it fits, or see whether it starts one."""
        for e in reversed(self.events):
            if e.status == "active" and self._absorb(e, sp, now):
                if e.strong_start and len(e.picks) < ROUGH_PICKS:
                    self._collect(e, now)
                return
        self._loose.append(sp)
        self._nucleate(sp, now)

    def _collect(self, e, now):
        """Give waiting picks another chance to join e, as its location improves."""
        joined = True
        while joined:
            joined = False
            for sp in list(self._loose):
                if self._absorb(e, sp, now):
                    self._loose.remove(sp)
                    joined = True

    def _absorb(self, e, sp, now):
        """Join the pick to e, or discard it if it is e's S wave.

        Anything else stays available to start a new event. A large earthquake
        can begin seconds after a small one, so late picks are never assumed
        to be leftover shaking.
        """
        dist = float(ph.distance_km(e.lat, e.lon, sp.station.lat, sp.station.lon))
        late = sp.time - e.origin - float(ph.p_travel_time(dist, e.depth, e.moho))
        if abs(late) <= JOIN_RESIDUAL_S + 0.01 * dist and sp.station.name not in e.picks:
            e.picks[sp.station.name] = sp
            self._relocate(e, now)
            return True
        # A location from very few stations is rough. If this pick and the
        # ones already there agree on a better one, it belongs.
        # Earlier picks and big jumps are left out: that is what noise looks like.
        if (e.strong_start and len(e.picks) < 6 and abs(late) < 10
                and sp.station.name not in e.picks
                and sp.time > min(q.time for q in e.picks.values())):
            trial = self._locate([*e.picks.values(), sp])
            if (np.abs(trial[3]).max() <= MAX_RESIDUAL_S
                    and abs(trial[2] - e.origin) < 4.0):
                e.picks[sp.station.name] = sp
                self._relocate(e, now)
                return True
        s_minus_p = float(ph.p_travel_time(dist, e.depth, e.moho) * (ph.VP_VS - 1))
        if abs(late - s_minus_p) > JOIN_RESIDUAL_S + 0.03 * dist:
            return False
        # Only a real event has S waves. A cluster of noise picks must not
        # swallow the first waves of a real earthquake that follows it.
        own = e.picks.get(sp.station.name)
        if own is not None:
            return own.measurable()
        return e.n_mag >= 3

    def _fast_start(self, now):
        """Declare an event from two neighbouring stations that shake hard."""
        # Only fresh picks: old leftovers can pair up by chance much later.
        strong = [sp for sp in self._loose
                  if sp.station.data_time - sp.time <= STRONG_FRESH_S and sp.strong()]
        if len(strong) < 2:
            return
        # S waves of an event in progress are strong too, so wait for the
        # usual number of stations while one is running.
        if any(e.status != "cancelled" and e.n_mag >= 2 and now - e.origin < 90
               for e in self.events):
            return
        strong.sort(key=lambda sp: sp.time)
        for a, b in itertools.combinations(strong, 2):
            d = float(ph.distance_km(a.station.lat, a.station.lon,
                                     b.station.lat, b.station.lon))
            if a.station is b.station or d > STRONG_MAX_APART_KM:
                continue
            if abs(a.time - b.time) <= d / 5.5 + 0.5:
                if self._nucleate(b, now, need=2, only=[a, b]):
                    return

    def _nucleate(self, newest, now, need=None, only=None):
        while self._loose and self._loose[0].time < newest.time - ASSOC_WINDOW_S:
            self._loose.popleft()
        # A two-station location is rough, so later stations may not match it.
        # The usual solution, which may reuse its picks, then takes over.
        rough = [e for e in self.events if e.strong_start and e.status == "active"
                 and len(e.picks) < ROUGH_PICKS] if only is None else []
        pool = [*(only or self._loose), *(sp for e in rough for sp in e.picks.values())]
        group = {}
        for sp in pool:
            d = float(ph.distance_km(newest.station.lat, newest.station.lon,
                                     sp.station.lat, sp.station.lon))
            # Two stations cannot see one P wave further apart than it can travel.
            if d < 250 and abs(sp.time - newest.time) <= d / 5.5 + 1.0:
                group[sp.station.name] = sp
        need = need or self.settings.min_stations
        while len(group) >= need:
            lat, lon, origin, res, crust = self._locate(list(group.values()))
            mean = float(np.mean(np.abs(res)))
            worst = int(np.argmax(np.abs(res)))
            if abs(res[worst]) <= MAX_RESIDUAL_S and mean <= MAX_MEAN_RESIDUAL_S:
                break
            del group[list(group)[worst]]
        else:
            return False
        if newest.station.name not in group:
            return False
        shared = [e for e in rough if any(sp in group.values() for sp in e.picks.values())]
        if any(len(group) <= len(e.picks) for e in shared):
            return False
        # Stray S waves and echoes of a running event can line up by chance.
        busy = any(e.status == "active" and e not in shared and abs(e.origin - origin) < 60
                   for e in self.events)
        if (self._coverage(lat, lon, origin, group, crust)
                < (BUSY_COVERAGE if busy else MIN_COVERAGE)):
            return False
        used = set(map(id, group.values()))
        self._loose = deque(sp for sp in self._loose if id(sp) not in used)
        if shared:
            e = shared[0]
            e.picks, e.lat, e.lon, e.origin = group, lat, lon, origin
            (e.depth, e.moho), e.residual = crust, mean
            for other in shared[1:]:
                other.status = "cancelled"
            self._collect(e, now)
            return True
        for e in self.events:
            if (e.status == "active" and abs(e.origin - origin) < DUPLICATE_S
                    and ph.distance_km(e.lat, e.lon, lat, lon) < 100):
                return False          # a second view of an event we already have
        e = Event(next(self._ids), group, lat, lon, origin, *crust, mean, detected=now,
                  strong_start=only is not None)
        self.events.append(e)
        self._collect(e, now)
        return True

    def _locate(self, picks):
        """Grid search for the hypocentre.

        Returns lat, lon, origin, residuals and (depth, crust thickness). Each
        depth and crust thickness on the list gets its own search, and the
        best fit wins.

        Stations that stayed quiet although they are closer than the ones that
        picked count against a location, which helps while picks are few.
        """
        lats = np.array([p.station.lat for p in picks])
        lons = np.array([p.station.lon for p in picks])
        times = np.array([p.time for p in picks])
        t_ref = times.min()
        first = int(times.argmin())
        names = {p.station.name for p in picks}
        quiet = np.array([s.name not in names and s.data_time > times.max()
                          for s in self._all])
        qlat, qlon = self._lat[quiet], self._lon[quiet]
        best = None
        # With under four picks depth cannot be told, so assume typical values.
        few = len(picks) < 4
        for depth in (ph.DEPTH_KM,) if few else self.depths:
            for moho in (ph.MOHO_KM,) if few else self.mohos:
                found = self._search(lats[first], lons[first], lats, lons, times, t_ref,
                                     qlat, qlon, depth, moho, len(picks))
                if best is None or found[0] < best[0]:
                    best = found
        _, lat, lon, origin, res, crust = best
        return lat, lon, origin, res, crust

    @staticmethod
    def _search(clat, clon, lats, lons, times, t_ref, qlat, qlon, depth, moho, count):
        for half_width, n in ((150.0, 41), (12.0, 25), (1.5, 13)):
            km = np.linspace(-half_width, half_width, n)
            glat = clat + np.repeat(km, n) / 111.2
            glon = clon + np.tile(km, n) / (111.2 * math.cos(math.radians(clat)))
            dist = ph.distance_km(glat[:, None], glon[:, None], lats, lons)
            t = times - t_ref - ph.p_travel_time(dist, depth, moho)
            t0 = np.median(t, axis=1, keepdims=True)
            cost = np.minimum(np.abs(t - t0), 3.0).mean(axis=1)
            if len(qlat):
                near = ph.distance_km(glat[:, None], glon[:, None], qlat, qlon)
                cost += 0.7 * (near < np.median(dist, axis=1, keepdims=True)).sum(
                    axis=1) / count
            if count < 4:
                # Many places fit so few picks: prefer those near the first one.
                cost += 0.003 * dist[:, times.argmin()]
            best = int(cost.argmin())
            clat, clon = glat[best], glon[best]
        return (float(cost[best]), float(clat), float(clon), float(t_ref + t0[best, 0]),
                (t - t0)[best], (depth, moho))

    def _coverage(self, lat, lon, origin, picks, crust=(ph.DEPTH_KM, ph.MOHO_KM)):
        """Share of the stations the P wave has clearly reached that picked it."""
        dist = ph.distance_km(lat, lon, self._lat, self._lon)
        reach = np.median([ph.distance_km(lat, lon, p.station.lat, p.station.lon)
                           for p in picks.values()])
        due = origin + ph.p_travel_time(dist, *crust) + 1.5
        hit = miss = 0
        for s, d, t in zip(self._all, dist, due):
            if s.name in picks:
                hit += d <= reach
            elif d <= reach and s.data_time > t:
                miss += 1
        return hit / max(hit + miss, 1)

    def _relocate(self, e, now):
        lat, lon, origin, res, (e.depth, e.moho) = self._locate(list(e.picks.values()))
        e.lat, e.lon, e.origin = lat, lon, origin
        e.residual = float(np.mean(np.abs(res)))

    # ---- magnitude and alerting -----------------------------------------

    def _refresh(self, now):
        for e in self.events:
            if e.status != "active":
                continue
            if now - e.origin > EVENT_LIFE_S:
                e.status = "final"
                continue
            if now - e.updated < 0.25:
                continue
            e.updated = now
            if (now - e.detected > 5 and len(e.picks) < 2 * self.settings.min_stations
                    and self._coverage(e.lat, e.lon, e.origin, e.picks, (e.depth, e.moho)) < 0.4):
                e.status = "cancelled"
                log.info("event %d cancelled: nearby stations did not see it", e.id)
                continue
            self._size(e)
            distant = self._looks_distant(e)
            if distant and e.alerted is None and now - e.detected > 5:
                e.status = "distant"
                log.info("event %d is a distant earthquake, not a local one", e.id)
                continue
            if not distant:
                self._maybe_alert(e, now)
            row = (round(now - e.origin, 1), e.magnitude, len(e.picks),
                   round(e.lat, 3), round(e.lon, 3))
            if not e.history or e.history[-1][1:] != row[1:]:
                e.history.append(row)

    def _size(self, e):
        mags, weights, periods = [], [], []
        for sp in e.picks.values():
            dist = float(ph.distance_km(e.lat, e.lon, sp.station.lat, sp.station.lon))
            if dist > 200:
                continue
            s_minus_p = float(ph.p_travel_time(dist, e.depth, e.moho) * (ph.VP_VS - 1))
            got = sp.displacement(max(min(s_minus_p, 4.0), 0.5))
            slow = [c.period(4.0) for c in sp.channels
                    if c.window >= 1 and (c.pd(4.0) or 0) > 3 * c.noise_pd]
            periods += [p for p in slow if p]
            if got:
                mags.append(ph.magnitude_from_pd(got[0], dist))
                weights.append(got[1])
        e.period = float(np.median(periods)) if len(periods) >= 3 else None
        if not mags:
            return
        mags, weights = np.array(mags), np.array(weights)
        keep = np.abs(mags - np.median(mags)) <= 1.0
        e.n_mag = int(keep.sum())
        if e.n_mag:
            e.magnitude = round(float(np.average(mags[keep], weights=weights[keep])), 2)
            e.magnitude_std = round(float(mags[keep].std()), 2)

    @staticmethod
    def _looks_distant(e):
        """Waves from a far-off great earthquake arrive slow and drawn out.

        A nearby event small enough to be confused with one is always quicker.
        The limit grows with magnitude so a truly large local event passes.
        """
        return (e.period is not None and e.magnitude is not None
                and e.period > 2.0 + 1.5 * max(e.magnitude - 5.0, 0.0))

    def home_view(self, e):
        """What the event means at the protected location."""
        s = self.settings
        dist = float(ph.distance_km(e.lat, e.lon, s.home_lat, s.home_lon))
        return {
            "distance_km": round(dist, 1),
            "depth_km": e.depth,
            "s_arrival": e.origin + float(ph.s_travel_time(dist, e.depth, e.moho)),
            "intensity": (None if e.magnitude is None
                          else round(ph.intensity(e.magnitude, dist, e.depth), 1)),
        }

    def _maybe_alert(self, e, now):
        s = self.settings
        need = 2 if e.strong_start else 3
        if e.alerted is not None or e.n_mag < need or e.magnitude < s.alert_magnitude:
            return
        home = self.home_view(e)
        if home["intensity"] < s.alert_intensity:
            return
        e.alerted = now
        e.alert_info = {
            "event": e.id, "time": now, "magnitude": e.magnitude,
            "lat": round(e.lat, 3), "lon": round(e.lon, 3), "origin": e.origin,
            "stations": len(e.picks), "place": s.home_name,
            "warning_seconds": round(home["s_arrival"] - now, 1), **home,
        }
        log.warning("ALERT M%.1f, %.0f km from %s, intensity %.1f, shaking in %.0f s",
                    e.magnitude, home["distance_km"], s.home_name,
                    home["intensity"], home["s_arrival"] - now)
        if self.on_alert:
            self.on_alert(e.alert_info)

    # ---- output ----------------------------------------------------------

    def feed(self):
        """Where the data comes from, if it is not the usual network."""
        return None

    def snapshot(self, now):
        with self.lock:
            s = self.settings
            return {
                "now": now, "fresh_s": self.fresh_s, "feed": self.feed(),
                "home": {"name": s.home_name, "lat": s.home_lat, "lon": s.home_lon},
                "stations": [
                    {"name": st.name, "lat": st.lat, "lon": st.lon,
                     "delay": round(now - st.data_time, 1) if st.data_time else None,
                     "picked": 0 <= now - st.last_pick < 30}
                    for st in self._all],
                "events": [
                    {"id": e.id, "lat": e.lat, "lon": e.lon, "origin": e.origin,
                     "magnitude": e.magnitude, "magnitude_std": e.magnitude_std,
                     "stations": len(e.picks), "status": e.status,
                     "detected": e.detected, "alerted": e.alerted,
                     "alert": e.alert_info, "home": self.home_view(e)}
                    for e in self.events[-50:]],
            }
