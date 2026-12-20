"""Plays stored or synthetic records through the engine as if live."""
import heapq
import threading
import time


def schedule(traces, packet_s=1.0, latency_s=5.0):
    """Cut traces into packets, ordered by when each would have arrived."""
    out = []
    for n, (key, t0, fs, counts) in enumerate(traces):
        step = max(int(packet_s * fs), 1)
        for i in range(0, len(counts), step):
            part = counts[i:i + step]
            arrival = t0 + (i + len(part)) / fs + latency_s
            heapq.heappush(out, (arrival, n, i, key, t0 + i / fs, fs, part))
    while out:
        arrival, _, _, key, t, fs, part = heapq.heappop(out)
        yield arrival, key, t, fs, part


class Clock:
    """The time shown to the engine and dashboard."""

    def __init__(self):
        self.now = time.time()
        self.live = True

    def __call__(self):
        return time.time() if self.live else self.now


def run(engine, traces, clock, speed=0.0, packet_s=1.0, latency_s=5.0, stop=None):
    """speed 1 is real time, 10 is ten times faster, 0 is flat out."""
    stop = stop or threading.Event()
    clock.live = False
    first = wall = None
    for arrival, key, t, fs, part in schedule(traces, packet_s, latency_s):
        if stop.is_set():
            return
        if first is None:
            first, wall = arrival, time.monotonic()
        if speed > 0:
            while not stop.is_set():
                due = first + (time.monotonic() - wall) * speed
                if due >= arrival:
                    break
                clock.now = due
                stop.wait(min((arrival - due) / speed, 0.05))
        clock.now = arrival
        engine.ingest(key, t, fs, part, arrival)
    engine.tick(clock.now)
