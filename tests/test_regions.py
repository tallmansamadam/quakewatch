"""Taiwan's sensor feed and Japan's official warnings."""
import base64
import gzip
import json
import math
import threading

import numpy as np
import pytest

from quakewatch import cli, japan, places, taiwan, watcher
from quakewatch import physics as ph
from quakewatch.engine import Settings

TAIPEI = Settings("Taipei", 25.0478, 121.5319)
TOKYO = Settings("Tokyo", 35.69, 139.69)
T0 = 1_000_000.0


def sites():
    """A made-up network along Taiwan, one sensor every 25 km or so."""
    found = [(lat, lon) for lat in np.arange(22, 25.3, .22) for lon in np.arange(120.4, 121.9, .25)
             if lon < 121.2 + (lat - 22) * .28]
    return {f"D{i}": (f"S{i}", float(a), float(b)) for i, (a, b) in enumerate(found)}


def shake(engine, quakes, start=-20, end=60, bumps=(), step=.5):
    """Play earthquakes (time, lat, lon, depth, magnitude) and bumps (time, device, gal)."""
    rng = np.random.default_rng(7)
    slowest = 0
    for t in np.arange(start, end, step):
        frame = {}
        for device, (_, lat, lon) in engine.sites.items():
            gal = .6 * 10 ** rng.normal(0, .05)
            for when, a, b, depth, mag in quakes:
                km = float(ph.distance_km(a, b, lat, lon))
                top = float(taiwan.pga(mag, math.hypot(km, depth)))
                p, s = float(ph.p_travel_time(km, depth, 32)), float(ph.s_travel_time(km, depth, 32))
                if t - when > p:
                    gal += (top * taiwan.p_share(depth) * min(1, (t - when - p + .3) / 2)
                            * math.exp(-(t - when - p) / 15))
                if t - when > s:
                    gal += top * min(1, (t - when - s + .3) / 2) * math.exp(-(t - when - s) / 12)
            gal += sum(g for when, d, g in bumps if d == device and when <= t < when + 2)
            frame[device] = {"i": 0.1, "pga": round(gal, 2)}
        engine.frame(T0 + t, frame, T0 + t + .6)
    return engine


def test_taipei_is_warned_before_a_strong_hualien_earthquake():
    e = shake(taiwan.ShakeEngine(sites(), TAIPEI), [(0, 23.9, 121.6, 20, 7.0)])
    assert len(e.events) == 1
    v = e.events[0]
    assert v.alerted and v.alert_info["warning_seconds"] > 15
    assert ph.distance_km(v.lat, v.lon, 23.9, 121.6) < 20
    assert abs(v.magnitude - 7.0) < .6


def test_faint_or_distant_shaking_in_taipei_stays_silent():
    e = shake(taiwan.ShakeEngine(sites(), TAIPEI), [(0, 22.6, 121.0, 15, 5.0)])
    assert len(e.events) == 1 and not e.events[0].alerted


def test_slammed_doors_are_not_an_earthquake():
    rng = np.random.default_rng(3)
    bumps = [(float(rng.uniform(0, 300)), f"D{rng.integers(60)}", 30) for _ in range(60)]
    e = shake(taiwan.ShakeEngine(sites(), TAIPEI), [], end=300, bumps=bumps)
    assert not any(v.alerted for v in e.events)


@pytest.mark.parametrize("first, second", [
    ((0, 23.0, 121.2, 15, 4.8), (25, 24.4, 121.7, 15, 6.8)),      # elsewhere
    ((0, 23.9, 121.6, 15, 4.6), (40, 23.9, 121.6, 15, 7.2)),      # a foreshock
    ((0, 24.4, 121.7, 15, 4.6), (12, 24.45, 121.72, 15, 7.0))])   # almost together
def test_a_bigger_earthquake_soon_after_a_small_one_still_warns(first, second):
    e = shake(taiwan.ShakeEngine(sites(), TAIPEI), [first, second], end=second[0] + 30)
    alerts = [v.alerted - T0 - second[0] for v in e.events if v.alerted]
    assert alerts and 0 < alerts[0] < 14


def test_two_sensors_at_one_address_are_one_site():
    text = ("loc_code,id,lat,lon,floor,code,net,time,work\n"
            "1,A,25.0301,121.5601,2,1,3,x,1\n2,B,25.0303,121.5602,9,1,3,x,1\n3,C,24.5,121.0,1,1,3,x,1\n")
    s = taiwan.parse_sites(text)
    assert s["A"] == s["B"] != s["C"]
    e = taiwan.ShakeEngine(s, TAIPEI)
    for i in range(20):
        e.frame(T0 + i, {"A": {"i": 0, "pga": .6}, "B": {"i": 0, "pga": .6}}, T0 + i)
    e.frame(T0 + 20, {"A": {"i": 3, "pga": 40}, "B": {"i": 0, "pga": .6}}, T0 + 20)
    assert not e._loose                                    # only one of the two shook
    e.frame(T0 + 21, {"A": {"i": 3, "pga": 40}, "B": {"i": 3, "pga": 30}}, T0 + 21)
    assert len(e._loose) == 1


