"""
Prepare JBA design-return-period flood depths as a GeoZarr cube.

Run once per subperil, e.g.::

    python workflow/0-preprocess/flood_prepare_jba.py \
        --input-dir 'data/incoming/Hazards/JBA Flood Hazard' \
        --subperil coastal \
        --output data/processed/hazard/rp/peril-flood/subperil-coastal/source-jba.zarr

Depths are supplied in metres.
"""

import logging
from pathlib import Path

import click
import dask
import dask.array as dsa
import numpy as np
import rasterio
import rioxarray
import xarray as xr

from damages.geozarr import with_geozarr_attrs
from damages.jba import RETURN_PERIODS, SUBPERILS, discover_rasters

DEFAULT_BOUNDS = (57.2, -20.6, 63.7, -19.6)  # west, south, east, north
CHUNK_SIZE = 512
GDAL_CACHE_BYTES = 128 * 1024 * 1024


def prepare(input_dir: Path, subperil_name: str, bounds: tuple, output: Path):
    subperil = SUBPERILS[subperil_name]
    rasters = discover_rasters(input_dir, subperil.name)
    with rioxarray.open_rasterio(next(iter(rasters.values()))) as source:
        west, south, east, north = bounds
        reference = source.rio.clip_box(
            minx=west,
            miny=south,
            maxx=east,
            maxy=north,
        ).squeeze("band", drop=True)
        x, y = reference.x, reference.y
        transform = reference.rio.transform()
        # Bounds snapped outward to pixel edges
        west, south, east, north = reference.rio.bounds()

    logging.info("Preparing %s: %d rasters, cropped grid %d x %d", subperil.name, len(rasters), len(x), len(y))

    parameter = subperil.parameter
    shape = (len(parameter.levels), len(RETURN_PERIODS), len(y), len(x))
    depth = xr.DataArray(
        dsa.full(shape, np.nan, chunks=(1, 1, CHUNK_SIZE, CHUNK_SIZE), dtype="float32"),
        dims=(parameter.name, "return_period", "y", "x"),
        coords={parameter.name: list(parameter.levels), "return_period": list(RETURN_PERIODS), "y": y, "x": x},
        name="inundation_depth",
        attrs={"long_name": subperil.long_name, "units": subperil.unit},
    )
    ds = depth.to_dataset().rio.write_crs("EPSG:4326").rio.write_transform(transform)
    ds.return_period.attrs = {"long_name": "Flood return period", "units": "years"}
    ds[parameter.name].attrs = {
        "long_name": parameter.long_name,
        "units": parameter.unit,
    }
    ds.x.attrs = {"standard_name": "longitude", "units": "degrees_east", "axis": "X"}
    ds.y.attrs = {"standard_name": "latitude", "units": "degrees_north", "axis": "Y"}
    ds.attrs = {
        "source": "JBA",
        "peril": "flood",
        "subperil": subperil.name,
        "attribution": subperil.attribution,
        "citation": subperil.citation,
        "source_files": [str(p.relative_to(input_dir)) for p in rasters.values()],
        "crop_bounds": list(bounds),
        "processing": "Native-grid crop to outward snapped bounds; no resampling; source NoData masked to NaN",
    }
    ds = with_geozarr_attrs(ds)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    # Create the schema and coordinates without computing the placeholder cube.
    # Then write one climate/return-period plane at a time.
    with rasterio.Env(GDAL_CACHEMAX=GDAL_CACHE_BYTES), dask.config.set(scheduler="synchronous"):
        ds.to_zarr(output, mode="w", zarr_format=3, consolidated=False, compute=False)
        for (level, rp), path in rasters.items():
            logging.info(path)
            with rioxarray.open_rasterio(
                path, masked=True, chunks={"band": 1, "y": CHUNK_SIZE, "x": CHUNK_SIZE}, cache=False
            ) as source:
                # The reference bounds already snap outward; select pixel centers within them
                layer = source.sel(x=slice(west, east), y=slice(north, south))
                layer = layer.squeeze("band", drop=True)
                layer = layer.assign_coords(x=x, y=y).astype("float32")
                layer = layer.expand_dims({parameter.name: [level], "return_period": [rp]})
                layer = layer.rename("inundation_depth")
                plane = layer.to_dataset().chunk(
                    {parameter.name: 1, "return_period": 1, "y": CHUNK_SIZE, "x": CHUNK_SIZE}
                )
                # Only write the variable data
                plane = plane.drop_vars(["x", "y", "spatial_ref"], errors="ignore")
                ci, ri = parameter.levels.index(level), RETURN_PERIODS.index(rp)
                plane.to_zarr(
                    output,
                    mode="r+",
                    consolidated=False,
                    region={parameter.name: slice(ci, ci + 1), "return_period": slice(ri, ri + 1)},
                )
    logging.info("Wrote %s", output)


@click.command()
@click.option("--input-dir", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--subperil", required=True, type=click.Choice(list(SUBPERILS)))
@click.option(
    "--bounds",
    nargs=4,
    type=float,
    default=DEFAULT_BOUNDS,
    show_default=True,
    help="Crop bounds: WEST SOUTH EAST NORTH in EPSG:4326",
)
@click.option("--output", required=True, type=click.Path(path_type=Path))
def main(input_dir, subperil, bounds, output):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    prepare(input_dir, subperil, bounds, output)


if __name__ == "__main__":
    main()
