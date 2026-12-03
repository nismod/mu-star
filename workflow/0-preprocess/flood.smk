"""Prepare flood return-period maps for the direct damage workflow."""

from damages.jba import discover_rasters


rule download_SWIO_RAFI_flooding:
    """
    Download South West Indian Ocean Risk Assessment and Financing Initiative
    (SWIO RAFI) raster flood data. Specifically pluvial flooding due to
    extratropical cyclones.

    The data catalogue page for this dataset is here:
    https://datacatalog.worldbank.org/search/dataset/0038588/Mauritius-flood-hazard

    There are datasets available for flooding induced by both tropical and
    extratropical cyclones. At a quick glance the tropical cyclone data appears
    to have large blank areas.

    Test with:
    snakemake -c1 data/incoming/hazard/rp/peril-flood/subperil-pluvial/swio-rafi-extratropical
    """
    output:
        directory("{data}/incoming/hazard/rp/peril-flood/subperil-pluvial/swio-rafi-extratropical")
    shell:
        """
        mkdir -p {output}
        cd {output}
        wget https://datacatalogfiles.worldbank.org/ddh-published/0038588/1/DR0054314/hzd-mus-fl-etc.zip
        unzip hzd-mus-fl-etc.zip
        rm hzd-mus-fl-etc.zip
        """


rule collate_SWIO_RAFI_flooding:
    """
    Collate SWIO RAFI flood rasters, label with metadata and output as Zarr store.

    Test with:
    snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-pluvial/source-swio_rafi.zarr
    """
    input:
        raster_dir = "{data}/incoming/hazard/rp/peril-flood/subperil-pluvial/swio-rafi-extratropical",
    output:
        cube = directory("{data}/processed/hazard/rp/peril-flood/subperil-pluvial/source-swio_rafi.zarr"),
    run:
        import glob
        from pathlib import Path

        import numpy as np
        import rioxarray
        import xarray as xr

        rp_to_path = sorted(
            [
                (int(Path(path).stem.split("_")[-1]), path)
                for path in glob.glob(str(Path(input.raster_dir) / "*"))
            ],
            key=lambda x: x[0]
        )

        data = []
        for (rp, path) in rp_to_path:
            da = xr.open_dataset(path).band_data.squeeze().drop_vars("band")
            da = da.rename("inundation_depth")
            da.attrs["long_name"] = "flooding inundation depth"
            # There's no metadata or documentation, but from a histogram I
            # think the source is in centimetres
            da = da / 100
            da.attrs["units"] = "m"
            da = da.assign_coords(return_period=rp)
            da = da.expand_dims({"scenario": np.array(['baseline'], dtype=object)})
            data.append(da)

        da = xr.concat(data, dim="return_period")
        da.return_period.attrs["units"] = "years"

        da = da.transpose("scenario", "return_period", "y", "x")

        from damages.geozarr import with_geozarr_attrs

        # record the grid using GeoZarr spatial: and proj: attributes
        ds = with_geozarr_attrs(da.to_dataset())
        ds.attrs["source"] = "swio_rafi"
        ds.to_zarr(output.cube, consolidated=False)


def jba_flood_rasters(wildcards):
    # Share inventory validation with the CLI and track every depth TIFF.
    return [
        str(path)
        for path in discover_rasters(
            f"{wildcards.data}/incoming/Hazards/JBA Flood Hazard",
            wildcards.subperil.removeprefix("subperil-"),
        ).values()
    ]


rule prepare_jba_flooding:
    """
    Crop and collate JBA depth maps, retaining native pixels and climate levels.

    Test with:
    snakemake -c1 data/processed/hazard/rp/peril-flood/subperil-coastal/source-jba.zarr
    """
    input:
        rasters = jba_flood_rasters,
        script = "workflow/0-preprocess/flood_prepare_jba.py",
    output:
        cube = directory("{data}/processed/hazard/rp/peril-flood/{subperil}/source-jba.zarr"),
    wildcard_constraints:
        subperil = r"subperil-(fluvial|pluvial|coastal)",
    params:
        input_dir = "{data}/incoming/Hazards/JBA Flood Hazard",
        subperil = lambda wildcards: wildcards.subperil.removeprefix("subperil-"),
    shell:
        """
        python {input.script:q} \
            --input-dir {params.input_dir:q} \
            --subperil {params.subperil:q} \
            --output {output.cube:q}
        """
