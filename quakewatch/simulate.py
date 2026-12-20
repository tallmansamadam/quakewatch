"""Synthetic earthquakes for demos and tests. Needs no network.

P amplitudes follow the same displacement relation the detector inverts, so
this checks the machinery and NOT real-world magnitude accuracy.
"""
import numpy as np

from . import physics as ph
from .engine import Channel

FS = 100.0
SCALE = 2.0e5         # counts per m/s^2


def network(lat, lon, spacing_km=25, n=7):
    """An n by n grid of accelerometers centred on a point."""
    out = []
    for i in range(n):
        for j in range(n):
            dy, dx = (i - n // 2) * spacing_km, (j - n // 2) * spacing_km
            # A fixed offset, so the grid is not perfectly symmetric.
            dy += 6 * np.sin(3 * i + 5 * j)
            dx += 6 * np.cos(7 * i + 2 * j)
            out.append(Channel("XX", f"S{i}{j}", "", "HNZ", lat + dy / 111.2,
                               lon + dx / (111.2 * np.cos(np.radians(lat))),
                               SCALE, "acc", FS))
    return out


def record(channel, quakes, start, seconds, rng):
    """Counts for one station; quakes is [(time, lat, lon, magnitude), ...]."""
    t = start + np.arange(int(seconds * FS)) / FS
    acc = rng.normal(0, 2e-5, len(t)) + 0.01
    freq = 1.5
    w = 2 * np.pi * freq
    for when, lat, lon, mag in quakes:
        dist = float(ph.distance_km(lat, lon, channel.lat, channel.lon))
        amp = ph.pd_from_magnitude(mag, dist)
        ground = np.zeros(len(t))
        for arrival, gain in ((ph.p_travel_time(dist), 1), (ph.s_travel_time(dist), 5)):
            dt = t - when - float(arrival)
            on = dt > 0
            # Built as displacement so the ground returns to where it started.
            envelope = (1 - np.exp(-dt[on] / 0.15)) ** 3
            envelope *= np.exp(-np.maximum(dt[on] - 5, 0) / 10)
            ground[on] += gain * amp * envelope * np.sin(w * dt[on])
        acc += np.gradient(np.gradient(ground, 1 / FS), 1 / FS)
    return np.round(acc * SCALE)


def packets(channels, quakes, start, seconds, seed=1):
    rng = np.random.default_rng(seed)
    return [(c.key, start, FS, record(c, quakes, start, seconds, rng)) for c in channels]