def test_old_and_empty_frames_do_no_harm():
    e = taiwan.ShakeEngine(sites(), TAIPEI)
    e.frame(T0, {}, T0)
    e.frame(T0 - 5, {"D0": {"i": 1, "pga": 99}}, T0)
    e.frame(T0 + 1, {"D0": {"i": -3.0}, "nobody": {"i": 0, "pga": 1}}, T0)
    state = e.snapshot(T0 + 1)
    assert not state["events"] and all(s["delay"] is None for s in state["stations"])


class Lines(list):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def test_the_stream_is_read_and_reconnects(monkeypatch):
    frame = {"ts": 1790619680000, "stations": {"A": {"i": 0.1, "pga": 0.6}}}
    data = base64.b64encode(gzip.compress(json.dumps(frame).encode()))
    good = Lines([b"retry: 3000\n", b"event: info\n", b'data: {"location":"x"}\n', b"\n",
                  b": ping 1\n", b"data: " + data + b"\n"])
    answers = [good, OSError("gone"), Lines([b"data: rubbish\n"]), good]

    def connect(request, timeout):
        assert timeout <= 15                               # a silent line must be noticed
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    monkeypatch.setattr(taiwan.urllib.request, "urlopen", connect)
    stop = threading.Event()
    monkeypatch.setattr(stop, "wait", lambda s: None)
    got = taiwan.stream(stop)
    assert next(got) == next(got) == (1790619680.0, frame["stations"])
    assert not answers


# ---- Japan -----------------------------------------------------------------

def report(serial=1, **changes):
    """In the shape of https://wolfx.jp/docs/open-api, 23:15:10 in Japan."""
    return {"EventID": "20240417231454", "Serial": serial, "AnnouncedTime": "2024/04/17 23:15:10",
            "OriginTime": "2024/04/17 23:14:47", "Latitude": 34.9, "Longitude": 140.4,
            "Magnitude": 6.6, "Depth": 40, "MaxIntensity": "6弱", "WarnArea": [], "isWarn": False,
            "isTraining": False, "isAssumption": False, "isCancel": False} | changes


def area(shindo="5弱", time="231522", kind="警報", arrive="未到達", name="東京都２３区", low="4"):
    return {"Chiiki": name, "Shindo1": shindo, "Shindo2": low, "Time": time, "Type": kind,
            "Arrive": arrive}


NOW = japan.when("2024/04/17 23:15:10") + .5


@pytest.fixture
def tokyo():
    return japan.OfficialEngine("東京都２３区", TOKYO)


def test_the_agencys_own_numbers_are_shown(tokyo):
    tokyo.report(report(WarnArea=[area(name="千葉県北東部", shindo="6弱"), area()]), NOW)
    e = tokyo.events[0]
    assert e.alerted == NOW
    assert e.alert_info["shindo"] == "5 lower" and e.alert_info["warning_seconds"] == 11.5
    state = tokyo.snapshot(NOW)
    assert state["feed"]["area"] == "東京都２３区" and state["events"][0]["home"]["intensity"] == 6
    json.dumps(state)


def test_other_areas_and_small_shaking_stay_silent(tokyo):
    tokyo.report(report(WarnArea=[area(name="千葉県北東部")]), NOW)
    tokyo.report(report(2), NOW)
    tokyo.settings.alert_intensity = 6
    tokyo.report(report(3, WarnArea=[area("4", kind="予報")]), NOW)
    assert not tokyo.events[0].alerted and len(tokyo.events) == 1
    tokyo.report(report(4, WarnArea=[area("5強")]), NOW)     # it grew
    assert tokyo.events[0].alerted


def test_training_old_repeated_and_withdrawn_reports(tokyo):
    warned = dict(WarnArea=[area()])
    tokyo.report(report(isTraining=True, **warned), NOW)
    tokyo.report(report(**warned), NOW + 3600)
    assert not tokyo.events
    tokyo.report(report(3, **warned), NOW)
    tokyo.report(report(2, isCancel=True), NOW)             # out of order
    assert tokyo.events[0].status == "active"
    tokyo.report(report(4, isCancel=True), NOW)
    tokyo.report(report(4, **warned), NOW)
    assert tokyo.events[0].status == "cancelled" and len(tokyo.events) == 1


