# Water

## Processed water data

`snakemake --cores 1 preprocess_water` cleans every incoming water source into
`data/processed`, following the [data layout](https://github.com/nismod/mu-star/blob/development/CONTRIBUTING.md#data-layout).
Later water rules read only these files.

| Processed file | Contents | Incoming source |
|---|---|---|
| `asset/water/potable/reservoirs.geoparquet` | Reservoirs with `capacity_m3`, `max_surface_area_km2` and purposes | Reservoirs and Dams register |
| `asset/water/potable/treatment-plants.geoparquet` | Water treatment plants with `capacity_m3_per_day` and the zones served | Water Treatment Plant layer |
| `asset/water/waste/treatment-plants.geoparquet` | Wastewater treatment plants with capacity and discharge | Wastewater Treatment Plant layer |
| `terrain/lidar-dem-2021-1m.tif` | 1 m LiDAR DEM as a Cloud Optimized GeoTIFF | `Natural/DEM/MNT_2021.tif` |
| `water/basins.geoparquet` | The 25 lettered river basins, `basin_id` and `area_km2` | `processed_basins/aggregated_basins.gpkg` |
| `water/hydrology/hdb-gauges.geoparquet` | Gauge points, `station_id` and `reported_catchment_area_km2` | HDB gauge positions |
| `water/hydrology/hdb-monthly-flows.parquet` | Monthly `volume_m3` and flow statistics by `station_id`, without repeats across books | Hydrology Data Book consolidated flows |
| `water/hydrology/grdc-monthly-flows.parquet` | Monthly `volume_m3` by `grdc_station_id`, complete months only | GRDC daily discharge |
| `water/hydrology/grdc-stations.geoparquet` | GRDC station points, `station_id` and `reported_catchment_area_km2` | GRDC daily file headers |
| `water/hydrology/ghcn-monthly-climate.parquet` | Monthly station rainfall (complete months) and mean daily maximum and minimum temperature | NOAA GHCN daily records |
| `water/hydrology/ghcn-stations.geoparquet` | GHCN station points and elevations | NOAA GHCN station list |
| `water/hydrology/swio-runoff-monthly.nc` | Monthly surface and subsurface runoff depth (mm) on the SWIO grid | Tang et al. SWIO archive |
| `water/hydrology/swio-climate-monthly.nc` | Monthly rainfall (mm, two methods) and mean 2 m air temperature on the SWIO grid | Tang et al. SWIO archive |
| `water/supply/supply-zone-production-monthly.parquet` | Monthly surface and borehole production (m³) by `supply_zone` | Water Statistics Digest 2024, Table 40 |
| `water/supply/reservoir-levels-monthly.parquet` | Monthly mean, minimum and maximum level (% of capacity) by reservoir | Water Statistics Digest 2024, Table 39 |
| `water/supply/water-use-by-source-annual.parquet` | Annual use (Mm³) by sector (domestic, industrial, agricultural, hydropower) and source (river offtakes, reservoirs, groundwater, treated wastewater) | Water Statistics Digest 2024, Table 33 |
| `land/esa-worldcover-2021-10m.tif` | ESA WorldCover 2021 land cover at 10 m, Cloud Optimized GeoTIFF with ESA class codes (10 tree cover, 20 shrubland, 30 grassland, 40 cropland, 50 built-up, 60 bare, 80 permanent water, 90 herbaceous wetland, 95 mangroves). `Natural/LULC/MergedMU2024.shp` is the same data vectorised with its class labels permuted, so it is not used. | `Natural/Ecosystem Classification/ESA WorldCover 2021 clip(2).tiff` |

## Catchment inflow method

Inflows for all 25 basins and the Port Louis pilot use SWIO runoff from the
Tang et al. ERA5-driven WRF grid. Its seasonal cycle does not match
observations over Mauritius (see [SWIO diagnostics](#swio-diagnostics)).
It is used anyway because it is the only long, consistent, island-wide
series: 1991–2024 at about 1 km, where rainfall and flow records are sparse
and broken. This makes it suitable for testing the water resources model. It
is not a reliable estimate of when water is available. Preprocessing sums the
three-hourly runoff samples to monthly depths for each grid cell. Analysis then
weights each cell by its overlap with the drainage area. The
[WRF v4.2.1 CLM driver](https://github.com/wrf-model/WRF/blob/v4.2.1/phys/module_sf_clm.F)
stores runoff depth from a single surface step. Divide by the archive's
6-second WRF step, assuming the surface scheme runs every step, and treat
each sample as the mean rate for the three-hour output interval. Convert
the resulting depths to cubic metres and sum complete months. For the pilot,
split each source basin's volume between the modeled reservoir catchment and
the residual river catchment by drainage area. This conserves total basin
inflow and avoids counting Bagatelle's tributaries twice.

Compare the resulting monthly volumes with HDB and GRDC over each station's
available overlap. Integrate SWIO runoff over each station's own drainage
area, then report volume bias and monthly correlation. Use gauge codes and
coordinates to crosswalk the two sources. Flag documented upstream
reservoirs, transfers and abstractions when selecting a donor or interpreting
comparisons.

### Gauge drainage areas

`snakemake --cores 1 data/results/water/hydrology/gauge-catchments-hdb.geoparquet`
delineates the area upstream of each HDB gauge with a reported catchment area.
`gauge-catchments-grdc.geoparquet` does the same from the GRDC stations' own
coordinates, as an independent check of gauge location.
The processed copy of the 2021 national 1 m LiDAR DEM
(`terrain/lidar-dem-2021-1m.tif`) is averaged to 20 m. A priority
flood from the coast then routes every land cell to the sea through the lower
neighbour that first reached it, so pits and flats drain without a separate
filling step. Recorded gauge coordinates rarely fall on the DEM channel.
Within 250 m of the gauge, each gauge snaps to the nearest cell whose upstream
area is within 10% of the best match to its reported area. Each polygon
includes the areas of gauges nested upstream.

The output records reported and delineated areas, their ratio, the snap
distance, and the next gauge downstream.
`snakemake --cores 1 data/results/water/hydrology/gauge-review` writes a map,
an area scatter plot and `gauge-review.md`, listing each gauge that needs review
with its issues. Of 28 gauges, 21 agree within 20% of the reported area. B01,
G09, J01, J04 and W03 differ by more than 40%, and A03 and E01 by 25–33%.
Delineating G09 from the GRDC coordinates gives the same area, so its location
is not the cause. Canals or transfers may change its contributing area. Near
W04 and W05 the DEM has two parallel channels, each draining about 18.5 km².
The nearest-point rule places the gauges on different channels. The GRDC
coordinates for W05 lie 815 m away, below a confluence, and give twice the
reported area, so the HDB location fits better. Review these gauges before
using them for validation or donors.

### SWIO diagnostics

`snakemake --cores 1 data/results/water/diagnostics/swio` compares SWIO with
independent observations and writes figures and `swio-diagnostics.md`.

- **Conversion.** Rainfall scaled up from SWIO's 6-second samples matches the
  exact accumulated totals: 1.04 times, monthly correlation 0.998. This
  supports the single-step sampling assumption used for runoff. SWIO runoff
  follows SWIO rainfall month to month (correlation 0.93).
- **Time axis.** SWIO 2 m temperature follows the observed seasons at the
  Vacoas and Plaisance GHCN stations, warmest in January against February
  observed (monthly correlation 0.90–0.94). The timestamps are therefore not
  shifted.
- **Rainfall.** SWIO's rainfall seasonality is reversed over Mauritius. Over
  its full 1991–2024 record, SWIO near the Vacoas and Plaisance stations is
  wettest in July–October, with a median peak in August. It is driest in
  March–April. Observed rainfall since the 1950s–60s peaks in February–March
  and is lowest in October. Over the months both records cover, SWIO's
  annual rainfall is about 55% higher than observed (2,935–3,018 mm against
  1,886–1,991 mm).
- **Streamflow.** SWIO runoff's seasonal cycle is negatively correlated with
  observed flow at 16 of 17 gauges whose drainage areas match. Observed flows
  peak in February–April and are lowest in October–December.

- **Interannual variability.** The mismatch is not caused by a few unusual
  years or the short overlap. The interquartile ranges of SWIO and observed
  monthly rainfall barely overlap in February–March and August–October. At
  16 of 17 HDB gauges, observed flow peaks in January–April in most years
  (ZA01 in half of them), while
  SWIO runoff peaks then in at most 5 of 7–11 years. Each year's 12-month
  cycle is correlated separately; the median is negative at 11 of 17 HDB
  gauges. SWIO does capture some individual events, such as the very wet
  January 2018 at both stations. Monthly rainfall anomalies, with each
  series' own seasonal cycle removed, correlate at 0.18 (Plaisance) and 0.50
  (Vacoas). Flow anomalies correlate at only -0.02 to 0.31, and annual flow
  totals at -0.49 to 0.73.

Results that depend on the timing of inflows, such as the month of lowest
runoff or seasonal Pastor VMF targets, carry this seasonal error. The
archive's daily `T2M_MAX` is constant in time and should not be used.

### Island-wide inputs

`snakemake --cores 1 data/results/water/inflows/basin-runoff-monthly.parquet`
writes three tables to `data/results/water/inflows/`:

| Results file | Contents |
|---|---|
| `basin-runoff-monthly.parquet` | Monthly SWIO surface, subsurface and total runoff volume (m³) for each of the 25 basins, January 1991 to December 2024 |
| `basin-environmental-flow.parquet` | Pastor VMF target (m³/day) by basin and calendar month, with the mean flow, flow regime and fraction, from complete years 1991–2024 |
| `reservoir-storage-observed-monthly.parquet` | Monthly mean, minimum and maximum storage (m³) and basin for the seven Digest reservoirs |

Surface runoff (`SFROFF`) makes up almost all SWIO runoff over Mauritius.
Subsurface runoff is less than 1% of the total. Reservoirs are assigned to
basins by location, because the register's basin field is sometimes
ambiguous. For example, Midlands is recorded as "A or Z" but lies in basin E,
and Mare aux Vacoas as "S/J" but lies in J. The pilot's basins A, E and W
reproduce these totals exactly.

A representative unregulated gauge can provide a direct inflow series if
needed. For an ungauged site requiring an observational estimate, select a
donor with similar rainfall regime, elevation and catchment response. Scale
its observed volume by the ratio of drainage areas. Exclude river-group
totals and gauges with substantial upstream regulation from the direct and
donor methods. Naturalise regulated observations only where storage changes,
abstraction, return flows, and transfers can be accounted for in a consistent
monthly balance. Pastor VMF sets the environmental target from the inflow
climatology. It does not naturalise gauged flows.

The header-only [donor](water/inflow_donors.csv) and [outlet](water/outlet_gauges.csv)
templates can be copied to `Infrastructure/Water Demand/links/` in incoming
data. The donor row identifies the target basin, selected station and method
(`area_scaled`), with both drainage areas in km². An outlet row associates
the modeled outlet node with the station chosen for comparison. These tables
support review of choices before extending beyond the pilot.

## Port Louis pilot

Run `snakemake --cores 1 water_port_louis` from the repository root with the
project environment active. [The pilot configuration](../../config/water/port_louis.yaml)
selects November 2023–October 2024, the Port Louis zone in Basin X, and the
documented upstream supply paths. Reservoir catchment areas and the Midlands
feeder design capacity come from the [Water Resources Unit reservoir descriptions](https://publicutilities.govmu.org/Pages/Water%20Sector/WRU.aspx).

Observed storage comes from the seven reservoirs with monthly levels in the
2024 Water Statistics Digest. They are Mare aux Vacoas, La Ferme, Mare Longue,
La Nicoliere, Piton du Milieu, Midlands Dam (2015–2024) and Bagatelle Dam
(2020–2024). Storage for other reservoirs is not observed.

The workflow reads only processed data. It writes model inputs to
`data/results/water/port-louis/inputs/` and model outputs to
`data/results/water/port-louis/outputs/`. The 2024 Water Statistics
Digest supplies dated zone production and reservoir monthly mean levels.
The October 2023 means initialise reservoir storage. The storage comparison
uses the mean of model opening and closing volumes as a monthly mean proxy.

Pywr uses plant nameplate capacities as upper bounds, with no fixed share of
zone demand for individual plants. Borehole volumes supply the zone
independently. The river outlets reserve Pastor VMF targets computed from
the 1991–2024 calendar-month flow climatology. The model replays the same
year with each plant or reservoir isolated for the month of lowest combined
source runoff. Isolated reservoirs retain their contents. New local runoff
bypasses them to the downstream reach, and storage returns to service the
following month.

## Island water supply model

`snakemake --cores 1 water_island` builds, runs and reports a monthly Pywr
allocation for the whole island. It runs from February 2020 to December 2024
with SWIO inflows for all 25 basins. Settings are in
[the island configuration](../../config/water/island.yaml). Choices the data
do not settle, and proposed plant capacity revisions, are listed for review
in [Island model decisions](water/island-model-decisions.md).

The network has:

- seven reservoirs with Digest levels (Mare aux Vacoas, Mare Longue, Piton
  du Milieu, Midlands, La Nicoliere, Bagatelle, La Ferme);
- eight treatment plants;
- the La Nicoliere feeder canal, fed by Midlands and the Grand River South
  East;
- six supply zones.

Potable demand is each zone's production recorded in the Digest. Each zone
may also draw potable water from nearby basin rivers, standing in for
intakes the register does not name. Non-potable (agricultural and
industrial) demand comes from Digest Table 33. It is drawn from La
Nicoliere and La Ferme and from each zone's basin rivers. Pastor VMF targets
at every basin outlet take priority over all supply, and potable supply
over non-potable.

Inputs go to `data/results/water/island/inputs/` and model outputs to
`data/results/water/island/outputs/`. The outputs are one `monthly.parquet`
per case, `outages.csv` and `storage-validation.csv`. The report in
`data/results/water/island/report/` holds `island-water.md` and these figures:

- a system diagram;
- reservoir storage against observed levels;
- treatment plant and transfer flows against capacity;
- potable and non-potable supply to each zone by source;
- basin outlet flows against environmental flow targets;
- annual use by source against Digest Table 33;
- the outage ranking.

In the baseline, 5.5% of potable demand is unserved, mostly in North
(14.0%), where La Nicoliere WTP is at capacity in most months. Compared
with Digest Table 33 for 2021–2024, the model:

- draws 27% too little potable water from reservoirs;
- draws 27% too much from rivers;
- meets 87% of the recorded non-potable use from reservoirs;
- meets 66% of the recorded non-potable use from rivers.

Modelled storage tracks observed levels poorly (monthly correlation −0.12
to 0.47), as expected from SWIO's seasonal timing. Treat outage results as
tests of the model's structure, not estimates of risk.
