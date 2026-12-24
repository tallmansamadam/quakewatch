# Data in this package

The program is under the MIT licence in `LICENSE`. These two files are not:

- `quakewatch/faults.json.gz` comes from the
  [GEM Global Active Faults Database](https://github.com/GEMScienceTools/gem-global-active-faults)
  (Styron and Pagani, 2020), under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), and so is this version.
  Changes: lines simplified to about 300 m, names tidied, same-named sections grouped.
  It leaves out some regions, and many faults are unknown or unmapped. No line on the
  map does not mean no risk.
- `quakewatch/cities.json.gz` comes from [GeoNames](https://www.geonames.org), under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changes: only places with
  about 15,000 people or more, and only a few fields.

`tools/build_places.py` rebuilds both.
