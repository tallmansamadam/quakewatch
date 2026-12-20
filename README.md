# QuakeWatch

An open-source earthquake early-warning detector. It listens to public
seismometers in real time, spots the fast, weak P wave near the epicentre, and
warns you before the slower, damaging S wave arrives.

> **Experimental. Do not rely on it for safety.** It can miss earthquakes, warn
> late, or warn for nothing. Use your official public warning service, and if
> you feel shaking, protect yourself at once.

![Map of the 2019 M7.1 Ridgecrest earthquake replay, with a 31-second countdown for Los Angeles](docs/replay-m7.1-ridgecrest.jpg)

*Replay of the real 2019 M7.1 Ridgecrest recordings. The yellow ring is the P
wave, the red ring the stronger S wave, and yellow dots are stations that have
triggered. Los Angeles has 31 seconds left.*

![Map of 62 live seismometers across Southern California](docs/live-stations.jpg)

*The live station network on 2026-12-20. A lone yellow dot is local noise; at
least four stations must agree before anything is declared.*

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

## Install

Needs Python 3.11 or newer.

    python -m venv .venv
    .venv\Scripts\activate          # macOS and Linux: source .venv/bin/activate
    pip install -e .[dev]

## Use

| Command | What it does |
|---|---|
| `quakewatch demo --dashboard` | Simulated earthquake, no data feed needed |
| `quakewatch replay ci38457511 --dashboard` | The 2019 M7.1 Ridgecrest earthquake from its real recordings |
| `quakewatch live` | Watches real stations now |
| `quakewatch scan 2019-07-05T00:00:00 --minutes 30` | Checks past data for misses and false alarms |

The dashboard is at http://127.0.0.1:8765. Press **Turn on alarm sound** there,
because browsers block sound until you click. To set your own location, copy
`config.example.toml` to `config.toml` and add `-c config.toml` before the
command, for example `quakewatch -c config.toml live`.

Live mode needs an area whose stations are on the EarthScope public feed. The
dashboard shows how many are live; fewer than about 15 will work poorly.

## How it works

1. **Pick.** Each channel is filtered and its short-term energy compared with
   its long-term energy (STA/LTA). A sudden sustained jump is a P wave.
2. **Associate and locate.** When at least four stations fit one origin, a grid
   search finds it. Nearby stations that stayed quiet count against it.
3. **Size.** Peak displacement in the first 4 seconds of P wave gives magnitude
   (Kuyuk & Allen, 2013).
4. **Filter.** Waves from far-off great earthquakes are slow. Events whose wave
   period is too long for their size are marked distant and never alert.
5. **Warn.** Shaking at your location is predicted (Allen, Wald & Worden, 2012)
   and an alert is raised if it passes your limits.

## Measured results

Replays of real recordings from the EarthScope archive, with a 5-second data
delay added. Warning is for Los Angeles.

| Earthquake | Detected after | Magnitude found | Location error | Warning |
|---|---|---|---|---|
| M7.1 Ridgecrest, 2019-07-06 | 18 s | 6.1 | 3 km | 35 s |
| M6.4 Ridgecrest, 2019-07-04 | 17 s | 6.1 | 3 km | 36 s |
| M5.5 Little Lake, 2019-07-06 | 24 s | 5.8 | 1 km | 21 s |
| M5.4 Searles Valley, 2019-07-05 | 15 s | 5.6 | 3 km | below alert limit |
| M5.4 Rio Dell, 2023-01-01 | 28 s | 5.3 | 10 km | too far away to alert |

False-alarm scans around Los Angeles: no alerts in 2 ordinary hours, in 30
minutes containing waves from the M8.0 Peru earthquake, or in 30 minutes of the
Ridgecrest aftershocks, where all three M2.5+ earthquakes were found.

This is a small sample, and thresholds were adjusted on some of these same
recordings. Treat it as a sanity check, not a validation.

## Limits

- **No warning close to the epicentre.** Detection took 15 to 28 seconds in these
  tests, and S waves cover roughly 50 to 95 km in that time. Places inside that
  radius shake first.
- **Great earthquakes are undersized.** Four seconds of P wave cannot show how
  long a rupture will grow, and it is treated as a point. The M7.1 read as 6.1.
- **Public data is slow.** Live delay was 4 to 5 seconds when measured. Official
  systems use faster direct links and denser networks.
- **Depth is fixed at 8 km.** Deep subduction earthquakes will be misplaced.
- **The distant-earthquake filter** was set using one distant event.
- **Nothing watches the watcher.** If your computer sleeps or goes offline there
  is no alert.

## Development

Run `pytest`. The code is small: `picker.py` (one channel), `engine.py` (events
and alerts), `physics.py` (formulas), `seedlink.py` and `fdsn.py` (data),
`replay.py` and `simulate.py` (testing), `server.py` and `dashboard.html`.

Before proposing a threshold change, run `replay` and `scan` on several
earthquakes and include the results.

## Credits

Data: EarthScope, the Southern California Seismic Network and other contributing
networks, and the USGS catalogue. Networks ask to be cited in published work.
Map: OpenStreetMap contributors. Decoding: ObsPy. Code licence: MIT.
