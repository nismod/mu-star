"""
Preprocess/clean water data prior to analysis.

These are the only water rules that read {data}/incoming. Each writes one cleaned
dataset under {data}/processed, using the formats and naming described in
CONTRIBUTING.md ("Data layout"). Later water rules read only processed data.

Build every processed water dataset with:
snakemake -c1 preprocess_water
"""

import glob

WATER_PREPROCESSED = [
    "asset/water/potable/reservoirs.geoparquet",
    "asset/water/potable/treatment-plants.geoparquet",
    "asset/water/waste/treatment-plants.geoparquet",
    "terrain/lidar-dem-2021-1m.tif",
    "water/basins.geoparquet",
    "water/hydrology/hdb-gauges.geoparquet",
    "water/hydrology/hdb-monthly-flows.parquet",
    "water/hydrology/grdc-monthly-flows.parquet",
    "water/hydrology/grdc-stations.geoparquet",
    "water/hydrology/ghcn-monthly-climate.parquet",
    "water/hydrology/ghcn-stations.geoparquet",
    "water/hydrology/swio-runoff-monthly.nc",
    "water/hydrology/swio-climate-monthly.nc",
    "water/supply/supply-zone-production-monthly.parquet",
    "water/supply/reservoir-levels-monthly.parquet",
    "water/supply/water-use-by-source-annual.parquet",
    "land/esa-worldcover-2021-10m.tif",
]
WATER_DIGEST = "{data}/incoming/Infrastructure/Water Demand/Digest_EnergyWater_Yr24_121125.xlsx"


rule preprocess_water:
    """
    Convenience target: every processed water dataset.

    Test with:
    snakemake -c1 preprocess_water
    """
    input:
        expand("{data}/processed/{path}", data=config.get("data_root", "data"), path=WATER_PREPROCESSED),


rule preprocess_water_assets:
    """
    Water supply and wastewater asset layers with clear attribute names, an
    asset_type and an id field.

    Test with:
    snakemake -c1 data/processed/asset/water/potable/treatment-plants.geoparquet
    """
    input:
        reservoirs = "{data}/incoming/Infrastructure/Reservoirs and Dams/Reservoirs and Dams/reservoirs.gpkg",
        treatment_plants = "{data}/incoming/Infrastructure/Water Treatment Plant/wtp.gpkg",
        wastewater_plants = "{data}/incoming/Infrastructure/Wastewater Treatment Plant/wwtp.gpkg",
    output:
        reservoirs = "{data}/processed/asset/water/potable/reservoirs.geoparquet",
        treatment_plants = "{data}/processed/asset/water/potable/treatment-plants.geoparquet",
        wastewater_plants = "{data}/processed/asset/water/waste/treatment-plants.geoparquet",
    shell:
        """
        python -m water.preprocess water-assets \
            {input.reservoirs:q} {input.treatment_plants:q} {input.wastewater_plants:q} \
            {output.reservoirs:q} {output.treatment_plants:q} {output.wastewater_plants:q}
        """


rule preprocess_water_basins:
    """
    The 25 lettered river basins, one polygon each.

    Test with:
    snakemake -c1 data/processed/water/basins.geoparquet
    """
    input:
        "{data}/incoming/Natural/Catchment Areas/processed_basins/aggregated_basins.gpkg",
    output:
        "{data}/processed/water/basins.geoparquet",
    shell:
        "python -m water.preprocess basins {input:q} {output:q}"


rule preprocess_hdb_gauges:
    """
    Hydrology Data Book gauge locations with reported drainage areas.

    Test with:
    snakemake -c1 data/processed/water/hydrology/hdb-gauges.geoparquet
    """
    input:
        "{data}/incoming/Infrastructure/water_gages_HDB/gages_positions_HDB.gpkg",
    output:
        "{data}/processed/water/hydrology/hdb-gauges.geoparquet",
    shell:
        "python -m water.preprocess hdb-gauges {input:q} {output:q}"


rule preprocess_hdb_flows:
    """
    Monthly gauged flows from the consolidated Hydrology Data Book tables.

    Test with:
    snakemake -c1 data/processed/water/hydrology/hdb-monthly-flows.parquet
    """
    input:
        "{data}/incoming/Natural/Hydrology/All Hydrology Data Books (from raw to processed data)/01_Processed_Data/05_Hydrology_Consolidated_Tables/mauritius_hydrology_book__flows__monthly_all_stations_all_books.csv",
    output:
        "{data}/processed/water/hydrology/hdb-monthly-flows.parquet",
    shell:
        "python -m water.preprocess hdb-flows {input:q} {output:q}"


