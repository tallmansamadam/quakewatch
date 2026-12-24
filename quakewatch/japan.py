"""Japan: the Japan Meteorological Agency's own earthquake early warnings.

Nothing is predicted here. The shaking and the arrival time shown are the ones the
agency gives for the area the place lies in, relayed by the Wolfx Project, a free
and unofficial service that lets programs connect directly.
https://wolfx.jp/legal/terms
"""
import gzip
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import physics as ph
from .engine import EVENT_LIFE_S, Engine, Event

log = logging.getLogger("quakewatch")

STREAM = "wss://ws-api.wolfx.jp/jma_eew"
CREDIT = {"text": "Warnings: Japan Meteorological Agency, relayed by Wolfx Project",
          "title": "Wolfx Project is an independent service, not part of the agency",
          "url": "https://wolfx.jp/"}
JST = timezone(timedelta(hours=9))
AREA_KM = 100             # a fault out at sea belongs to the nearest coast up to here
STALE_S = 180             # older reports are history, not warnings
ASK_S, DEAD_S = 20, 50    # ask a silent server for a sign of life, then give up on it

# The agency's scale, how it is written in English, and roughly the same on the
# Modified Mercalli scale, which the alarm limit uses.
SHINDO = {"0": ("0", 1), "1": ("1", 2), "2": ("2", 3), "3": ("3", 4), "4": ("4", 5),
          "5弱": ("5 lower", 6), "5強": ("5 upper", 7), "6弱": ("6 lower", 8),
          "6強": ("6 upper", 9), "7": ("7", 10)}


@lru_cache(maxsize=1)
def _areas():
    raw = json.loads(gzip.decompress(Path(__file__).with_name("japan.json.gz").read_bytes()))
    return {name: [np.array(r) for r in rings] for name, rings in raw.items()}


def _inside(ring, lat, lon):
    x, y = ring.T
    x2, y2 = np.roll(x, 1), np.roll(y, 1)
    cross = (y > lat) != (y2 > lat)
    at = x[cross] + (lat - y[cross]) * (x2[cross] - x[cross]) / (y2[cross] - y[cross])
    return np.count_nonzero(at > lon) % 2 == 1


@lru_cache(maxsize=64)
def area_of(lat, lon):
    """The agency's name for the area a place lies in, or None outside Japan."""
    if not (20 < lat < 47 and 122 < lon < 155):
        return None
    best, nearest = AREA_KM, None
    for name, rings in _areas().items():
        for ring in rings:
            if _inside(ring, lat, lon):
                return name
            d = float(ph.distance_km(lat, lon, ring[:, 1], ring[:, 0]).min())
            if d < best:
                best, nearest = d, name
    return nearest


def covers(lat, lon):
    """Korea and Russia are near Japan's coast, so being close is not enough there."""
    if lon < 130.0 and lat > 33.4 or lat > 45.6:
        return any(_inside(r, lat, lon) for rings in _areas().values() for r in rings)
    return area_of(lat, lon) is not None


def when(text):
    return datetime.strptime(text, "%Y/%m/%d %H:%M:%S").replace(tzinfo=JST).timestamp()


def clock(text, near):
    """The moment closest to `near` at which clocks in Japan show HHMMSS."""
    day = datetime.fromtimestamp(near, JST)
    t = day.replace(hour=int(text[:2]), minute=int(text[2:4]), second=int(text[4:6]),
                    microsecond=0).timestamp()
    return min((t - 86400, t, t + 86400), key=lambda x: abs(x - near))


