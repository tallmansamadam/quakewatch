"""Rebuild quakewatch/faults.json.gz and quakewatch/cities.json.gz.

    python tools/build_places.py FOLDER

FOLDER must hold these downloads:
  gem_active_faults_harmonized.geojson  github.com/GEMScienceTools/gem-global-active-faults (CC BY-SA 4.0)
  cities15000.zip, countryInfo.txt, admin1CodesASCII.txt  download.geonames.org/export/dump (CC BY 4.0)
"""
import collections
import gzip
import json
import re
import sys
import zipfile
from pathlib import Path

import numpy as np

OUT = Path(__file__).parents[1] / "quakewatch"
TOLERANCE = 0.003            # degrees, about 300 m
SECTION_GAP_KM = 150         # same name but further apart: different faults


def simplify(p):
    """Douglas-Peucker."""
    keep = np.zeros(len(p), bool)
    keep[[0, -1]] = True
    todo = [(0, len(p) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        d, q = p[b] - p[a], p[a + 1:b] - p[a]
        n = np.hypot(*d)
        off = np.abs(d[0] * q[:, 1] - d[1] * q[:, 0]) / n if n else np.hypot(*q.T)
        i = int(off.argmax())
        if off[i] > TOLERANCE:
            keep[a + 1 + i] = True
            todo += [(a, a + 1 + i), (a + 1 + i, b)]
    return p[keep]


def clean(name):
    name = re.sub(r"\s+(2011 CFM|CFM|rev|alt\.? ?\d|\d{4}.*)$", "", str(name or "").strip())
    name = re.sub(r"\s+(2011 CFM|rev)$", "", name)
    name = name.title() if name.isupper() and len(name) > 5 else name
    # Skip bare codes such as "UCF_2" or "123".
    return name if re.search(r"[^\W\d_]{3}", name) else ""


def km(a, b):
    a, b = np.radians(a), np.radians(b)
    h = (np.sin((b[..., 1] - a[..., 1]) / 2) ** 2
         + np.cos(a[..., 1]) * np.cos(b[..., 1]) * np.sin((b[..., 0] - a[..., 0]) / 2) ** 2)
    return 12742 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))


def first_number(text):
    m = re.match(r"\(?([\d.]+)", str(text or ""))
    return float(m[1]) if m else None


def groups(lines, members):
    """Split same-named lines into clusters that lie near each other."""
    left, out = list(members), []
    while left:
        group, grew = [left.pop()], True
        while grew:
            grew = False
            pts = np.concatenate([lines[i] for i in group])
            for i in list(left):
                if km(pts[:, None], lines[i][[0, -1]][None]).min() < SECTION_GAP_KM:
                    group.append(i)
                    left.remove(i)
                    grew = True
        out.append(sorted(group))
    return out


def main(folder):
    folder = Path(folder)
    countries = {f[0]: f[4] for f in (r.split("\t") for r in (folder / "countryInfo.txt")
                 .read_text("utf-8").splitlines() if r[:1] != "#")}
    regions = {f[0]: f[1] for f in (r.split("\t") for r in (folder / "admin1CodesASCII.txt")
               .read_text("utf-8").splitlines())}
    cities = []
    raw = zipfile.ZipFile(folder / "cities15000.zip").read("cities15000.txt").decode("utf-8")
    for f in (r.split("\t") for r in raw.splitlines()):
        if f[7] in ("PPLX", "PPLH", "PPLQ", "PPLW"):      # districts, abandoned places
            continue
        region = regions.get(f"{f[8]}.{f[10]}", "")
        where = ", ".join(x for x in (region if region not in (f[2], countries.get(f[8])) else "",
                                      countries.get(f[8], f[8])) if x)
        cities.append([int(f[0]), f[1], f[2] if f[2] != f[1] else "", where,
                       round(float(f[4]), 3), round(float(f[5]), 3), int(f[14])])
    cities.sort(key=lambda c: -c[6])
    big = [c for c in cities if c[6] >= 50_000]
    big_xy = np.array([[c[5], c[4]] for c in big])

    features = json.loads((folder / "gem_active_faults_harmonized.geojson")
                          .read_text("utf-8"))["features"]
    lines, info, by_name, by_base = [], [], collections.defaultdict(list), collections.defaultdict(list)
    for f in features:
        p = f["properties"]
        i, name = len(lines), clean(p.get("name"))
        lines.append(simplify(np.array(f["geometry"]["coordinates"], float)[:, :2]))
        info.append([str(p.get("slip_type") or "").replace("_", " "),
                     first_number(p.get("net_slip_rate"))])
        if name:
            by_name[name].append(i)
            by_base[re.split(r"\s*\(", name)[0]].append(i)
    names = {}
    for table in (by_base, by_name):
        for name, members in table.items():
            for g in groups(lines, members):
                names.setdefault((tuple(g)), name)
    faults = []
    for members, name in names.items():
        pts = np.concatenate([lines[i] for i in members])
        middle = pts[km(pts, pts.mean(0)).argmin()]       # a point on the fault itself
        d = km(big_xy, middle)
        j = int(d.argmin())
        near = f"near {big[j][1]}, {big[j][3].split(', ')[-1]}" if d[j] < 400 else "remote"
        size = sum(float(km(lines[i][1:], lines[i][:-1]).sum()) for i in members)
        faults.append([name, near, round(middle[1], 3), round(middle[0], 3), round(size), list(members)])
    faults.sort(key=lambda f: -f[4])

    def deltas(p):
        q = np.round(p * 1000).astype(int)
        return [*q[0].tolist(), *np.diff(q, axis=0).ravel().tolist()]

    for name, data in (("faults", {"lines": [deltas(p) for p in lines], "info": info, "faults": faults}),
                       ("cities", cities)):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        (OUT / f"{name}.json.gz").write_bytes(gzip.compress(body, 9, mtime=0))
        print(name, len(data) if name == "cities" else (len(lines), len(faults)),
              len(body) // 1024, "KB,", (OUT / f"{name}.json.gz").stat().st_size // 1024, "KB packed")


if __name__ == "__main__":
    main(sys.argv[1])
