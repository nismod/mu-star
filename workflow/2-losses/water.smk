"""
Gauge and reservoir drainage areas, SWIO diagnostics, basin inflows, and the
island-wide water supply model.

These rules read only {data}/processed and config, never {data}/incoming, and
write to {data}/results. See CONTRIBUTING.md ("Data layout").
"""

from pathlib import Path

import yaml

GAUGE_NETWORKS = {
    "hdb": "water/hydrology/hdb-gauges.geoparquet",
    "grdc": "water/hydrology/grdc-stations.geoparquet",
}


rule delineate_gauge_catchments:
    """
    Delineate the drainage area upstream of each gauge with a reported area, from
    the gauge network's own coordinates (Hydrology Data Book or GRDC).

    Test with:
    snakemake -c1 data/results/water/hydrology/gauge-catchments-hdb.geoparquet
    """
    input:
        dem="{data}/processed/terrain/lidar-dem-2021-1m.tif",
        gauges=lambda wc: f"{wc.data}/processed/{GAUGE_NETWORKS[wc.network]}",
        code="src/water/catchments.py",
    output:
        "{data}/results/water/hydrology/gauge-catchments-{network}.geoparquet",
    wildcard_constraints:
        network="|".join(GAUGE_NETWORKS),
    params:
        resolution_m=20,
        snap_radius_m=250,
    shell:
        """
        python -m water.catchments gauges {input.dem:q} {input.gauges:q} {output:q} \
            --resolution-m {params.resolution_m} --snap-radius-m {params.snap_radius_m}
        """


rule delineate_reservoir_catchments:
    """
    Delineate the drainage area of each reservoir with a published local
    catchment area. Each outlet is the cell draining most area on or beside the
    reservoir's water surface (land cover permanent water), so the published area
    is only a check.

    Test with:
    snakemake -c1 data/results/water/hydrology/reservoir-catchments.geoparquet
    """
    input:
        dem="{data}/processed/terrain/lidar-dem-2021-1m.tif",
        reservoirs="{data}/processed/asset/water/potable/reservoirs.geoparquet",
        land_cover="{data}/processed/land/esa-worldcover-2021-10m.tif",
        code="src/water/catchments.py",
    output:
        "{data}/results/water/hydrology/reservoir-catchments.geoparquet",
    params:
        resolution_m=20,
        max_distance_m=250,
    shell:
        """
        python -m water.catchments reservoirs {input.dem:q} {input.reservoirs:q} {input.land_cover:q} \
            {output:q} --resolution-m {params.resolution_m} --max-distance-m {params.max_distance_m}
        """


rule report_swio_diagnostics:
    """
    Check SWIO runoff and rainfall against station rainfall, temperature and
    gauged flows. Writes figures and swio-diagnostics.md.

    Test with:
    snakemake -c1 data/results/water/diagnostics/swio
    """
    input:
        swio_climate="{data}/processed/water/hydrology/swio-climate-monthly.nc",
        swio_runoff="{data}/processed/water/hydrology/swio-runoff-monthly.nc",
        basins="{data}/processed/water/basins.geoparquet",
        ghcn_monthly="{data}/processed/water/hydrology/ghcn-monthly-climate.parquet",
        ghcn_stations="{data}/processed/water/hydrology/ghcn-stations.geoparquet",
        gauge_catchments="{data}/results/water/hydrology/gauge-catchments-hdb.geoparquet",
        hdb_gauges="{data}/processed/water/hydrology/hdb-gauges.geoparquet",
        hdb_flows="{data}/processed/water/hydrology/hdb-monthly-flows.parquet",
        grdc_stations="{data}/processed/water/hydrology/grdc-stations.geoparquet",
        grdc_flows="{data}/processed/water/hydrology/grdc-monthly-flows.parquet",
        code=["src/water/diagnostics.py", "src/water/swio.py"],
    output:
        directory("{data}/results/water/diagnostics/swio"),
    params:
        # Gauges whose SWIO and observed flows are plotted month by month: one each in
        # basins A, W and E, which supply Port Louis and the North.
        gauges=["A03", "W05", "E07"],
    shell:
        """
        python -m water.diagnostics swio {output:q} --gauges {params.gauges} \
            --swio-climate {input.swio_climate:q} --swio-runoff {input.swio_runoff:q} \
            --basins {input.basins:q} --ghcn-monthly {input.ghcn_monthly:q} \
            --ghcn-stations {input.ghcn_stations:q} --gauge-catchments {input.gauge_catchments:q} \
            --hdb-gauges {input.hdb_gauges:q} --hdb-flows {input.hdb_flows:q} \
            --grdc-stations {input.grdc_stations:q} --grdc-flows {input.grdc_flows:q}
        """


