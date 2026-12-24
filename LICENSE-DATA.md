# Data in this package

The program is under the MIT licence in `LICENSE`. These three files are not:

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
- `quakewatch/japan.json.gz` was made by editing the Japan Meteorological Agency's map of
  earthquake forecast areas (気象庁「地震情報／細分区域」,
  https://www.data.jma.go.jp/developer/gis.html), under Japan's
  [Public Data License 1.0](https://www.digital.go.jp/resources/open_data/public_data_license_v1.0).
  Changes: outlines simplified to about 300 m, and the smallest islands left out.

`tools/build_places.py` rebuilds the first two and `tools/build_japan.py` the third.

## Live data

Nothing from these services is included here. The program connects to them directly:

- Taiwan: 資料來源：ExpTech Studio TREM（exptech.dev）・非商業使用・非官方資訊，以中央氣象署發布為準.
  [Non-commercial use only](https://exptech.dev/docs/api/start/license/).
- Japan: warnings issued by the Japan Meteorological Agency (気象庁), relayed by the
  [Wolfx Project](https://wolfx.jp/legal/terms).
