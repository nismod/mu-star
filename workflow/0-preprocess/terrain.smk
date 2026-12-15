"""
Preprocess terrain data prior to analysis.
"""


rule preprocess_lidar_dem:
    """
    Copy the 2021 national 1 m DEM (MNT_2021) to a compressed Cloud Optimized
    GeoTIFF with internal overviews, so coarser reads are fast.

    Test with:
    snakemake -c1 data/processed/terrain/lidar-dem-2021-1m.tif
    """
    input:
        "{data}/incoming/Natural/DEM/MNT_2021.tif",
    output:
        "{data}/processed/terrain/lidar-dem-2021-1m.tif",
    shell:
        "python -m water.preprocess dem {input:q} {output:q}"
