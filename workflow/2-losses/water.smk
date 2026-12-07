"""
Gauge drainage areas, and baseline and single-asset outage runs for the Port
Louis water pilot.

These rules read only {data}/processed and config, never {data}/incoming, and
write to {data}/results. See CONTRIBUTING.md ("Data layout").
"""

from pathlib import Path

import yaml

PORT_LOUIS_CONFIG = "config/water/port_louis.yaml"
PORT_LOUIS_SETTINGS = yaml.safe_load(Path(PORT_LOUIS_CONFIG).read_text())
# Must match water.port_louis.INPUT_TABLES.
PORT_LOUIS_INPUTS = [
    "network.json",
    "inflow-monthly.parquet",
    "environmental-flow.parquet",
    "demand-monthly.parquet",
    "storage-observed.parquet",
    "flow-validation.parquet",
]


rule delineate_gauge_catchments:
    """
    Delineate the drainage area upstream of each gauge with a reported area.

    Test with:
    snakemake -c1 data/results/water/hydrology/gauge-catchments.geoparquet
    """
    input:
        dem="{data}/processed/terrain/lidar-dem-2021-1m.tif",
        gauges="{data}/processed/water/hydrology/hdb-gauges.geoparquet",
        code="src/water/catchments.py",
    output:
        "{data}/results/water/hydrology/gauge-catchments.geoparquet",
    params:
        resolution_m=20,
        snap_radius_m=250,
    shell:
        """
        python -m water.catchments {input.dem:q} {input.gauges:q} {output:q} \
            --resolution-m {params.resolution_m} --snap-radius-m {params.snap_radius_m}
        """


rule water_port_louis:
    """
    Convenience target: build, run and summarize the Port Louis pilot.

    Test with:
    snakemake -c1 water_port_louis
    """
    input:
        f"{config.get('data_root', 'data')}/results/water/port-louis/outputs",


rule build_port_louis_water:
    input:
        settings=PORT_LOUIS_CONFIG,
        gauge_catchments="{data}/results/water/hydrology/gauge-catchments.geoparquet",
        code=["src/water/port_louis.py", "src/water/swio.py", "src/water/pilot.py"],
        sources=[f"{{data}}/processed/{path}" for path in PORT_LOUIS_SETTINGS["sources"].values()],
    output:
        expand("{{data}}/results/water/port-louis/inputs/{table}", table=PORT_LOUIS_INPUTS),
    params:
        processed="{data}/processed",
        inputs="{data}/results/water/port-louis/inputs",
    shell:
        """
        python -m water.port_louis build {params.processed:q} {params.inputs:q} {input.settings:q} \
            --gauge-catchments {input.gauge_catchments:q}
        """


rule run_port_louis_water:
    input:
        tables=expand("{{data}}/results/water/port-louis/inputs/{table}", table=PORT_LOUIS_INPUTS),
        costs="config/water/costs.csv",
        code=["src/water/port_louis.py", "src/water/pilot.py"],
    output:
        directory("{data}/results/water/port-louis/outputs"),
    params:
        inputs="{data}/results/water/port-louis/inputs",
    shell:
        "python -m water.port_louis run {params.inputs:q} {output:q} {input.costs:q}"
