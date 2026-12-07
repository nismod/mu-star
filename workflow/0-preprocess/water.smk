"""
Preprocess/clean water data prior to analysis.
"""

from pathlib import Path

import yaml


rule label_water_nodes:
    """
    Add an asset_type and node_id fields to water asset nodes.

    Test with:
    snakemake -c1 data/processed/asset/water/potable/node.gpq
    """
    input:
        res = "{data}/incoming/Infrastructure/Reservoirs and Dams/Reservoirs and Dams/reservoirs.gpkg",
        wtw = "{data}/incoming/Infrastructure/Water Treatment Plant/wtp.gpkg",
        wwtw = "{data}/incoming/Infrastructure/Wastewater Treatment Plant/wwtp.gpkg",
    output:
        res = "{data}/processed/asset/water/potable/area.gpq",
        wtw = "{data}/processed/asset/water/potable/node.gpq",
        wwtw = "{data}/processed/asset/water/waste/node.gpq",
    run:
        import geopandas as gpd
        import pandas as pd

        labels = {
            "res": "reservoir",
            "wtw": "water_treatment_works",
            "wwtw": "waste_water_treatment_works",
        }
        data = {}
        for short_code in dict(input).keys():
            df = gpd.read_file(input[short_code])
            df["asset_type"] = labels[short_code]
            df["id"] = [f"{short_code}_{i}" for i in range(len(df))]
            df.to_parquet(output[short_code])


rule delineate_gauge_catchments:
    """
    Delineate the drainage area upstream of each gauge with a reported area.

    Test with:
    snakemake -c1 data/processed/water/gauge_catchments.gpkg
    """
    input:
        dem="{data}/incoming/Natural/DEM/MNT_2021.tif",
        gauges="{data}/incoming/Infrastructure/water_gages_HDB/gages_positions_HDB.gpkg",
        code="src/water/catchments.py",
    output:
        "{data}/processed/water/gauge_catchments.gpkg",
    params:
        resolution_m=20,
        snap_radius_m=250,
    shell:
        """
        python -m water.catchments {input.dem:q} {input.gauges:q} {output:q} \
            --resolution-m {params.resolution_m} --snap-radius-m {params.snap_radius_m}
        """


PORT_LOUIS_CONFIG = "config/water/port_louis.yaml"
PORT_LOUIS_SETTINGS = yaml.safe_load(Path(PORT_LOUIS_CONFIG).read_text())
PORT_LOUIS_TABLES = [
    "network.json",
    "inflow_monthly.parquet",
    "environmental_flow.parquet",
    "demand_monthly.parquet",
    "storage_observed.parquet",
    "flow_validation.parquet",
]


rule preprocess_port_louis_water:
    input:
        settings=PORT_LOUIS_CONFIG,
        gauge_catchments="{data}/processed/water/gauge_catchments.gpkg",
        code=["src/water/port_louis.py", "src/water/swio.py", "src/water/pilot.py"],
        sources=[f"{{data}}/incoming/{path}" for path in PORT_LOUIS_SETTINGS["sources"].values()],
        grdc=lambda wc: [
            f"{wc.data}/incoming/Natural/Hydrology/GRDC/{gauge['grdc']}_Q_Day.csv"
            for gauge in PORT_LOUIS_SETTINGS["validation_gauges"].values()
            if "grdc" in gauge
        ],
    output:
        expand("{{data}}/processed/water/port-louis/{table}", table=PORT_LOUIS_TABLES),
    params:
        incoming="{data}/incoming",
        processed="{data}/processed/water/port-louis",
    shell:
        (
            "python -m water.port_louis preprocess {params.incoming:q} {params.processed:q} {input.settings:q}"
            " --gauge-catchments {input.gauge_catchments:q}"
        )
