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
| `water/hydrology/swio-runoff-monthly.nc` | Monthly surface and subsurface runoff depth (mm) on the SWIO grid | Tang et al. SWIO archive |
| `water/supply/supply-zone-production-monthly.parquet` | Monthly surface and borehole production (m³) by `supply_zone` | Water Statistics Digest 2024, Table 40 |
| `water/supply/reservoir-levels-monthly.parquet` | Monthly mean, minimum and maximum level (% of capacity) by reservoir | Water Statistics Digest 2024, Table 39 |

## Catchment inflow method

The Port Louis pilot uses SWIO runoff from the Tang et al. ERA5-driven WRF grid.
The same source is proposed for all 25 basins. Preprocessing sums the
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

`snakemake --cores 1 data/results/water/hydrology/gauge-catchments.geoparquet`
delineates the area upstream of each HDB gauge with a reported catchment area.
The processed copy of the 2021 national 1 m LiDAR DEM
(`terrain/lidar-dem-2021-1m.tif`) is averaged to 20 m. A priority
flood from the coast then routes every land cell to the sea through the lower
neighbour that first reached it, so pits and flats drain without a separate
filling step. Recorded gauge coordinates rarely fall on the DEM channel.
Within 250 m of the gauge, each gauge snaps to the nearest cell whose upstream
area is within 10% of the best match to its reported area. Each polygon
includes the areas of gauges nested upstream.

The output records reported and delineated areas, their ratio, the snap
distance, and the next gauge downstream. Most gauges agree within 20% of the
reported area. B01, G09, J01, J04 and W03 differ by more than 40%, and A03 and E01
by about 25–33%. These differences may come from canals, transfers or
coordinates on the wrong channel. Review them before using the gauges for
donors. Near W04 and W05 the DEM has two parallel channels, each draining
about 18.5 km². The nearest-point rule places the gauges on different
channels, so the W05 polygon does not include W04's drainage area.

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
