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

*The live station network on 2026-12-20. A lone yellow dot is local noise; one
station is never enough to declare an earthquake.*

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
| `quakewatch drill` | Sends a simulated earthquake to a running `live`, to test your alarm |

The dashboard is at http://127.0.0.1:8765. Press **Turn on alarm sound** there,
because browsers block sound until you click, and keep the tab open.

### Choose what to watch

- **City or fault:** search for either in the side panel, or click a fault line on the
  map. For a fault, warning times are for the blue dot on it. The old place stays
  watched until the new one is ready.
- **Map:** switch fault lines, stations, earthquake waves, the past week's
  earthquakes, and roads and names on or off.
- **Alarm:** set the smallest magnitude and shaking, or switch either limit off. If
  both are on, both must be reached.

Choices are kept in `.quakewatch/settings.json` in your home folder. `live` and
`desktop` start with **Taipei**. For more settings, such as a webhook or your own
sensors, copy `config.example.toml` to `config.toml` and add `-c config.toml` before
the command, for example `quakewatch -c config.toml live`. That file then decides the
starting choices, and `demo`, `scan` and `replay` use Los Angeles without it.

Live mode needs an area whose stations are on the EarthScope public feed, which is
mostly the United States. The dashboard shows how many are live; fewer than about 15
will work poorly. **Taipei has no early warning from public stations:** in December
2026 only two nearby sent data within 12 seconds, and the rest were 45 to 75 seconds
late. The dashboard says so. Taiwan's official alerts, or your own sensor, are the
way to be warned there.

### Desktop app

    pip install -e .[desktop]
    quakewatch desktop

This opens QuakeWatch in its own window with the alarm sound already on. On an alert
the window comes to the front, even if it was minimised. **Test alarm** shows what
that looks like. Closing the window stops the detector, so minimise it to keep it
watching. A sleeping computer cannot watch.

`quakewatch-desktop` does the same without a console window, which suits a shortcut.
Add `-c` and the path of your `config.toml` to use your own location. Its log is
`.cache/quakewatch/desktop.log` in your home folder. Tested on Windows 11 only;
Linux may need extra [system packages](https://pywebview.flowrl.com/guide/installation.html).

## Your own sensors

Add low-cost sensors in your own building for an alarm that needs no internet and
does not wait for distant stations. On real recordings from such sensors, 21 of 22
that were strongly shaken would have raised an alarm, all before the strong
shaking, typically by 3 seconds. See [docs/local-sensors.md](docs/local-sensors.md)
for building one, the full results and the limits.

## How it works

1. **Pick.** Each channel is filtered and its short-term energy compared with
   its long-term energy (STA/LTA). A sudden sustained jump is a P wave.
2. **Associate and locate.** When at least four stations fit one origin, a grid
   search finds it. Two are enough if they are within 100 km of each other and
   both shake hard and fast. Nearby stations that stayed quiet count against it.
3. **Size.** Peak displacement in the first 4 seconds of P wave gives magnitude
   (Kuyuk & Allen, 2013).
4. **Filter.** Waves from far-off great earthquakes are slow. Events whose wave
   period is too long for their size are marked distant and never alert.
5. **Warn.** Shaking at your location is predicted (Allen, Wald & Worden, 2012)
   and an alert is raised if it passes your limits.

## Measured results

Version 0.3 was replayed on 348 real earthquakes in 13 regions of the US, Puerto
Rico, Chile, Costa Rica, Italy, Greece and New Zealand. It also ran through 21
hours of quiet data and 51 great earthquakes far away. The full scorecard, every
miss and the raw results are in [benchmark/](benchmark/README.md).

- **Found:** 336 of 348 earthquakes.
- **Alerted:** for 43 of 44 at M6 or more, typically 17 to 19 seconds after the
  earthquake began. That is about 2 seconds sooner than version 0.2.
- **False alerts:** 2, both from known weaknesses listed in the benchmark.
- **Often too late:** in 26 of the 43 M6+ alerts, strong shaking had already
  reached every place that would feel it.

## Limits

- **Public stations cannot warn places close to the epicentre.** Alerts typically take 12 to 19
  seconds, and S waves cover roughly 40 to 60 km in that time. Places inside
  that radius shake first, and that is usually where shaking is strongest.
- **Great earthquakes are undersized.** Four seconds of P wave cannot show how
  long a rupture will grow, and it is treated as a point. M6.5+ quakes average
  1.2 too small in the first alert and about 0.6 after later updates.
- **Public data is slow.** Live delay was 4 to 5 seconds when measured. Official
  systems use faster direct links and denser networks.
- **Depth is estimated only roughly**, from a few choices between 5 and 45 km.
- **The distant-earthquake filter** let 1 of 51 great distant earthquakes through.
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
