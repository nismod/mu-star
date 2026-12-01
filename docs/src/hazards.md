# Hazards

## JBA flood return-period maps

JBA's 2026 `data/incoming/Hazards/JBA Flood Hazard` contains undefended fluvial
(`FLRF`), pluvial (`FLSW`) and coastal (`STSU`) flood depths in metres. The
preparation script reads the depth GeoTIFFs, excluding overviews, sidecars and
event data. It requires all six return periods (20, 50, 100, 200, 500 and 1,500
years) for each of the five delivered climate cases.

Prepare each store with:

```sh
snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-fluvial/source-jba.zarr
snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-pluvial/source-jba.zarr
snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-coastal/source-jba.zarr
```

### Store contents

Each GeoZarr v3 store contains `inundation_depth` (`float32`, units `m`), with
dimensions `(gwl, return_period, y, x)` inland and
`(slr, return_period, y, x)` at the coast. Numeric climate coordinates are:

| Coordinate | Values | Unit |
| --- | --- | --- |
| `gwl` | 0.75, 2, 3, 4, 5 | degrees Celsius above pre-industrial temperature |
| `slr` | 0, 10, 20, 40, 80 | centimetres of additional global mean sea level rise |

The default crop covers Mauritius, Rodrigues and nearby coastal waters. Northern
islands are excluded. Bounds are limited to the coverage shared by all TIFFs for
a subperil, then snapped outward to native pixel edges. Cropped grids must
match; extra coverage is discarded without resampling or padding. To choose
other bounds, run the script directly:

```sh
python workflow/0-preprocess/flood_prepare_jba.py \
    --input-dir 'data/incoming/Hazards/JBA Flood Hazard' \
    --subperil coastal --bounds 57.2 -20.6 63.7 -19.6 \
    --output /tmp/jba-coastal.zarr
```

The JBA data uses damage workbook hazard keys `jba_fluvial`, `jba_pluvial` and
`jba_coastal`.

Add those rows to the local damage workbook's `hazard` sheet, linking them to an
existing flood-depth intensity metric with units `m` and the appropriate
vulnerability, curve and cost configuration. Preparation of the rasters does not
require the workbook and does not create damage assumptions.  See [Direct
damages](damages.md) for more information.
