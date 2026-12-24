"""Command line: live, replay and demo."""
import argparse
import json
import logging
import socket
import threading
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

from . import (benchmark, desktop, fdsn, japan, local, physics, replay, seedlink, simulate, taiwan,
               watcher)
from .engine import Engine, Settings
from .server import serve
from .timefmt import iso, parse

log = logging.getLogger("quakewatch")

DEFAULTS = {
    "home": {"name": "Los Angeles", "lat": 34.05, "lon": -118.25},
    "alert": {"min_magnitude": 4.5, "min_intensity": 3.0, "webhook": ""},
    "network": {"networks": "*", "radius_km": 250, "max_stations": 120,
                "min_stations": 4, "regional": True, "host": "rtserve.earthscope.org", "port": 18000},
    "dashboard": {"host": "127.0.0.1", "port": 8765, "map_tiles": True},
    "local": {"host": "0.0.0.0", "port": 8888, "agree": 2},
}


def load_config(path):
    config = {k: dict(v) for k, v in DEFAULTS.items()} | {"sensors": []}
    if path:
        with open(path, "rb") as f:
            loaded = tomllib.load(f)
        try:
            config["sensors"] = [local.SensorConfig(**s) for s in loaded.pop("sensors", [])]
        except TypeError as e:
            raise SystemExit(f"{path}: [[sensors]]: {e}") from e
        for section, values in loaded.items():
            if section not in config:
                raise SystemExit(f"{path}: unknown section [{section}]")
            unknown = set(values) - set(config[section])
            if unknown:
                raise SystemExit(f"{path}: unknown setting in [{section}]: "
                                 + ", ".join(sorted(unknown)))
            config[section].update(values)
    return config


