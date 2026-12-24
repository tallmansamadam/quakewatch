import http.client
import json
import threading
import time

import pytest

from quakewatch import cli, places, seedlink, simulate, watcher
from quakewatch.server import serve

LA = "city:5368361"


def names(query):
    return [p["name"] for p in places.search(query)]


def test_search_finds_cities_and_faults():
    assert names("taipei")[0] == "Taipei"
    assert names("ZURICH")[0] == "Zürich"
    assert names("los angeles, california")[0] == "Los Angeles"
    assert names("san andreas")[0] == "San Andreas"
    kinds = {p["kind"] for p in places.search("san")}
    assert kinds == {"city", "fault"}
    assert names("") == names("   ") == names("no such place at all") == []


def test_places_have_stable_ids():
    assert places.get(watcher.TAIPEI)["name"] == "Taipei"
    assert places.get(LA)["name"] == "Los Angeles"
    fault = places.search("shanchiao")[0]
    assert places.get(fault["id"])["lines"]
    for bad in ("city:1", "", "line:", "line:x", "line:-1", "line:99999999", "line:²"):
        assert places.get(bad) is None


def test_every_drawn_fault_can_be_chosen():
    whole = places.get(places.search("san andreas")[0]["id"])
    options = places.on_line(whole["lines"][0])
    assert options[0]["name"].startswith("San Andreas (")          # the section comes first
    assert options[-1]["name"] == "San Andreas"
    named = {i for _, p in places._all().values() for i in p.get("lines", ())}
    plain = next(i for i in range(9999) if i not in named)
    option, = places.on_line(plain)
    assert option["name"] == "Unnamed fault" and places.get(option["id"])["lines"] == [plain]


@pytest.mark.parametrize("bad", [
    {"place": "city:1"}, {"place": 5}, {"min_magnitude": 99}, {"min_magnitude": True},
    {"min_intensity": float("nan")}, {"radius_km": "far"}, {"layers": {"x": True}},
    {"layers": {"map": 1}}, {"home": {}}])
def test_bad_settings_are_refused(bad):
    with pytest.raises(ValueError):
        watcher.merge(watcher.load_settings("missing"), bad)


def test_damaged_settings_file_means_defaults(tmp_path):
    f = tmp_path / "s.json"
    for text in ("{", "[1]", "3", '{"place": "gone"}', '{"layers": 7}', "\x00"):
        f.write_text(text)
        assert watcher.load_settings(f) == {"place": watcher.TAIPEI, "layers": watcher.LAYERS}


def wait_for(condition):
    end = time.time() + 10
    while not condition():
        assert time.time() < end, "timed out"
        time.sleep(.01)


@pytest.fixture
def watch(tmp_path, monkeypatch):
    monkeypatch.setattr(seedlink, "stream_packets", lambda *a: iter(()))
    stop, gate = threading.Event(), threading.Event()
    gate.set()

    def find(config):
        gate.wait(10)
        h = config["home"]
        return [] if h["name"] == "Taipei" else simulate.network(h["lat"], h["lon"])

    path = tmp_path / "deep" / "settings.json"
    w = watcher.Watcher(cli.load_config(None), find, cli.make_engine, stop,
                        watcher.load_settings(path), path)
    w.gate = gate
    threading.Thread(target=w.run, daemon=True).start()
    yield w
    gate.set()
    stop.set()


def test_starts_in_taipei_and_says_when_it_has_no_stations(watch):
    wait_for(lambda: watch.status == "ready")
    assert watch.engine.settings.home_name == "Taipei" and not watch.engine.stations


def test_old_place_is_watched_until_the_new_one_is_ready(watch):
    watch.change({"place": LA})
    wait_for(lambda: watch.status == "ready")
    old = watch.engine
    assert old.settings.home_name == "Los Angeles" and old.stations
    first_id = next(old._ids)

    watch.gate.clear()
    watch.change({"place": places.search("hayward, united")[0]["id"], "min_magnitude": 6})
    assert watch.state()["status"] == "loading"
    assert watch.engine is old and old.settings.home_name == "Los Angeles"
    assert old.settings.alert_magnitude == 6                       # limits apply at once
    watch.gate.set()
    wait_for(lambda: watch.status == "ready")
    assert watch.engine is not old and watch.engine.settings.home_name.startswith("Hayward")
    assert watch.engine.settings.alert_magnitude == 6
    # A repeated id would keep the alarm silent, because the screen has seen it before.
    assert next(watch.engine._ids) > first_id

    assert watcher.load_settings(watch.path) == watch.chosen


def test_changing_place_twice_ends_at_the_last(watch):
    wait_for(lambda: watch.status == "ready")
    watch.gate.clear()
    watch.change({"place": LA})
    time.sleep(.7)                                                 # the search has begun
    watch.change({"place": places.search("hayward, united")[0]["id"]})
    watch.gate.set()
    wait_for(lambda: watch.status == "ready")
    assert watch.engine.settings.home_name.startswith("Hayward")


def test_network_trouble_is_shown_and_retried(tmp_path):
    stop, tries = threading.Event(), []

    def find(config):
        tries.append(1)
        if len(tries) < 3:
            raise OSError("no internet")
        return []

    w = watcher.Watcher(cli.load_config(None), find, cli.make_engine, stop)
    seen = []
    w._wait = lambda s: (seen.append(w.status), stop.set() if len(tries) == 3 else None)
    w.run()
    assert seen == ["offline", "offline", "ready"]


def test_only_this_dashboard_may_change_settings():
    got = []

    def change(body):
        if body.get("bad"):
            raise ValueError("no")
        got.append(body)

    server = serve(lambda: {"ok": 1}, port=0, change=change)
    port = server.server_port

    def post(body='{"a": 1}', **headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("POST", "/api/settings", body, {"Content-Type": "application/json"}
                  | {k.replace("_", "-"): v for k, v in headers.items()})
        return c.getresponse().status

    assert post() == post(Origin=f"http://127.0.0.1:{port}") == 200
    assert post(Origin="https://evil.example") == post(Origin="null") == 403
    assert post(Host="evil.example") == post(Content_Type="text/plain") == 403
    assert post('{"bad": 1}') == post("[]") == post("junk") == post("") == 400
    assert got == [{"a": 1}, {"a": 1}]
    server.shutdown()

    replay = serve(lambda: {}, port=0)                             # nothing to change here
    port = replay.server_port
    assert post() == 404
    replay.shutdown()


def test_recent_station_list_is_reused(monkeypatch, tmp_path):
    calls = []

    def ask(host, port):
        calls.append(host)
        return {("CI", "PAS", "", "HHZ")}

    monkeypatch.setattr(seedlink, "streaming_now", ask)
    assert cli.find_streams("x", 1, tmp_path) == cli.find_streams("x", 1, tmp_path)
    assert calls == ["x"]
    cli.find_streams("y", 1, tmp_path)
    assert calls == ["x", "y"]
    assert json.loads((tmp_path / "streams.json").read_text())[0] == "y"
