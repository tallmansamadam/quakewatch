import json
import socket
import threading

import numpy as np
import pytest

from quakewatch import cli, fdsn, physics, replay, seedlink, simulate
from quakewatch.engine import Engine, Event, Settings, StationPick
from quakewatch.picker import ChannelPick, ChannelPicker

T0 = 1_700_000_000.0
LAT, LON = 35.0, -118.0


def run(quakes, seconds=120, **settings):
    channels = simulate.network(LAT, LON)
    alerts = []
    engine = Engine(channels, Settings(**settings), alerts.append)
    clock = replay.Clock()
    replay.run(engine, simulate.packets(channels, quakes, T0, seconds), clock)
    return engine, alerts, clock


def wave(seed=0):
    """100 s of noise with a P wave at 60 s."""
    x = np.random.default_rng(seed).normal(0, 1e-4, 10000)
    t = np.arange(4000) / 100
    x[6000:] += 0.02 * np.sin(2 * np.pi * 3 * t) * np.exp(-t / 5)
    return x


# ---- physics ---------------------------------------------------------------

def test_magnitude_round_trip():
    for m in (4.0, 5.5, 7.0):
        assert physics.magnitude_from_pd(physics.pd_from_magnitude(m, 60), 60) == pytest.approx(m)


def test_travel_times_increase_and_s_follows_p():
    d = np.arange(0, 400, 5.0)
    p, s = physics.p_travel_time(d), physics.s_travel_time(d)
    assert (np.diff(p) > 0).all() and (s > p).all()


def test_distance_matches_known_value():
    assert physics.distance_km(34.05, -118.25, 37.77, -122.42) == pytest.approx(559, abs=3)


# ---- picker ----------------------------------------------------------------

def feed(x, size, kind="acc"):
    p, picks = ChannelPicker(100, kind), []
    for i in range(0, len(x), size):
        picks += p.process(T0 + i / 100, x[i:i + size])
    return picks


def test_picks_onset_accurately():
    picks = feed(wave(), 100)
    assert len(picks) == 1
    assert picks[0].time == pytest.approx(T0 + 60, abs=0.15)


def test_result_does_not_depend_on_packet_size():
    reference = feed(wave(), 10000)[0]
    for size in (37, 100, 412):
        p = feed(wave(), size)[0]
        assert p.time == pytest.approx(reference.time, abs=0.011)
        assert p.pd(4) == pytest.approx(reference.pd(4), rel=0.02)


def test_ignores_single_sample_spike():
    x = np.random.default_rng(1).normal(0, 1e-4, 10000)
    x[6000] = 0.05
    assert feed(x, 100) == []


def test_gap_resets_instead_of_triggering():
    p, x = ChannelPicker(100, "acc"), np.random.default_rng(1).normal(0, 1e-4, 4000)
    assert p.process(T0, x) == []
    assert p.process(T0 + 500, x + 3.0) == []       # new offset after the gap


def test_repeated_packet_is_dropped():
    p, x = ChannelPicker(100, "acc"), wave()
    p.process(T0, x[:5000])
    assert p.process(T0, x[:5000]) == []
    assert p.next_time == pytest.approx(T0 + 50)


def test_dead_and_broken_channels_stay_quiet():
    assert feed(np.zeros(10000), 100) == []
    x = wave()
    x[5990] = np.nan
    feed(x, 100)                                    # must not raise


# ---- engine ----------------------------------------------------------------

def test_locates_sizes_and_alerts():
    engine, alerts, _ = run([(T0 + 40, LAT + 0.2, LON + 0.2, 6.5)])
    assert len(engine.events) == 1
    e = engine.events[0]
    assert physics.distance_km(e.lat, e.lon, LAT + 0.2, LON + 0.2) < 5
    assert e.origin == pytest.approx(T0 + 40, abs=1)
    assert e.magnitude == pytest.approx(6.5, abs=0.3)
    assert len(alerts) == 1 and alerts[0]["warning_seconds"] > 0


def test_no_events_in_noise():
    engine, alerts, _ = run([], seconds=300)
    assert engine.events == [] and alerts == []


def test_small_quake_is_detected_without_alert():
    engine, alerts, _ = run([(T0 + 40, LAT, LON, 3.8)])
    assert len(engine.events) == 1 and alerts == []


def test_mainshock_seconds_after_foreshock_is_not_missed():
    engine, alerts, _ = run([(T0 + 40, LAT, LON, 4.0), (T0 + 52, LAT + .05, LON, 7.0)])
    assert any(abs(e.origin - T0 - 52) < 2 and e.magnitude > 6 for e in engine.events)
    assert len(alerts) == 1


