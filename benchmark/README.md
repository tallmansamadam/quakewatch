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
means no place shaken at intensity VI or more (strong) was still waiting for
its S wave when the alert went out.

Cases with fewer than 8 stations with recordings are left out as untestable.

## Scorecard, version 0.2

### 2015–2026: 199 testable earthquakes, 44 quiet periods, 35 distant giants

| True size | Tested | Found | Alerted | Average size error | Typical detection time |
|---|---|---|---|---|---|
| M4.5–5.0 | 122 | 116 | 69 | −0.24 | 17 s |
| M5.0–5.5 | 29 | 29 | 25 | −0.11 | 15 s |
| M5.5–6.0 | 14 | 14 | 13 | −0.10 | 13 s |
| M6.0–6.5 | 21 | 21 | 21 | −0.14 | 19 s |
| M6.5+ | 13 | 12 | 12 | **−0.69** | 15 s |

False alerts: 0 during earthquakes, 0 in 11 hours of quiet, 1 from 35 distant
giants (an M7.8 near Japan, read in New Zealand as a local M5.3).

**Too late:** in 23 of the 33 M6+ quakes that raised an alert, every strongly
shaken place had already been reached by the S wave.

### Fresh check, 2008–2014: 80 testable earthquakes

None of these earthquakes were looked at while the detector was being fixed.
Older recordings are sparser, so 110 of 190 sampled quakes were untestable.

| True size | Tested | Found | Alerted | Average size error |
|---|---|---|---|---|
| M4.5–5.0 | 58 | 52 | 18 | −0.51 |
| M5.0–6.0 | 12 | 12 | 12 | −0.25 |
| M6.0+ | 10 | 9 | 9 | −0.53 |

False alerts: 1 during earthquakes (see below), 0 in 4.5 hours of quiet, 0 from
16 distant giants. Too late: 8 of the 9 alerted M6+ quakes.

### What changed from version 0.1

Both versions were run on the same cases.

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

1. **Too slow near the epicentre.** Detection takes about 13–21 s, so strong
   shaking has usually arrived before the alert. This is the main obstacle to
   saving lives, and the next thing to work on.
2. **Great earthquakes read low.** M6.5+ averages 0.7 too small; New Zealand's
   M7.8 read as 6.5.
3. **Phantom events from late waves.** In Italy in 2013, a real M4.9 was found,
   and 43 s later its late waves at four stations 145 km away were declared a
   second M4.8 quake.
4. **One distant giant got through** (see above).
5. **Missed in a big aftershock sequence:** New Zealand's M6.5 thirty minutes
   after the 2016 M7.8.
6. **Thresholds were tuned on the 2015–2026 cases.** The 2008–2014 set is the
   fairer guide, and it is small.
