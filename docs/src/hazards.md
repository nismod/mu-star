# Hazards

## Flood

### JBA return-period maps

JBA's 2026 delivery contains undefended fluvial (`FLRF`), pluvial (`FLSW`) and
coastal (`STSU`) flood depths in metres, with five climate cases for each
subperil. All three products have a spatial resolution of 1 arc-second
(approximately 30 m).

#### Preparation

The preparation script reads the depth GeoTIFFs and combines them into Zarr
formatted datacubes. Place the delivery in `data/incoming/Hazards/JBA Flood
Hazard`, then prepare each store with:

```sh
snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-fluvial/source-jba.zarr
snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-pluvial/source-jba.zarr
snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-coastal/source-jba.zarr
```

#### Store contents

Each GeoZarr v3 store contains `inundation_depth` (`float32`, units `m`), with
dimensions `(GWL, return_period, y, x)` inland and
`(SLR, return_period, y, x)` at the coast. All stores contain return periods of
20, 50, 100, 200, 500 and 1,500 years. Numeric climate coordinates are:

| Coordinate | Values | Unit |
| --- | --- | --- |
| `GWL` | 0.75, 2, 3, 4, 5 | degrees Celsius above pre-industrial temperature |
| `SLR` | 0, 10, 20, 40, 80 | centimetres of additional global mean sea level rise |

The default crop covers Mauritius, Rodrigues and nearby coastal waters. Bounds
are snapped outward to pixel edges using the first TIFF for each subperil;
subsequent TIFFs are selected within those bounds. Source NoData is masked to
NaN, and pixels are retained without resampling.

### SWIO RAFI return-period maps

The South West Indian Ocean Risk Assessment and Financing Initiative (SWIO
RAFI) provides [Mauritius flood hazard maps](https://datacatalog.worldbank.org/search/dataset/0038588/Mauritius-flood-hazard).
This workflow uses the non-tropical cyclone (NTC) rainfall flooding rasters
(`mus_ntc_f_*.tif`), classified as pluvial flooding, at a spatial resolution of
30 arc-seconds (approximately 1 km). The download is labelled
`swio-rafi-extratropical` in the input directory.

The [2017 SWIO RAFI summary report](https://www.gfdrr.org/sites/default/files/publication/116342-WP-PUBLIC-52p-SWIO-RAFI-Summary-Report-2017-Publish-Version.pdf#page=21)
(PDF pages 21–22; printed pages 7–8) describes rainfall modelling based on
Tropical Rainfall Measuring Mission (TRMM) data. Rainfall associated with
tropical cyclones within 500 km of their tracks was excluded to construct an
NTC rainfall catalogue covering 10,000 simulated years.

#### Preparation

Download and prepare the store with:

```sh
snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-pluvial/source-swio_rafi.zarr
```

#### Store contents

The GeoZarr store contains `inundation_depth` (units `m`), with dimensions
`(scenario, return_period, y, x)`. It contains return periods of 25, 50, 100,
250, 500 and 1,000 years, with a single scenario:

| Coordinate | Values | Meaning |
| --- | --- | --- |
| `scenario` | `baseline` | Baseline hazard; no future climate cases |

Preparation assumes the source depths are centimetres and divides by 100 to
store metres; this unit assumption is inferred from the data rather than
confirmed by source metadata.
