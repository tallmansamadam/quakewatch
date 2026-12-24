"""Rebuild quakewatch/japan.json.gz, the areas Japan's earthquake warnings are given for.

    python tools/build_japan.py 20240520_AreaForecastLocalE_GIS.zip

The file is on https://www.data.jma.go.jp/developer/gis.html (Japan Meteorological
Agency, Public Data License 1.0).
"""
import gzip
import json
import struct
import sys
import zipfile
from pathlib import Path

import numpy as np

import build_places

OUT = Path(__file__).parents[1] / "quakewatch" / "japan.json.gz"
SMALLEST = 0.0005            # square degrees; smaller islands are left out


def shapes(data):
    at = 100
    while at < len(data):
        size = struct.unpack(">i", data[at + 4:at + 8])[0] * 2
        body = data[at + 8:at + 8 + size]
        at += 8 + size
        if struct.unpack("<i", body[:4])[0] == 0:
            yield []
            continue
        parts, points = struct.unpack("<2i", body[36:44])
        starts = [*struct.unpack(f"<{parts}i", body[44:44 + 4 * parts]), points]
        xy = np.frombuffer(body, "<f8", points * 2, 44 + 4 * parts).reshape(-1, 2)
        yield [xy[a:b] for a, b in zip(starts, starts[1:])]


def table(data):
    rows, start, size = struct.unpack("<IHH", data[4:12])
    fields, at = [], 32
    while data[at] != 13:
        fields.append((data[at:at + 11].split(b"\0")[0].decode(), data[at + 16]))
        at += 32
    for i in range(rows):
        row, at, out = data[start + i * size:start + (i + 1) * size], 1, {}
        for name, width in fields:
            out[name] = row[at:at + width].decode("utf-8", "replace").strip()
            at += width
        yield out


def area(p):
    x, y = p.T
    return abs(np.dot(x[:-1], y[1:]) - np.dot(x[1:], y[:-1])) / 2


def main(path):
    z = zipfile.ZipFile(path)
    data = {n[-4:].lower(): z.read(n) for n in z.namelist() if n[-4:].lower() in (".shp", ".dbf")}
    found = {}
    for row, rings in zip(table(data[".dbf"]), shapes(data[".shp"])):
        if not row["name"]:
            continue
        rings = sorted(rings, key=area, reverse=True)
        keep = [r for i, r in enumerate(rings) if i == 0 or area(r) > SMALLEST]
        found.setdefault(row["name"], []).extend(
            build_places.simplify(r).round(3).tolist() for r in keep)
    body = json.dumps(found, ensure_ascii=False, separators=(",", ":")).encode()
    OUT.write_bytes(gzip.compress(body, 9, mtime=0))
    print(len(found), "areas,", OUT.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main(sys.argv[1])