def test_travel_times_are_continuous_across_the_moho():
    for depth in (29.9, 30.0, 30.1):
        assert physics.p_travel_time(150, depth, 30) == pytest.approx(
            physics.p_travel_time(150, 30, 30), abs=0.1)
    # Below thin crust, waves cross the network as fast as the mantle allows.
    times = physics.p_travel_time(np.array([60.0, 160.0]), 35, 15)
    assert 100 / np.diff(times)[0] == pytest.approx(physics.VPN, rel=0.05)


def test_locates_deep_quake_under_thin_crust(monkeypatch):
    """Under islands like Hawaii a fixed shallow model puts quakes 100 km off."""
    original = physics.p_travel_time
    true_tt = lambda d: original(d, 35, 15)                             # noqa: E731
    monkeypatch.setattr(simulate.ph, "p_travel_time", lambda d, *a: true_tt(d))
    monkeypatch.setattr(simulate.ph, "s_travel_time", lambda d, *a: true_tt(d) * 1.73)
    channels = simulate.network(LAT, LON)
    traces = simulate.packets(channels, [(T0 + 40, LAT + .1, LON, 5.5)], T0, 120)
    monkeypatch.undo()
    engine = Engine(channels)
    replay.run(engine, traces, replay.Clock())
    e = engine.events[0]
    assert physics.distance_km(e.lat, e.lon, LAT + .1, LON) < 10


def test_noise_cluster_does_not_hide_the_real_quake():
    """Seen in Greece, 2018: noise picks formed an event, then took the M6.8's
    first waves for its own S waves, and no alert was raised."""
    channels = simulate.network(LAT, LON)
    engine = Engine(channels)
    quake = (T0 + 58, LAT + 1.2, LON, 6.8)          # just outside the network
    traces = simulate.packets(channels, [quake], T0, 140)
    fake = Event(99, {}, LAT + 1.2, LON, T0 + 46, detected=T0 + 50)
    for st in engine.stations.values():
        noise = ChannelPick("acc", T0 + 50, noise_pd=1e-5, window=4.0)
        fake.picks[st.name] = StationPick(st, T0 + 50, [noise])
    engine.events.append(fake)
    replay.run(engine, traces, replay.Clock())
    assert any(e.alerted and abs(e.origin - quake[0]) < 3 for e in engine.events)


def two_stations(magnitude):
    """Replay a quake recorded by only the two nearest stations."""
    channels = simulate.network(LAT, LON)
    channels.sort(key=lambda c: physics.distance_km(c.lat, c.lon, LAT, LON))
    engine = Engine(channels[:2])
    traces = simulate.packets(channels[:2], [(T0 + 40, LAT, LON, magnitude)], T0, 80)
    replay.run(engine, traces, replay.Clock())
    return engine


def test_two_strong_stations_are_enough_to_alert():
    e, = two_stations(6.5).events
    assert e.strong_start and e.alerted
    assert physics.distance_km(e.lat, e.lon, LAT, LON) < 40


def test_one_strong_and_one_weak_station_are_not_enough():
    engine = two_stations(3.0)
    assert engine.events == []
    assert [sp.strong() for sp in engine._loose].count(True) == 1


def test_early_stations_rejoin_once_the_location_improves():
    """Seen in New Zealand, 2013: stations that did not fit the first rough
    location were left over and later formed phantom quakes."""
    engine = Engine(simulate.network(LAT, LON))
    stations = sorted(engine.stations.values(),
                      key=lambda s: physics.distance_km(s.lat, s.lon, LAT, LON))[:9]
    picks = [StationPick(s, T0 + float(physics.p_travel_time(
        physics.distance_km(s.lat, s.lon, LAT, LON))), [ChannelPick("acc", T0, 1e-6)])
        for s in stations]
    rough = Event(1, {sp.station.name: sp for sp in picks[:2]}, LAT + .35, LON, T0 - 3,
                  detected=T0 + 9, strong_start=True)
    engine.events.append(rough)
    engine._loose.extend(picks[2:-1])
    engine._new_pick(stations[-1], ChannelPick("acc", picks[-1].time, 1e-6), T0 + 10)
    assert len(rough.picks) == 9 and not engine._loose
    assert physics.distance_km(rough.lat, rough.lon, LAT, LON) < 5


def test_distant_quake_filter():
    engine, _, _ = run([(T0 + 40, LAT, LON, 5.0)])
    e = engine.events[0]
    e.magnitude, e.period = 4.5, 2.5
    assert engine._looks_distant(e)
    e.magnitude, e.period = 7.0, 4.0                # large local events are slow too
    assert not engine._looks_distant(e)


