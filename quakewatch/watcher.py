"""The live detector: finds stations for a place, and can change place while running."""
import itertools
import json
import logging
import math
import threading
import time
from pathlib import Path

from . import fdsn, places, seedlink
from .timefmt import iso

log = logging.getLogger("quakewatch")

SETTINGS_FILE = Path.home() / ".quakewatch" / "settings.json"
TAIPEI = "city:1668341"
LAYERS = {"faults": True, "stations": True, "waves": True, "recent": False, "map": True}
LIMITS = {"min_magnitude": (0, 8), "min_intensity": (0, 9), "radius_km": (50, 500)}
RECENT_EVERY_S = 300
RECENT_KM = 500


def load_settings(path=None):
    """Choices saved by the dashboard. A missing or damaged file means the defaults."""
    chosen = {"place": TAIPEI, "layers": dict(LAYERS)}
    try:
        saved = json.loads(Path(path or SETTINGS_FILE).read_text("utf-8"))
        chosen = merge(chosen, saved)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError, TypeError) as e:
        log.warning("saved settings ignored: %s", e)
    return chosen


def merge(old, change):
    """old with the changes applied, or ValueError if any of them makes no sense."""
    new = {**old, "layers": dict(old["layers"])}
    for key, value in change.items():
        if key == "place":
            if not isinstance(value, str) or not places.get(value):
                raise ValueError("unknown place")
            new[key] = value
        elif key == "layers":
            if any(k not in LAYERS or not isinstance(v, bool) for k, v in value.items()):
                raise ValueError("unknown map layer")
            new[key].update(value)
        elif key in LIMITS:
            low, high = LIMITS[key]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not low <= value <= high):
                raise ValueError(f"{key} must be from {low} to {high}")
            new[key] = value
        else:
            raise ValueError(f"unknown setting {key}")
    return new


class Watcher:
    """Keeps the old place's detector running until the new one has its stations."""

    def __init__(self, config, find_channels, make_engine, stop, saved=None, path=None,
                 open_region=lambda config: None):
        """saved: choices from load_settings, or None when a config file decides.

        open_region returns (engine, run) where a country has a better source than
        the worldwide one, or None. run(stop) feeds the engine until told to stop.
        """
        self.config, self.find_channels, self.make_engine = config, find_channels, make_engine
        self.stop, self.path, self.open_region = stop, path, open_region
        self.chosen = saved or {"layers": dict(LAYERS)}
        self.place = None
        self.status = "loading"           # loading, ready or offline
        self._changed = threading.Event()
        self._lock = threading.Lock()
        self._feed_stop = threading.Event()
        self._recent = (None, 0, [])
        # Ids go on counting across places: the screen stays silent for ids it has seen.
        self._ids = itertools.count(1)
        if saved:
            self._configure()
        self.engine = self._engine([])

    def _engine(self, channels):
        engine = self.make_engine(channels, self.config)
        engine._ids = self._ids
        return engine

    def _configure(self):
        """Copy the choices into the settings the detector reads."""
        if "place" in self.chosen:
            self.place = places.get(self.chosen["place"])
            self.config["home"] = {k: self.place[k] for k in ("name", "lat", "lon")}
        for key, section in (("min_magnitude", "alert"), ("min_intensity", "alert"),
                             ("radius_km", "network")):
            if key in self.chosen:
                self.config[section][key] = self.chosen[key]

    def change(self, change):
        """Apply and save choices made on the dashboard."""
        with self._lock:
            before = (dict(self.config["home"]), self.config["network"]["radius_km"])
            self.chosen = merge(self.chosen, change)
            self._configure()
            s, a = self.engine.settings, self.config["alert"]
            s.alert_magnitude, s.alert_intensity = a["min_magnitude"], a["min_intensity"]
            if (self.config["home"], self.config["network"]["radius_km"]) != before:
                self.status = "loading"
                self._changed.set()
            if self.path:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    part = self.path.with_suffix(".part")
                    part.write_text(json.dumps(self.chosen, indent=1), "utf-8")
                    part.replace(self.path)
                except OSError as e:
                    log.error("could not save the settings: %s", e)

    def state(self):
        """What the dashboard needs besides the engine's own snapshot."""
        a, home = self.config["alert"], self.config["home"]
        return {"status": self.status, "place": self.place or {**home, "kind": "custom"},
                "layers": self.chosen["layers"], "min_magnitude": a["min_magnitude"],
                "min_intensity": a["min_intensity"], "radius_km": self.config["network"]["radius_km"],
                "saved": bool(self.path)}

    def recent(self):
        """Last week's catalogue earthquakes around the place, asked for at most every 5 min."""
        home, now = self.config["home"], time.time()
        where = (home["lat"], home["lon"])
        old_where, asked, found = self._recent
        if old_where != where or now - asked > RECENT_EVERY_S:
            try:
                found = [dict(zip(("time", "lat", "lon", "magnitude", "place", "depth"), q))
                         for q in fdsn.fetch_catalogue(*where, RECENT_KM, iso(now - 7 * 86400),
                                                       iso(now + 60), 2.5)]
            except OSError as e:
                log.warning("no recent earthquakes: %s", e)
                found, now = (found if old_where == where else []), now - RECENT_EVERY_S + 30
            self._recent = (where, now, found)
        return found

    def run(self, retry_s=30):
        """Find stations and stream them, again after every change of place."""
        while not self.stop.is_set():
            self._changed.clear()
            try:
                region = self.open_region(self.config)
                channels = [] if region else self.find_channels(self.config)
            except Exception as e:
                log.error("could not find stations (%s); trying again in %d s", e, retry_s)
                self.status = "offline"
                self._wait(retry_s)
                continue
            with self._lock:
                if self._changed.is_set():
                    continue                        # changed again while we were looking
                self._feed_stop.set()
                self._feed_stop = threading.Event()
                if region:
                    self.engine, run = region
                    self.engine._ids = self._ids
                else:
                    self.engine = self._engine(channels)
                    run = self._seedlink(self.engine, channels)
                self.status = "ready"
                log.info("watching %d stations around %s", len(self.engine.stations),
                         self.config["home"]["name"])
            if region or channels:
                threading.Thread(target=self._feed, args=(self.engine, run, self._feed_stop),
                                 daemon=True).start()
            self._wait(None if region or channels else 3600)
        self._feed_stop.set()

    def _wait(self, seconds):
        end = None if seconds is None else time.monotonic() + seconds
        while not self.stop.is_set() and (end is None or time.monotonic() < end):
            if self._changed.wait(.5):
                return

    def _feed(self, engine, run, stop):
        def ticker():
            while not (stop.wait(0.5) or self.stop.is_set()):
                engine.tick(time.time())

        threading.Thread(target=ticker, daemon=True).start()
        run(stop)

    def _seedlink(self, engine, channels):
        n = self.config["network"]

        def run(stop):
            for key, t0, fs, counts in seedlink.stream_packets(n["host"], n["port"], channels, stop):
                try:
                    engine.ingest(key, t0, fs, counts, time.time())
                except Exception:
                    log.exception("could not process a packet from %s", ".".join(key))
        return run