rule preprocess_grdc_flows:
    """
    Monthly volumes from every GRDC daily discharge file, complete months only.

    Test with:
    snakemake -c1 data/processed/water/hydrology/grdc-monthly-flows.parquet
    """
    input:
        lambda wc: sorted(glob.glob(f"{wc.data}/incoming/Natural/Hydrology/GRDC/*_Q_Day.csv")),
    output:
        "{data}/processed/water/hydrology/grdc-monthly-flows.parquet",
    shell:
        "python -m water.preprocess grdc-flows {input:q} {output:q}"


rule preprocess_grdc_stations:
    """
    GRDC station locations and reported catchment areas, from the daily file headers.

    Test with:
    snakemake -c1 data/processed/water/hydrology/grdc-stations.geoparquet
    """
    input:
        lambda wc: sorted(glob.glob(f"{wc.data}/incoming/Natural/Hydrology/GRDC/*_Q_Day.csv")),
    output:
        "{data}/processed/water/hydrology/grdc-stations.geoparquet",
    shell:
        "python -m water.preprocess grdc-stations {input:q} {output:q}"


rule preprocess_ghcn:
    """
    NOAA GHCN daily station rainfall and temperature, summarised by month, and
    the station locations.

    Test with:
    snakemake -c1 data/processed/water/hydrology/ghcn-monthly-climate.parquet
    """
    input:
        data="{data}/incoming/Hazards/Drought Indices/NOAA_GHCN/noaa_ghcn_data.csv",
        stations="{data}/incoming/Hazards/Drought Indices/NOAA_GHCN/noaa_stations_wgs84.geojson",
    output:
        monthly="{data}/processed/water/hydrology/ghcn-monthly-climate.parquet",
        stations="{data}/processed/water/hydrology/ghcn-stations.geoparquet",
    shell:
        """
        python -m water.preprocess ghcn {input.data:q} {input.stations:q} \
            {output.monthly:q} {output.stations:q}
        """


rule preprocess_swio_climate:
    """
    Monthly SWIO (Tang et al. 2023) rainfall and 2 m air temperature grids.

    Test with:
    snakemake -c1 data/processed/water/hydrology/swio-climate-monthly.nc
    """
    input:
        "{data}/incoming/Hazards/tang-2023-swio-downscaling/swio.zarr.tar",
    output:
        "{data}/processed/water/hydrology/swio-climate-monthly.nc",
    shell:
        "python -m water.preprocess swio-climate {input:q} {output:q}"


rule preprocess_swio_runoff:
    """
    Monthly SWIO (Tang et al. 2023) surface and subsurface runoff depth grids.

    Test with:
    snakemake -c1 data/processed/water/hydrology/swio-runoff-monthly.nc
    """
    input:
        "{data}/incoming/Hazards/tang-2023-swio-downscaling/swio.zarr.tar",
    output:
        "{data}/processed/water/hydrology/swio-runoff-monthly.nc",
    shell:
        "python -m water.preprocess swio-runoff {input:q} {output:q}"


rule preprocess_supply_zone_production:
    """
    Monthly potable water production by supply zone (Water Statistics Digest Table 40).

    Test with:
    snakemake -c1 data/processed/water/supply/supply-zone-production-monthly.parquet
    """
    input:
        WATER_DIGEST,
    output:
        "{data}/processed/water/supply/supply-zone-production-monthly.parquet",
    shell:
        "python -m water.preprocess supply-zone-production {input:q} {output:q}"


rule preprocess_reservoir_levels:
    """
    Monthly reservoir levels as a percentage of capacity (Water Statistics Digest Table 39).

    Test with:
    snakemake -c1 data/processed/water/supply/reservoir-levels-monthly.parquet
    """
    input:
        WATER_DIGEST,
    output:
        "{data}/processed/water/supply/reservoir-levels-monthly.parquet",
    shell:
        "python -m water.preprocess reservoir-levels {input:q} {output:q}"


rule preprocess_water_use_by_source:
    """
    Annual water use by sector (domestic, industrial, agricultural, hydropower) and
    source (river offtakes, reservoirs, groundwater, treated wastewater), Water
    Statistics Digest Table 33.

    Test with:
    snakemake -c1 data/processed/water/supply/water-use-by-source-annual.parquet
    """
    input:
        WATER_DIGEST,
    output:
        "{data}/processed/water/supply/water-use-by-source-annual.parquet",
    shell:
        "python -m water.preprocess water-use-by-source {input:q} {output:q}"


rule preprocess_land_cover:
    """
    ESA WorldCover 2021 land cover classes at 10 m, used to share agricultural water
    use between basins. Natural/LULC/MergedMU2024.shp is the same data vectorised,
    with its class labels permuted, so it is not used.

    Test with:
    snakemake -c1 data/processed/land/esa-worldcover-2021-10m.tif
    """
    input:
        "{data}/incoming/Natural/Ecosystem Classification/ESA WorldCover 2021 clip(2).tiff",
    output:
        "{data}/processed/land/esa-worldcover-2021-10m.tif",
    shell:
        "python -m water.preprocess land-cover {input:q} {output:q}"