def test_snapshot_is_json_at_every_moment():
    channels = simulate.network(LAT, LON)
    engine = Engine(channels)
    traces = simulate.packets(channels, [(T0 + 30, LAT, LON, 6)], T0, 60)
    for n, (now, key, t, fs, part) in enumerate(replay.schedule(traces)):
        engine.ingest(key, t, fs, part, now)
        if n % 20 == 0:
            json.dumps(engine.snapshot(now))
    assert engine.events


# ---- data sources ----------------------------------------------------------

def test_spread_covers_the_edges():
    sites = {f"c{i}": (34 + i * 1e-3, -118.0) for i in range(50)} | {"edge": (36.0, -118.0)}
    chosen = fdsn.spread(sites, 34.0, -118.0, 5)
    assert len(chosen) == 5 and "edge" in chosen


def test_parse_channels_and_filter():
    row = "CI|{}||{}|34.1|-118.1|1|0|0|-90|X|{}|1|M/S|100|2010-01-01T00:00:00|3000-01-01T00:00:00"
    text = "\n".join(["#Network|...", row.format("AAA", "HNZ", 2e5),
                      row.format("AAA", "HHZ", 6e8), row.format("BBB", "HNZ", 0)])
    assert {c.kind for c in fdsn.parse_channels(text, 34, -118, 10)} == {"acc", "vel"}
    only = {("CI", "AAA", "", "HNZ")}
    assert len(fdsn.parse_channels(text, 34, -118, 10, only)) == 1


def test_parse_streams_keeps_only_fresh():
    xml = (b'<seedlink><station network="CI" name="PAS">'
           b'<stream location="" seedname="HNZ" end_time="2023-11-14T22:13:00Z"/>'
           b'<stream location="" seedname="HHZ" end_time="2020-01-01T00:00:00Z"/>'
           b'</station></seedlink>')
    assert seedlink.parse_streams(xml, T0, 300) == {("CI", "PAS", "", "HNZ")}


def test_seedlink_stream_and_reconnect():
    """A fake server sends one packet, drops the line, then serves again."""
    import io

    from obspy import Trace, UTCDateTime
    tr = Trace(np.arange(100, dtype=np.int32), {
        "network": "XX", "station": "S00", "channel": "HNZ",
        "sampling_rate": 100.0, "starttime": UTCDateTime(T0)})
    buf = io.BytesIO()
    tr.write(buf, format="MSEED", reclen=512)
    record = buf.getvalue()
    assert len(record) == 512

    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        for _ in range(2):
            conn, _ = server.accept()
            with conn, conn.makefile("rb") as f:
                for line in f:
                    cmd = line.strip()
                    if cmd == b"HELLO":
                        conn.sendall(b"SeedLink v3.1\r\ntest\r\n")
                    elif cmd == b"END":
                        conn.sendall(b"SL000001" + record)
                        break
                    else:
                        conn.sendall(b"OK\r\n")

    threading.Thread(target=serve, daemon=True).start()
    channel = simulate.network(LAT, LON)[0]
    stop = threading.Event()
    source = seedlink.stream_packets("127.0.0.1", server.getsockname()[1], [channel], stop)
    for _ in range(2):
        key, t0, fs, counts = next(source)
        assert key == ("XX", "S00", "", "HNZ") and fs == 100
        assert t0 == pytest.approx(T0) and counts[5] == 5
    stop.set()
    source.close()
    server.close()


def test_parse_http_streams():
    text = ("FDSN:CI_PAS__H_N_Z/MSEED 2023-11-14T20:00:00.1Z 2023-11-14T22:13:00.123456Z\n"
            "FDSN:CI_ADO_10_H_H_Z/MSEED 2023-11-14T20:00:00Z 2020-01-01T00:00:00Z\n"
            "garbage\n")
    assert seedlink.parse_http_streams(text, T0, 300) == {("CI", "PAS", "", "HNZ")}


def test_startup_survives_dropped_connections(monkeypatch, tmp_path):
    key = ("CI", "PAS", "", "HNZ")
    answers = [ConnectionResetError("dropped"), seedlink.SeedLinkError("cut"), {key}]

    def flaky(host, port):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    monkeypatch.setattr(seedlink, "streaming_now", flaky)
    assert cli.find_streams("x", 1, tmp_path, waits=(0, 0)) == {key}
    answers[:] = [OSError("down")] * 9
    assert cli.find_streams("x", 1, tmp_path, waits=(0, 0)) == {key}   # remembered
    assert cli.find_streams("y", 1, tmp_path, waits=(0, 0)) is None    # other server
    assert cli.find_streams("x", 1, waits=(0, 0)) is None


def test_config_rejects_typos(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text("[home]\nlattitude = 3\n")
    with pytest.raises(SystemExit, match="lattitude"):
        cli.load_config(f)