rule report_gauge_review:
    """
    Map and table of delineated gauge drainage areas, with the gauges that need
    review. Writes figures, gauge-review.md and gauge-review.csv.

    Test with:
    snakemake -c1 data/results/water/hydrology/gauge-review
    """
    input:
        basins="{data}/processed/water/basins.geoparquet",
        hdb_catchments="{data}/results/water/hydrology/gauge-catchments-hdb.geoparquet",
        grdc_catchments="{data}/results/water/hydrology/gauge-catchments-grdc.geoparquet",
        hdb_gauges="{data}/processed/water/hydrology/hdb-gauges.geoparquet",
        grdc_stations="{data}/processed/water/hydrology/grdc-stations.geoparquet",
        code="src/water/diagnostics.py",
    output:
        directory("{data}/results/water/hydrology/gauge-review"),
    shell:
        """
        python -m water.diagnostics gauge-review {output:q} \
            --basins {input.basins:q} --hdb-catchments {input.hdb_catchments:q} \
            --grdc-catchments {input.grdc_catchments:q} --hdb-gauges {input.hdb_gauges:q} \
            --grdc-stations {input.grdc_stations:q}
        """


WATER_INFLOW_TABLES = [
    "basin-runoff-monthly.parquet",
    "basin-environmental-flow.parquet",
    "reservoir-storage-observed-monthly.parquet",
]


rule build_water_inflows:
    """
    Monthly SWIO runoff and Pastor VMF targets for all 25 river basins, and
    observed storage for the reservoirs with Water Statistics Digest levels.

    Test with:
    snakemake -c1 data/results/water/inflows/basin-runoff-monthly.parquet
    """
    input:
        swio_runoff="{data}/processed/water/hydrology/swio-runoff-monthly.nc",
        basins="{data}/processed/water/basins.geoparquet",
        reservoirs="{data}/processed/asset/water/potable/reservoirs.geoparquet",
        levels="{data}/processed/water/supply/reservoir-levels-monthly.parquet",
        code=["src/water/inflows.py", "src/water/swio.py"],
    output:
        expand("{{data}}/results/water/inflows/{table}", table=WATER_INFLOW_TABLES),
    params:
        output="{data}/results/water/inflows",
    shell:
        """
        python -m water.inflows {input.swio_runoff:q} {input.basins:q} {input.reservoirs:q} \
            {input.levels:q} {params.output:q}
        """


ISLAND_CONFIG = "config/water/island.yaml"
ISLAND_SETTINGS = yaml.safe_load(Path(ISLAND_CONFIG).read_text())
# Must match water.island.INPUT_TABLES.
ISLAND_INPUTS = [
    "network.json",
    "inflow-monthly.parquet",
    "environmental-flow.parquet",
    "demand-monthly.parquet",
    "storage-observed.parquet",
    "non-potable-demand-monthly.parquet",
]
# Must match water.supply_network.build (see 0-preprocess/water.smk).
ISLAND_NETWORK_TABLES = [
    "zones.geoparquet",
    "basin-zones.parquet",
    "plant-intakes.parquet",
    "plant-zones.parquet",
    "transfers.parquet",
    "non-potable-reservoirs.parquet",
]


rule water_island:
    """
    Convenience target: build, run and report the island-wide water supply model.

    Test with:
    snakemake -c1 water_island
    """
    input:
        f"{config.get('data_root', 'data')}/results/water/island/report",


rule build_island_water:
    input:
        settings=ISLAND_CONFIG,
        code=["src/water/island.py"],
        sources=[
            f"{{data}}/{path}" for name, path in ISLAND_SETTINGS["sources"].items() if name != "supply_network"
        ],
        network=[
            f"{{data}}/{ISLAND_SETTINGS['sources']['supply_network']}/{table}" for table in ISLAND_NETWORK_TABLES
        ],
    output:
        expand("{{data}}/results/water/island/inputs/{table}", table=ISLAND_INPUTS),
    params:
        inputs="{data}/results/water/island/inputs",
    shell:
        "python -m water.island build {wildcards.data:q} {params.inputs:q} {input.settings:q}"


rule run_island_water:
    input:
        tables=expand("{{data}}/results/water/island/inputs/{table}", table=ISLAND_INPUTS),
        costs="config/water/costs.csv",
        code=["src/water/island.py"],
    output:
        directory("{data}/results/water/island/outputs"),
    params:
        inputs="{data}/results/water/island/inputs",
    shell:
        "python -m water.island run {params.inputs:q} {output:q} {input.costs:q}"


rule report_island_water:
    """
    System diagram, monthly variables at each location and the outage ranking.
    Writes figures and island-water.md.
    """
    input:
        outputs="{data}/results/water/island/outputs",
        basins="{data}/processed/water/basins.geoparquet",
        water_use="{data}/processed/water/supply/water-use-by-source-annual.parquet",
        gauges="{data}/processed/water/hydrology/hdb-gauges.geoparquet",
        flows="{data}/processed/water/hydrology/hdb-monthly-flows.parquet",
        code=["src/water/island_report.py", "src/water/diagnostics.py"],
    output:
        directory("{data}/results/water/island/report"),
    params:
        inputs="{data}/results/water/island/inputs",
    shell:
        """
        python -m water.island_report {params.inputs:q} {input.outputs:q} {input.basins:q} \
            {input.water_use:q} {input.gauges:q} {input.flows:q} {output:q}
        """