class OfficialEngine(Engine):
    """Keeps the agency's reports in the form the dashboard and the alarm know."""

    def __init__(self, area, settings=None, on_alert=None):
        super().__init__([], settings, on_alert)
        self.area = area
        self.connected = False
        self._by_id = {}              # the agency's id -> (Event, number of its last report)

    def report(self, d, now, clock_ahead=0.0):
        """One report. clock_ahead: seconds this computer's clock is ahead of the server's."""
        if d.get("isTraining"):
            return
        announced = when(d["AnnouncedTime"]) + clock_ahead
        if now - announced > STALE_S:
            return
        with self.lock:
            e, last = self._by_id.get(d["EventID"], (None, 0))
            if int(d["Serial"]) <= last:
                return
            if d.get("isCancel"):
                if e:
                    self._by_id[d["EventID"]] = (e, int(d["Serial"]))
                    e.status = "cancelled"
                    log.warning("the agency withdrew its warning")
                return
            if e is None:
                e = Event(next(self._ids), {}, detected=now)
                self.events.append(e)
            self._by_id[d["EventID"]] = (e, int(d["Serial"]))
            e.status, e.updated = "active", now
            e.lat, e.lon = float(d["Latitude"]), float(d["Longitude"])
            e.origin = when(d["OriginTime"]) + clock_ahead
            e.depth = float(d["Depth"] or 10)
            # Until several stations agree, place and size are only stand-ins.
            level_only = not d["Magnitude"]
            e.rough = bool(d.get("isAssumption") or level_only)
            e.magnitude = None if e.rough else float(d["Magnitude"])
            self._here(e, d, now, announced, clock_ahead)
            self._warn(e, now)

    def _here(self, e, d, now, announced, clock_ahead):
        """What the report says about this area."""
        areas = d.get("WarnArea") or []
        mine = next((a for a in areas if a["Chiiki"] == self.area), None)
        old = e.here
        if mine:
            shindo = mine["Shindo1"] if mine["Shindo1"] in SHINDO else mine["Shindo2"]
            arrival = old["arrival"] if old else now
            if mine["Arrive"] == "未到達" and mine["Time"].isdigit():
                arrival = clock(mine["Time"], announced - clock_ahead) + clock_ahead
            official = mine["Type"] == "警報"
        elif not areas and SHINDO.get(d["MaxIntensity"], ("", 0))[1] >= 6 and self._km(e) < AREA_KM:
            # The very first report can say how strong before it says where.
            shindo, official = d["MaxIntensity"], bool(d.get("isWarn"))
            arrival = max(e.origin + float(ph.s_travel_time(self._km(e), e.depth)), now)
        else:
            e.here = None
            return
        if shindo in SHINDO:
            e.here = {"shindo": shindo, "arrival": arrival, "official": official}

    def _km(self, e):
        s = self.settings
        return float(ph.distance_km(e.lat, e.lon, s.home_lat, s.home_lon))

    def _warn(self, e, now):
        s = self.settings
        if e.alerted is not None or not e.here:
            return
        view = self.home_view(e)
        big_enough = e.magnitude is None or e.magnitude >= s.alert_magnitude
        if view["intensity"] < s.alert_intensity or not (big_enough or e.here["official"]):
            return
        e.alerted = now
        e.alert_info = {"event": e.id, "time": now, "magnitude": e.magnitude, "lat": e.lat,
                        "lon": e.lon, "origin": e.origin, "stations": 0, "place": s.home_name,
                        "warning_seconds": round(view["s_arrival"] - now, 1), **view}
        log.warning("ALERT from the Japan Meteorological Agency: intensity %s in %s",
                    view["shindo"], self.area)
        if self.on_alert:
            self.on_alert(e.alert_info)

    def home_view(self, e):
        km = self._km(e)
        view = {"distance_km": round(km, 1), "depth_km": e.depth, "rough": e.rough,
                "s_arrival": e.origin + float(ph.s_travel_time(km, e.depth)),
                "intensity": None, "shindo": None}
        if e.here:
            english, mmi = SHINDO[e.here["shindo"]]
            view |= {"s_arrival": e.here["arrival"], "intensity": mmi, "shindo": english}
        return view

    def _refresh(self, now):
        for e in self.events:
            if e.status == "active" and now - e.updated > EVENT_LIFE_S:
                e.status = "final"

    def feed(self):
        return {"kind": "official", "connected": self.connected, "area": self.area,
                "credit": CREDIT}


def listen(engine, stop, url=STREAM):
    """Pass on every report, reconnecting when the line drops."""
    import websocket
    wait = 3
    while not stop.is_set():
        ws = None
        try:
            ws = websocket.create_connection(url, timeout=10, header=["User-Agent: QuakeWatch"])
            ws.settimeout(ASK_S)
            heard, ahead = time.monotonic(), 0.0
            while not stop.is_set():
                try:
                    text = ws.recv()
                except websocket.WebSocketTimeoutException:
                    if time.monotonic() - heard > DEAD_S:
                        raise OSError("no sign of life") from None
                    ws.send("ping")
                    continue
                if not text:
                    raise OSError("the line was closed")
                heard, wait = time.monotonic(), 3
                engine.connected = True
                message = json.loads(text)
                kind = message.get("type")
                if kind in ("heartbeat", "pong") and message.get("timestamp"):
                    # Small differences are only the time the message took.
                    off = time.time() - float(message["timestamp"]) / 1000
                    ahead = off if abs(off) > 2 else 0.0
                elif kind == "jma_eew":
                    try:
                        engine.report(message, time.time(), ahead)
                    except (KeyError, ValueError, TypeError):
                        log.exception("could not read a report")
        except (OSError, ValueError, websocket.WebSocketException) as e:
            log.warning("Japan's warning feed: %s; connecting again in %d s", e, wait)
        finally:
            engine.connected = False
            if ws:
                ws.close()
        stop.wait(wait)
        wait = min(wait * 2, 60)


def open_feed(config, settings, on_alert):
    h = config["home"]
    engine = OfficialEngine(area_of(h["lat"], h["lon"]), settings, on_alert)
    return engine, lambda stop: listen(engine, stop)