def test_stand_in_values_are_not_shown_as_facts(tokyo):
    # Magnitude 1.0 and the place are placeholders until several stations agree.
    tokyo.report(report(isAssumption=True, Magnitude=1.0, WarnArea=[
        area("6弱", low="不明", arrive="主要動到達時刻の予測なし（PLUM 法による予測）")]), NOW)
    e = tokyo.events[0]
    assert e.alerted and e.magnitude is None and e.rough
    first = e.alert_info["s_arrival"]
    assert first == NOW                                     # no time given: it may be here
    tokyo.report(report(2, isAssumption=True, Magnitude=1.0, WarnArea=[
        area("6強", arrive="主要動到達時刻の予測なし（PLUM 法による予測）")]), NOW + 4)
    assert tokyo.home_view(e)["s_arrival"] == first and tokyo.home_view(e)["shindo"] == "6 upper"


def test_strength_without_a_place_warns_only_nearby(tokyo):
    alone = dict(Magnitude=0.0, Depth=10, MaxIntensity="5弱")
    tokyo.report(report(Latitude=35.6, Longitude=139.9, **alone), NOW)
    tokyo.report(report(EventID="x", Latitude=29.8, Longitude=129.9, **alone), NOW)
    assert [bool(e.alerted) for e in tokyo.events] == [True, False]


def test_a_wrong_computer_clock_does_not_silence_or_shift_the_alarm(tokyo):
    tokyo.report(report(WarnArea=[area()]), NOW + 900, clock_ahead=900)
    assert tokyo.events[0].alert_info["warning_seconds"] == 11.5


def test_arrival_just_after_midnight():
    near = japan.when("2024/04/17 23:59:55")
    assert japan.clock("000007", near) == near + 12
    assert japan.clock("235950", near + 10) == near - 5


@pytest.mark.parametrize("lat, lon, name", [
    (35.69, 139.69, "東京都２３区"), (34.69, 135.50, "大阪府北部"), (43.06, 141.35, "石狩地方中部"),
    (34.20, 129.29, "長崎県対馬"), (33.0, 136.5, "和歌山県南部")])
def test_places_in_japan_find_their_area(lat, lon, name):
    assert japan.covers(lat, lon) and japan.area_of(lat, lon) == name


def test_neighbours_are_not_japan_or_taiwan():
    for lat, lon in ((35.1, 129.04), (37.57, 127), (43.1, 131.9), (46.96, 142.7), (31.2, 121.5),
                     (24.48, 118.09), (14.6, 121), (34.05, -118.25)):
        assert not japan.covers(lat, lon) and not taiwan.covers(lat, lon)


# ---- choosing the source ---------------------------------------------------

def test_the_place_decides_the_source(monkeypatch):
    monkeypatch.setattr(taiwan, "fetch_sites", sites)
    config = cli.load_config(None)
    assert cli.open_region(config) is None                  # Los Angeles
    config["home"] = {"name": "Taipei", "lat": 25.05, "lon": 121.53}
    config["alert"]["webhook"] = "http://example.invalid"
    engine, _ = cli.open_region(config)
    # Taiwan's law: these alarms are for this computer only.
    assert isinstance(engine, taiwan.ShakeEngine) and engine.on_alert is None
    config["home"] = {"name": "Tokyo", "lat": 35.69, "lon": 139.69}
    assert isinstance(cli.open_region(config)[0], japan.OfficialEngine)
    config["network"]["regional"] = False
    assert cli.open_region(config) is None


def test_moving_between_countries_while_running(tmp_path):
    stop, fed = threading.Event(), []

    def region(config):
        name = config["home"]["name"]
        engine = {"Taipei": lambda: taiwan.ShakeEngine(sites()),
                  "Tokyo": lambda: japan.OfficialEngine("東京都２３区")}[name]()
        engine.settings.home_name = name

        def run(done):
            fed.append(name)
            done.wait(20)
            fed.append(name + " ended")
        return engine, run

    w = watcher.Watcher(cli.load_config(None), None, cli.make_engine, stop,
                        watcher.load_settings(tmp_path / "none"), tmp_path / "s.json", region)
    threading.Thread(target=w.run, daemon=True).start()

    def until(test):
        for _ in range(1000):
            if test():
                return
            stop.wait(.01)
        raise AssertionError(fed)

    until(lambda: fed == ["Taipei"])
    first = next(w.engine._ids)
    w.change({"place": next(p["id"] for p in places.search("tokyo") if p["name"] == "Tokyo")})
    until(lambda: {"Taipei ended", "Tokyo"} <= set(fed))
    assert next(w.engine._ids) > first and w.state()["status"] == "ready"
    stop.set()