def webhook_sender(url):
    def send(info):
        def post():
            req = urllib.request.Request(
                url, json.dumps(info).encode(), {"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req, timeout=5).close()
            except OSError as e:
                log.error("webhook failed: %s", e)
        threading.Thread(target=post, daemon=True).start()
    return send if url else None


def settings_from(config):
    h, a = config["home"], config["alert"]
    return Settings(h["name"], h["lat"], h["lon"], config["network"]["min_stations"],
                    a["min_magnitude"], a["min_intensity"])


def make_engine(channels, config, notify=True):
    return Engine(channels, settings_from(config),
                  webhook_sender(config["alert"]["webhook"]) if notify else None)


def open_region(config):
    """Taiwan's fast sensors or Japan's official warnings, if the place is there."""
    h = config["home"]
    for region in (taiwan, japan) if config["network"]["regional"] else ():
        if region.covers(h["lat"], h["lon"]):
            return region.open_feed(config, settings_from(config),
                                    webhook_sender(config["alert"]["webhook"]))
    return None


def start_local(config, stop):
    """Listen to your own sensors, if any are set up."""
    if not config["sensors"]:
        return None
    n = config["local"]
    site = local.LocalSite(config["sensors"], config["home"]["name"], n["agree"],
                           webhook_sender(config["alert"]["webhook"]))
    port = local.listen(site, n["host"], n["port"], stop)
    print(f"Listening for {len(site.sensors)} of your own sensors on UDP port {port}", flush=True)
    return site


def start_dashboard(current, clock, config, mode, site=None, watch=None):
    """current() returns the engine to show, which live mode swaps once it has stations."""
    d = config["dashboard"]

    def state():
        return {"mode": mode, "tiles": d["map_tiles"], "watch": watch.state() if watch else None,
                "local": site.snapshot(clock()) if site else None, **current().snapshot(clock())}

    server = serve(state, d["host"], d["port"], *((watch.change, watch.recent) if watch else ()))
    url = f"http://{d['host']}:{server.server_port}"
    print(f"Dashboard: {url}", flush=True)
    return url, state


def wait_forever():
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


def find_streams(host, port, cache=None, waits=(2, 5, 10, 20), fresh_s=600, usable_s=86400):
    """Ask what is streaming, riding out brief server trouble.

    A list from the last few minutes is used as it is, so changing place is quick.
    If the server does not answer, a list up to a day old will do at once, and an
    older one after the last try. Without any, return None: "try every known station".
    """
    saved = Path(cache) / "streams.json" if cache else None

    def last(max_age):
        try:
            if time.time() - saved.stat().st_mtime > max_age:
                return None
            old_host, keys = json.loads(saved.read_text())
            return {tuple(k) for k in keys} if old_host == host and keys else None
        except (AttributeError, OSError, ValueError):
            return None

    if found := last(fresh_s):
        return found
    for wait in (*waits, None):
        try:
            found = seedlink.streaming_now(host, port)
            if saved:
                saved.parent.mkdir(parents=True, exist_ok=True)
                saved.write_text(json.dumps([host, sorted(found)]))
            return found
        except (OSError, seedlink.SeedLinkError, seedlink.ET.ParseError) as e:
            if old := last(usable_s if wait else float("inf")):
                log.warning("%s; using the last known station list", e)
                return old
            if wait is None:
                log.warning("%s; trying every known station instead", e)
                return None
            log.warning("could not list stations (%s); retrying in %d s", e, wait)
            time.sleep(wait)


def live_channels(args, config):
    h, n = config["home"], config["network"]
    now = time.time()
    print("Asking the server which stations are streaming ...", flush=True)
    fresh = find_streams(n["host"], n["port"], args.cache)
    return fdsn.fetch_channels(
        h["lat"], h["lon"], n["radius_km"], iso(now // 86400 * 86400), iso(now + 86400 * 365),
        n["networks"], max_stations=n["max_stations"], cache=args.cache, only=fresh)


def cmd_live(args, config, stop=None, ready=None):
    """ready(url, state) is called once the dashboard is up."""
    stop = stop or threading.Event()
    # A config file decides everything at the start; changes then last until QuakeWatch closes.
    path = None if args.config else watcher.SETTINGS_FILE
    saved = None if args.config else watcher.load_settings()
    # Your own sensors and the dashboard come first: they need no internet.
    site = start_local(config, stop)
    watch = watcher.Watcher(config, lambda c: live_channels(args, c), make_engine, stop, saved, path,
                            open_region)
    dashboard = start_dashboard(lambda: watch.engine, replay.Clock(), config, "live", site, watch)
    if ready:
        ready(*dashboard)
    threading.Thread(target=watch.run, daemon=True).start()
    try:
        while not stop.wait(args.status_every):
            s = watch.engine.snapshot(time.time())
            delays = sorted(x["delay"] for x in s["stations"] if x["delay"] is not None)
            live = [x for x in delays if x < s["fresh_s"]]
            if s["feed"] and s["feed"]["kind"] == "official":
                print(f"{iso(time.time())}  {s['home']['name']}: official warnings "
                      f"{'connected' if s['feed']['connected'] else 'NOT connected'}, "
                      f"{len(s['events'])} events", flush=True)
                continue
            middle = f"{live[len(live) // 2]:.1f} s" if live else "n/a"
            print(f"{iso(time.time())}  {s['home']['name']}: {len(live)}/{len(s['stations'])} "
                  f"stations live, median delay {middle}, {len(s['events'])} events"
                  + (f", own sensors online: {sum(x.online for x in site.sensors)}"
                     f"/{len(site.sensors)}" if site else ""), flush=True)
    except KeyboardInterrupt:
        stop.set()


def cmd_desktop(args, config):
    """The live detector in the background, with the dashboard in its own window."""
    stop, up, found = threading.Event(), threading.Event(), []
    config["dashboard"] |= {"host": "127.0.0.1", "port": 0}     # any free port

    def ready(*dashboard):
        found[:] = dashboard
        up.set()

    def watch():
        try:
            cmd_live(args, config, stop, ready)
        except (Exception, SystemExit) as e:
            log.exception("the detector stopped")
            found.append(e)
            up.set()

    threading.Thread(target=watch, daemon=True).start()
    up.wait()
    if len(found) == 1:
        raise SystemExit(f"The detector could not start: {found[0]}")
    desktop.run(*found[:2], stop)


def report(engine, truth):
    """Compare what the detector said with the catalogue."""
    print(f"\nCatalogue: {truth['title']}")
    events = [e for e in engine.events if abs(e.origin - truth["time"]) < 15]
    others = len(engine.events) - len(events)
    if not events:
        print("MISSED: no event was detected near that time.")
    for e in events:
        off = physics.distance_km(e.lat, e.lon, truth["lat"], truth["lon"])
        print(f"Detected {e.detected - truth['time']:.1f} s after the earthquake began; "
              f"final M{e.magnitude} from {len(e.picks)} stations, epicentre off by {off:.0f} km")
        print("  seconds   M     stations")
        for since, mag, count, _, _ in e.history[:12]:
            print(f"  {since:6.1f}   {mag or '-':<5} {count}")
        home = engine.home_view(e)
        if e.alerted:
            a = e.alert_info
            print(f"ALERT at {e.alerted - truth['time']:.1f} s: M{a['magnitude']}, predicted "
                  f"intensity {a['intensity']}, {a['warning_seconds']:.0f} s before strong "
                  f"shaking at {a['place']} ({home['distance_km']:.0f} km away)")
        else:
            print(f"No alert: predicted intensity {home['intensity']} at "
                  f"{engine.settings.home_name} is below the alert settings")
    print(f"Other events declared in this window: {others}")


def cmd_replay(args, config):
    truth = fdsn.fetch_event(args.event)
    print(f"Loading {truth['title']} ...", flush=True)
    start, end = truth["time"] - 60, truth["time"] + args.seconds
    channels = fdsn.fetch_channels(
        truth["lat"], truth["lon"], args.radius, iso(start), iso(end),
        config["network"]["networks"], args.center,
        config["network"]["max_stations"], args.cache)
    traces = fdsn.fetch_waveforms(channels, iso(start), iso(end), args.center, args.cache)
    have = {t[0] for t in traces}
    channels = [c for c in channels if c.key in have]
    if not channels:
        raise SystemExit("No recordings available. Try another --center or --radius.")
    print(f"{len({c.station for c in channels})} stations", flush=True)
    engine = play(args, config, channels, traces, "replay")
    report(engine, truth)
    if args.dashboard:
        wait_forever()


def cmd_scan(args, config):
    """Count hits, misses and false events over a stretch of past data."""
    h, n = config["home"], config["network"]
    start = parse(args.start)
    end = start + args.minutes * 60
    channels = fdsn.fetch_channels(h["lat"], h["lon"], n["radius_km"], iso(start), iso(end),
                                   n["networks"], args.center, n["max_stations"], args.cache)
    print(f"Loading {args.minutes} minutes from {len({c.station for c in channels})} "
          "stations ...", flush=True)
    traces = fdsn.fetch_waveforms(channels, iso(start), iso(end), args.center, args.cache)
    engine = make_engine(channels, config, notify=False)
    replay.run(engine, traces, replay.Clock(), latency_s=5.0)
    truth = fdsn.fetch_catalogue(h["lat"], h["lon"], n["radius_km"] + 150,
                                 iso(start), iso(end), 0)
    matched = set()
    print("\nDetected:")
    for e in engine.events:
        near = [i for i, q in enumerate(truth) if abs(q[0] - e.origin) < 10
                and physics.distance_km(q[1], q[2], e.lat, e.lon) < 60]
        matched.update(near)
        what = (f"M{truth[near[0]][3]:.1f} {truth[near[0]][4]}" if near
                else "NOT IN CATALOGUE")
        print(f"  {iso(e.origin)}  M{e.magnitude or '?':<5} {len(e.picks):3d} stations  "
              f"{e.status:9}  {'ALERTED  ' if e.alerted else ''}{what}")
    inside = [(i, q) for i, q in enumerate(truth) if q[3] >= args.min_magnitude
              and physics.distance_km(q[1], q[2], h["lat"], h["lon"]) < n["radius_km"]]
    missed = [q for i, q in inside if i not in matched]
    print(f"\nCatalogue M{args.min_magnitude}+ inside the network: {len(inside)}, "
          f"missed {len(missed)}; alerts raised: "
          f"{sum(e.alerted is not None for e in engine.events)}")
    for q in missed:
        print(f"  missed {iso(q[0])} M{q[3]:.1f} {q[4]}")


def cmd_benchmark(args, config):
    results = benchmark.run(args.output, args.cache, args.workers, args.limit,
                            latency=args.latency, seed=args.seed, first=args.first, last=args.last)
    print("\n" + benchmark.summary(results))


def cmd_demo(args, config):
    h = config["home"]
    start = time.time()
    lat, lon = h["lat"] + 0.9, h["lon"] + 0.7
    channels = simulate.network(lat - 0.2, lon - 0.2)
    traces = simulate.packets(channels, [(start + 40, lat, lon, args.magnitude)], start, 130)
    truth = {"time": start + 40, "lat": lat, "lon": lon,
             "title": f"M {args.magnitude} - simulated, not a real earthquake"}
    report(play(args, config, channels, traces, "demo"), truth)
    if args.dashboard:
        wait_forever()


def cmd_drill(args, config):
    """Pretend to be a sensor on this computer and send it an earthquake."""
    rate, size = 100, 20
    channel = simulate.network(0, 0, n=1)[0]
    counts = simulate.record(channel, [(args.quiet, .3, 0, args.magnitude)], 0,
                             args.quiet + 25, np.random.default_rng())
    print(f"Sending {args.quiet:.0f} s of quiet, then a simulated M{args.magnitude}, "
          f"to {args.host}:{args.port}", flush=True)
    start = time.time()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for i in range(0, len(counts) - size, size):
            time.sleep(max(start + (i + size) / rate - time.time(), 0))
            values = ", ".join(str(int(v)) for v in counts[i:i + size])
            sock.sendto(f"{{'ENZ', {start + i / rate:.3f}, {values}}}".encode(),
                        (args.host, args.port))
    print("Done.")


def play(args, config, channels, traces, mode):
    # Webhooks stay silent: a replay must never set off a real alarm.
    engine, clock = make_engine(channels, config, notify=False), replay.Clock()
    speed = args.speed
    if args.dashboard:
        clock.live, clock.now = False, min(t[1] for t in traces)
        start_dashboard(lambda: engine, clock, config, mode)
        speed = speed or 1.0
    try:
        replay.run(engine, traces, clock, speed, latency_s=args.latency)
    except KeyboardInterrupt:
        pass
    return engine


def main(argv=None):
    p = argparse.ArgumentParser(prog="quakewatch", description=__doc__)
    p.add_argument("-c", "--config", help="TOML settings file")
    p.add_argument("--cache", default=str(Path.home() / ".cache" / "quakewatch"),
                   help="folder for downloaded station lists and recordings")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    live = sub.add_parser("live", help="watch real seismometers now")
    live.add_argument("--status-every", type=float, default=30, metavar="SECONDS")

    desk = sub.add_parser("desktop", help="watch real seismometers in a desktop window")
    desk.set_defaults(status_every=30)

    def common(q):
        q.add_argument("--speed", type=float, default=0,
                       help="1 is real time; default is as fast as possible")
        q.add_argument("--latency", type=float, default=5.0,
                       help="data delay to simulate, in seconds")
        q.add_argument("--dashboard", action="store_true", help="show it in a browser")

    rep = sub.add_parser("replay", help="run a past earthquake through the detector")
    rep.add_argument("event", help="USGS event id, e.g. ci38457511")
    rep.add_argument("--center", choices=sorted(fdsn.DATA_CENTERS), default="earthscope")
    rep.add_argument("--radius", type=float, default=200, help="station radius, km")
    rep.add_argument("--seconds", type=float, default=90, help="length after the origin")
    common(rep)

    scan = sub.add_parser("scan", help="check for misses and false alarms in past data")
    scan.add_argument("start", help="UTC start, e.g. 2019-05-26T07:40:00")
    scan.add_argument("--minutes", type=int, default=30)
    scan.add_argument("--min-magnitude", type=float, default=2.5)
    scan.add_argument("--center", choices=sorted(fdsn.DATA_CENTERS), default="earthscope")

    bench = sub.add_parser("benchmark", help="score the detector on hundreds of cases")
    bench.add_argument("--output", default="benchmark/2015-2026.jsonl")
    bench.add_argument("--workers", type=int, default=3)
    bench.add_argument("--limit", type=int, help="run only this many new cases")
    bench.add_argument("--latency", type=float, default=benchmark.LATENCY_S,
                       help="data delay to simulate, in seconds")
    bench.add_argument("--seed", type=int, default=2026, help="which random sample")
    bench.add_argument("--first", default=benchmark.FIRST, help="earliest UTC time to sample")
    bench.add_argument("--last", default=benchmark.LAST, help="latest UTC time to sample")

    demo = sub.add_parser("demo", help="simulated earthquake, no network needed")
    demo.add_argument("--magnitude", type=float, default=6.8)
    common(demo)

    drill = sub.add_parser("drill", help="send a simulated earthquake to a running "
                           "`quakewatch live`, as if from your own sensor")
    drill.add_argument("--host", default="127.0.0.1")
    drill.add_argument("--port", type=int, default=8888)
    drill.add_argument("--magnitude", type=float, default=6.5)
    drill.add_argument("--quiet", type=float, default=25, help="seconds before the earthquake")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    config = load_config(args.config)
    command = {"live": cmd_live, "desktop": cmd_desktop, "replay": cmd_replay, "scan": cmd_scan,
               "benchmark": cmd_benchmark,
               "demo": cmd_demo, "drill": cmd_drill}[args.command]
    try:
        command(args, config)
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{e.url.split('?')[0]} answered {e.code} {e.reason}") from e
    except OSError as e:
        raise SystemExit(f"Network or file problem: {e}") from e
    return 0
