# Benchmark

Every result here comes from replaying real seismometer recordings through
QuakeWatch with a 5-second data delay added, as if the earthquake were happening
live. Each line of a `.jsonl` file is one case, including every miss and false
alert. Rerun with `quakewatch benchmark`; downloads are cached, and a rerun
continues where the last one stopped.

## Cases

- **Earthquakes:** a fixed random sample of M4.5+ quakes shallower than 60 km,
  plus every M6+, in 13 regions: Southern and Northern California, Nevada, Utah,
  Oklahoma, Alaska, Hawaii, Puerto Rico, Costa Rica, Chile, Italy, Greece and
  New Zealand. Each is scored with a station network within 200 km.
- **Quiet periods:** random 15-minute windows, to count false alerts.
- **Distant giants:** M7.2+ earthquakes 2,000–10,000 km away, which must not
  set off a local alert.

A quake counts as **found** if an event is declared within 15 s and 100 km of
the catalogue origin. An **alert** is raised at M4.5 or above. **Too late**
means no strongly shaken place (intensity 5.5 or more, which rounds to VI) was
still waiting for its S wave when the alert went out.

Cases with fewer than 8 stations with recordings are left out as untestable.

## Your own sensors

`local_sensors.py` scores the on-site alarm on recordings from low-cost sensors.
Results are in `local-sensors.jsonl` and explained in
[docs/local-sensors.md](../docs/local-sensors.md). Version 0.4 added these sensors
and left detection from public stations as it was in 0.3.

## Scorecard, version 0.3

Version 0.3 is about speed. Two nearby stations that both shake hard and fast can
now raise an alert, instead of always waiting for four.

Times are medians, counted from the start of the earthquake. The no-warning
radius is how far the S wave had travelled when the alert went out. Times and
radii compare the earthquakes that both versions alerted for.

| | 2015–2026 | 2008–2014 | Unseen sample |
|---|---|---|---|
| Testable earthquakes | 199 | 80 | 69 |
| Found, v0.2 → v0.3 | 192 → **195** | 73 → **75** | 64 → **66** |
| Alerted | 140 → **150** | 39 → **43** | 39 → **42** |
| M6+ alerted | 33 → **34** of 34 | 9 → 9 of 10 | none in sample |
| Alert time, M5+ | 16.9 → **14.8 s** | 17.5 → **16.9 s** | 17.2 → **14.2 s** |
| Alert time, M6+ | 19.1 → **16.8 s** | 21.2 → **18.9 s** | |
| No-warning radius, M6+ | 61 → **54 km** | 71 → **59 km** | |
| M6+ alerts in time for a strongly shaken place | 10 of 33 → **15 of 34** | 1 of 9 → **2 of 9** | |
| Located more than 20 km off | 20 → 19 | 9 → 8 | 11 → 12 |
| False alerts, earthquakes and distant giants | 1 → 1 | 1 → 1 | 0 → 0 |
| False alerts, quiet periods | 0 in 11 h | 0 in 4.75 h | 0 in 5.5 h |

How far to trust each column:

- **2015–2026** was used for tuning.
- **2008–2014** began as an untouched check. It caught two new phantom alerts in
  New Zealand, which were then fixed, so it no longer counts as untouched.
- **The unseen sample** (seed 11, leaving out quakes already used) was drawn
  after that fix and scored once, with nothing changed afterwards. It holds no
  M6+ quakes, because the first set already uses them all.

**Strong shaking is still mostly missed.** Counting only places at intensity 6.0
or more, the number of M6+ alerts that came in time did not improve: 6 before,
6 after (2015–2026).

One alert is not counted as false although the raw 2008–2014 file lists it. On
2013-08-16 at 03:08:36 UTC New Zealand's own catalogue (GeoNet) has an M4.6 that
the USGS catalogue used for scoring lacks. QuakeWatch called it M5.4.

### By size, version 0.3, 2015–2026

| True size | Tested | Found | Alerted | Average final size error | Typical alert time |
|---|---|---|---|---|---|
| M4.5–5.0 | 122 | 118 | 78 | −0.21 | 15 s |
| M5.0–5.5 | 29 | 29 | 25 | −0.11 | 14 s |
| M5.5–6.0 | 14 | 14 | 13 | −0.12 | 12 s |
| M6.0–6.5 | 21 | 21 | 21 | −0.15 | 17 s |
| M6.5+ | 13 | 13 | 13 | **−0.61** | 15 s |

### What changed in version 0.2

Versions 0.1 and 0.2 on the same cases.

| | 2015–2026, v0.1 | 2015–2026, v0.2 | 2008–2014, v0.1 | 2008–2014, v0.2 |
|---|---|---|---|---|
| Found | 177 | **192** | 73 | 73 |
| Alerted | 125 | **140** | 37 | 39 |
| M6+ alerted | 30 of 34 | **33 of 34** | 9 of 10 | 9 of 10 |
| Located more than 20 km off | 30 | **20** | 10 | 9 |
| False alerts | 3 | **1** | 0 | 1 |

- **Hawaii** went from 10 to 20 of 20 found. The locator assumed one depth and a
  30 km crust; it now tries several, and Hawaii's thin crust had been sending
  locations about 120 km astray.
- **Greece M6.8, 2018** now alerts. Noise picks had formed an event just before
  it and then absorbed the earthquake's first waves as their own S waves.
- **Chile M6.3, 2016** now alerts, after the location fix.

## Known problems, worst first

1. **Still too slow near the epicentre.** Alerts typically take 12–19 s, and about
   5 s of that is data delay. The rest is mostly waves reaching the second
   station, so the next gains need denser or local sensors and faster feeds.
2. **Great earthquakes read low, most of all at first.** In M6.5+ quakes the first
   alert averages 1.2 too small (0.9 in version 0.2), because it now goes out on
   less data. Later updates bring that to about 0.6.
3. **Phantom events from late waves.** In Italy in 2013, a real M4.9 was found,
   and 43 s later its late waves at four stations 145 km away were declared a
   second M4.8 quake.
4. **One distant giant got through:** an M7.8 near Japan was read in New Zealand
   as a local M5.3.
5. **Quiet data is limited.** No false alerts in 21 hours says little about how
   often one would come in a year.

## Files

`2015-2026.jsonl`, `2008-2014.jsonl` and `unseen.jsonl` are version 0.3. Files
starting with `v0.1.0-` or `v0.2.0-` are earlier versions on the same cases.
