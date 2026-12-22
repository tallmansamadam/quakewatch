"""Seismometers on your own network, and the on-site alarm they drive.

The network alarm must first locate an earthquake. This one only asks whether a
strong P wave is under your own sensors now, which is faster close to the
epicentre and works without the internet.

Sensors send UDP packets in the Raspberry Shake "datacast" format, one channel
per packet: {'ENZ', 1507760140.530, 614, 916, ...}
"""
import logging
import math
import socket
import threading
import time
from dataclasses import dataclass

import numpy as np

from .picker import ChannelPicker

log = logging.getLogger("quakewatch")

MAX_BRIDGE_S = 1.0        # longer silences are real gaps
MAX_SAMPLES = 2000
STALE_PACKETS = 5         # this many late packets in a row mean the clock was reset
ALARM_PV = 1e-3           # P-wave ground velocity that forecasts strong shaking, m/s
MIN_WINDOW_S = 0.5
AGREE_S = 5.0             # sensors must alarm within this time of each other
OFFLINE_S = 10.0
HOLD_S = 60.0             # an alarm is shown this long, and not repeated meanwhile


def parse(packet):
    """(channel, start time, counts) from one packet, or None if it is not one."""
    try:
        text = packet.decode("ascii").strip()
        if text[0] != "{" or text[-1] != "}":
            return None
        name, start, *values = text[1:-1].split(",")
        name = name.strip().strip("'")
        start = float(start)
        counts = np.array([int(v) for v in values], dtype=float)
    except (ValueError, IndexError, OverflowError):
        return None
    if (not 1 <= len(name) <= 5 or not name.isalnum() or not math.isfinite(start)
            or not 1 <= len(counts) <= MAX_SAMPLES or np.abs(counts).max() > 2**31):
        return None
    return name, start, counts


class Timeline:
    """Turns a cheap sensor's packets into an unbroken stream.

    Its sample rate is a few percent off and Wi-Fi loses packets. The picker
    restarts after a gap and is then deaf for 20 seconds, so drift is absorbed
    a sample at a time and short losses are bridged with a straight line.
    """

    def __init__(self, fs):
        self.fs = float(fs)
        self.next = None
        self.last = 0.0
        self.stale = 0

    def add(self, t0, x):
        """Start time and samples to process for a packet, possibly empty."""
        x = np.asarray(x, dtype=float)
        off = 0.0 if self.next is None else (t0 - self.next) * self.fs
        if off < -max(0.5 * len(x), 2) and self.stale < STALE_PACKETS:
            self.stale += 1
            return self.next, x[:0]                     # late or repeated packet
        if self.next is None or self.stale >= STALE_PACKETS or off > MAX_BRIDGE_S * self.fs:
            self.next = t0
        else:
            lost = round(off)
            if lost > max(0.5 * len(x), 2):
                x = np.concatenate([np.linspace(self.last, x[0], lost + 2)[1:-1], x])
            elif off >= 1:
                x = np.concatenate([[(self.last + x[0]) / 2], x])
            elif off <= -1 and len(x) > 1:
                x = x[1:]
        self.stale = 0
        start = self.next
        self.next = start + len(x) / self.fs
        self.last = x[-1]
        return start, x


@dataclass(frozen=True)
class SensorConfig:
    name: str
    address: str              # the only IP address its packets are accepted from
    scale: float              # counts per m/s^2, or per m/s for "vel"
    rate: float               # samples per second, as the maker states it
    channel: str = "ENZ"      # the vertical one
    kind: str = "acc"         # "acc" accelerometer, "vel" geophone


class Sensor:
    def __init__(self, config):
        self.config = config
        self.picker = ChannelPicker(config.rate, config.kind)
        self.timeline = Timeline(config.rate)
        self.pick = None
        self.arrival = None       # when data last reached us
        self.alarmed = -math.inf
        self.online = False

    def add(self, t0, counts, now):
        self.arrival = now
        start, x = self.timeline.add(t0, counts)
        if self.picker.next_time is not None and start < self.picker.next_time - 1:
            # The sensor's clock was set back; the old filter state is useless.
            self.picker, self.pick = ChannelPicker(self.config.rate, self.config.kind), None
        if len(x):
            for pick in self.picker.process(start, x / self.config.scale):
                self.pick = pick
        p = self.pick
        if p is not None:
            if p.window >= MIN_WINDOW_S and p.pv() >= ALARM_PV:
                self.alarmed, self.pick = now, None
            elif self.picker.pick is not p:             # measured to the end: too weak
                self.pick = None


class LocalSite:
    """Raises one alarm when enough of your own sensors feel a strong P wave.

    Timing uses packet arrival, so a sensor with a wrong clock still counts.
    """

    def __init__(self, sensors, place, agree=2, on_alert=None):
        self.sensors = [Sensor(c) for c in sensors]
        self._by_source = {(s.config.address, s.config.channel): s for s in self.sensors}
        if len(self._by_source) != len(self.sensors):
            raise ValueError("two sensors share the same address and channel")
        self.place, self.agree, self.on_alert = place, agree, on_alert
        self.alert = None
        self.lock = threading.Lock()

    def ingest(self, packet, address, now):
        parsed = parse(packet)
        sensor = parsed and self._by_source.get((address, parsed[0]))
        if not sensor:
            return
        with self.lock:
            sensor.add(parsed[1], parsed[2], now)
            info = self._check(now)
        if info and self.on_alert:
            self.on_alert(info)

    def _check(self, now):
        self._watch(now)
        if self.alert and now - self.alert["time"] < HOLD_S:
            return None
        felt = [s for s in self.sensors if now - s.alarmed <= AGREE_S]
        online = sum(s.online for s in self.sensors)
        if not felt or len(felt) < min(self.agree, online):
            return None
        self.alert = {"type": "onsite", "time": now, "place": self.place,
                      "sensors": [s.config.name for s in felt]}
        log.warning("ON-SITE ALERT at %s from %s: strong shaking may arrive within seconds",
                    self.place, ", ".join(self.alert["sensors"]))
        return self.alert

    def _watch(self, now):
        for s in self.sensors:
            online = s.arrival is not None and now - s.arrival < OFFLINE_S
            if online and not s.online:
                log.info("sensor %s is online", s.config.name)
            elif s.online and not online:
                log.error("sensor %s went OFFLINE", s.config.name)
            s.online = online

    def tick(self, now):
        with self.lock:
            self._watch(now)

    def snapshot(self, now):
        with self.lock:
            self._watch(now)
            recent = self.alert and now - self.alert["time"] < HOLD_S
            return {"sensors": [{"name": s.config.name, "online": s.online}
                                for s in self.sensors],
                    "alert": self.alert if recent else None}


def listen(site, host, port, stop):
    """Receive packets in the background until stop is set. Returns the port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, port))
    sock.settimeout(0.5)

    def loop():
        with sock:
            while not stop.is_set():
                try:
                    packet, (address, _) = sock.recvfrom(65535)
                    site.ingest(packet, address, time.time())
                except TimeoutError:
                    site.tick(time.time())
                except OSError as e:            # Windows reports closed peers here
                    log.debug("sensor socket: %s", e)
                except Exception:
                    log.exception("could not process a sensor packet")

    threading.Thread(target=loop, daemon=True).start()
    return sock.getsockname()[1]
