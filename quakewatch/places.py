"""Cities and mapped faults that can be chosen as the place to watch."""
import functools
import gzip
import json
import unicodedata
from pathlib import Path

import numpy as np

from .physics import distance_km

HERE = Path(__file__).parent


def packed(name):
    return (HERE / f"{name}.json.gz").read_bytes()


def fold(text):
    """Lower case without accents, so that "zurich" finds "Zürich"."""
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


@functools.cache
def _all():
    """{id: (search text, place)}, biggest first within each kind."""
    out = {}
    for i, (number, name, plain, where, lat, lon, _) in enumerate(json.loads(gzip.decompress(packed("cities")))):
        out[f"city:{number}"] = (fold(f"{name}|{plain}|{where}"), {
            "id": f"city:{number}", "kind": "city", "name": name, "detail": where,
            "lat": lat, "lon": lon})
    for name, where, lat, lon, length, lines in json.loads(gzip.decompress(packed("faults")))["faults"]:
        # Named by its lines, so an id still means the same fault after a restart.
        key = f"fault:{lines[0]}-{len(lines)}-{fold(name)}"
        out[key] = (fold(f"{name}|{where}"), {
            "id": key, "kind": "fault", "name": name, "detail": f"{length} km long, {where}",
            "lat": lat, "lon": lon, "lines": lines})
    return out


def get(place_id):
    """The place with this id, or None."""
    if place_id.startswith("line:"):
        return _unnamed(place_id)
    found = _all().get(place_id)
    return found and found[1]


def _unnamed(place_id):
    """Most mapped faults have no name. "line:123" is the one drawn as line 123."""
    lines = json.loads(gzip.decompress(packed("faults")))["lines"]
    number = place_id[5:]
    if not (number.isascii() and number.isdigit() and int(number) < len(lines)):
        return None
    flat = lines[int(number)]
    points = np.cumsum(np.array(flat).reshape(-1, 2), axis=0) / 1000
    lon, lat = points[len(points) // 2]
    cities = [p for _, p in _all().values() if p["kind"] == "city"]
    d = distance_km(lat, lon, np.array([c["lat"] for c in cities]), np.array([c["lon"] for c in cities]))
    near = cities[int(d.argmin())]
    return {"id": place_id, "kind": "fault", "name": "Unnamed fault",
            "detail": f"{d.min():.0f} km from {near['name']}, {near['detail']}",
            "lat": round(float(lat), 3), "lon": round(float(lon), 3), "lines": [int(number)]}


def on_line(number):
    """Faults that include this drawn line, the shortest section first."""
    found = [p for _, p in _all().values() if number in p.get("lines", ())]
    found = found[::-1] or [p for p in [get(f"line:{number}")] if p]
    return [{k: v for k, v in p.items() if k != "lines"} for p in found]


def search(query, limit=12):
    """Best matches: names that start with the query, then any that contain every word."""
    words = fold(query).replace(",", " ").split()
    if not words:
        return []
    ranked = ([], [], [])
    for text, place in _all().values():
        if all(w in text for w in words):
            names = text.split("|")
            rank = 0 if names[0].startswith(" ".join(words)) else 1 if words[0] in names[0] else 2
            ranked[rank].append(place)
    # Cities come first in the list, so leave room for faults of the same rank.
    out = []
    for places in ranked:
        cities = [p for p in places if p["kind"] == "city"]
        faults = [p for p in places if p["kind"] == "fault"]
        room = limit - len(out)
        keep = min(len(faults), max(room // 2, room - len(cities)))
        out += cities[:room - keep] + faults[:keep]
    return [{k: v for k, v in p.items() if k != "lines"} for p in out]
