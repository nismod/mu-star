"""Split an asset layer on the grid of a hazard data cube, and look up hazard intensity for each split.

Reads asset features from GeoParquet (requiring ``asset_id`` and
``asset_type`` columns) and a hazard data cube from Zarr, whose grid is
defined by GeoZarr attributes. Splits features on the grid and reads the
hazard intensity of each split's cell with ``snail.overlay``, streaming, and
writes a GeoParquet file of splits and a Zarr store of their intensity with
``snail.io.write_split_dataset``. The two are row-aligned: the nth split in
the file is ``split = n`` in the store.

Each split keeps its parent asset's attributes and gains:

- ``split_id``: split number within the asset (0, 1, ...)
- ``cell_i_0``, ``cell_j_0``: grid column and row (-1 if outside the grid)
- ``geom_kind``: "point", "line", "polygon" or "other"
- ``length_m``, ``area_m2``: planar in a projected metre CRS, otherwise geodesic
  (zero for slivers)
- ``share``: fraction of the unsplit parent asset's length/area (1 for points)

The store holds ``intensity``, with dimensions ``(split, ...hazard dims)``
(for example ``(split, rcp, epoch, return_period)``), NaN outside the grid
or where the hazard has no data, and ``asset_id``, ``split_id``,
``asset_type`` and cell coordinates on ``split``.

Example:

    python workflow/1-damage/damage_exposure.py \\
        --layer example/processed/asset/layer-road.gpq \\
        --hazard example/processed/hazard/rp/peril-flood/subperil-coastal.zarr \\
        --variable inundation_depth \\
        --split-output split.gpq \\
        --intensity-output intensity.zarr
"""

import logging
from collections.abc import Iterator

import click
import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow as pa
import shapely
import xarray as xr
import zarr
from snail import GridDefinition, overlay
from snail.io import write_split_dataset

from damages.geozarr import check_coords_match_grid
from damages.quantity import (
    AREA_M2,
    GEOM_KIND,
    LENGTH_M,
    SHARE,
    asset_measures,
    asset_totals,
    measure_splits,
    total_mismatches,
)

ASSET_ID = "asset_id"
REQUIRED_COLUMNS = (ASSET_ID, "asset_type")
INTENSITY = "intensity"
CELL_I = "cell_i_0"
CONSERVATION_RTOL = 1e-3
N_WORST = 5
MEASURE_FIELDS = [
    pa.field(GEOM_KIND, pa.string()),
    pa.field(LENGTH_M, pa.float64()),
    pa.field(AREA_M2, pa.float64()),
    pa.field(SHARE, pa.float64()),
]


def whole_features(batches: Iterator[pa.RecordBatch], column: str) -> Iterator[pa.RecordBatch]:
    """Re-batch a stream of splits so that no feature's splits run from one batch into the next.

    snail emits each feature's splits contiguously, but a batch can end part
    way through a feature. Hold back the last feature of each batch and
    prepend it to the next.
    """
    held = None
    for batch in batches:
        table = pa.Table.from_batches([batch] if held is None else [held, batch])
        if table.num_rows == 0:
            continue
        ids = table.column(column).to_numpy(zero_copy_only=False)
        start = int(np.flatnonzero(ids == ids[-1])[0])
        if start:
            yield from table.slice(0, start).combine_chunks().to_batches()
        held = table.slice(start).combine_chunks().to_batches()[0]
    if held is not None:
        yield held


class Measured:
    """Add length, area and share columns to a stream of splits, keeping a tally to check against."""

    def __init__(self, reader: pa.RecordBatchReader, crs, totals: pd.Series):
        self.reader = reader
        self.crs = crs
        self.totals = totals
        self.schema = pa.schema(list(reader.schema) + MEASURE_FIELDS, metadata=reader.schema.metadata)
        self.actual = []
        self.n_splits = 0
        self.n_outside = 0

    def batches(self) -> Iterator[pa.RecordBatch]:
        for batch in whole_features(self.reader, ASSET_ID):
            geometry = gpd.GeoSeries(shapely.from_wkb(batch.column("geometry").to_numpy(zero_copy_only=False)))
            splits = gpd.GeoDataFrame(
                {ASSET_ID: batch.column(ASSET_ID).to_pandas()}, geometry=geometry.set_crs(self.crs)
            )
            splits = measure_splits(splits, asset_id=ASSET_ID, totals=self.totals)
            self.actual.append(asset_measures(splits, ASSET_ID))
            self.n_splits += batch.num_rows
            self.n_outside += int((batch.column(CELL_I).to_numpy() < 0).sum())
            columns = [pa.array(splits[f.name].to_numpy(), type=f.type) for f in MEASURE_FIELDS]
            yield pa.RecordBatch.from_arrays([*batch.columns, *columns], schema=self.schema)

    def stream(self) -> pa.RecordBatchReader:
        return pa.RecordBatchReader.from_batches(self.schema, self.batches())

    def mismatches(self, rtol: float) -> pd.DataFrame:
        actual = pd.concat(self.actual) if self.actual else pd.Series(dtype=float)
        return total_mismatches(self.totals, actual, ASSET_ID, rtol)


@click.command()
@click.option("--layer", "layer_path", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--hazard", "hazard_path", required=True, type=click.Path(exists=True))
@click.option("--variable", required=True, help="Name of the hazard intensity variable in the Zarr store")
@click.option("--split-output", "split_path", required=True, type=click.Path(dir_okay=False))
@click.option("--intensity-output", "intensity_path", required=True, type=click.Path())
@click.option("--threads", default=1, show_default=True, type=int, help="Threads reading the hazard")
def main(layer_path, hazard_path, variable, split_path, intensity_path, threads):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    features = gpd.read_parquet(layer_path)
    missing = [c for c in REQUIRED_COLUMNS if c not in features.columns]
    if missing:
        raise click.ClickException(f"{layer_path} is missing required columns {missing}")
    if features.crs is None:
        raise click.ClickException(f"{layer_path} has no CRS, so lengths and areas cannot be measured")
    if features[ASSET_ID].duplicated().any():
        raise click.ClickException(f"{layer_path} has duplicate {ASSET_ID} values")
    features = features[features.geometry.notna() & ~features.geometry.is_empty].reset_index(drop=True)

    hazard = xr.open_zarr(hazard_path, consolidated=False)
    if variable not in hazard:
        raise click.ClickException(f"Variable {variable!r} not in {hazard_path}: {list(hazard.data_vars)}")
    grid = GridDefinition.from_geozarr_attrs(hazard.attrs)
    y_dim, x_dim = hazard.attrs.get("spatial:dimensions", ["y", "x"])
    check_coords_match_grid(hazard[x_dim].values, hazard[y_dim].values, grid)
    logging.info(
        "Splitting %d features on %dx%d grid, looking up %s %s",
        len(features),
        grid.width,
        grid.height,
        variable,
        dict(hazard[variable].sizes),
    )

    # A Dataset, so that snail reads the grid from the group's GeoZarr attributes
    rasters = hazard[[variable]].rename({variable: INTENSITY})
    # TODO: drop once snail can record numpy StringDType labels, as zarr reads string coordinates
    strings = [name for name in rasters.dims if rasters[name].dtype.kind == "T"]
    rasters = rasters.assign_coords({name: np.asarray(rasters[name].values.tolist()) for name in strings})
    pieces = overlay(features.to_arrow(), rasters, threads=threads)
    measured = Measured(pieces, features.crs, asset_totals(features, ASSET_ID))
    write_split_dataset(measured.stream(), split_path, intensity_path, id_column=ASSET_ID, coords=["asset_type"])

    store = zarr.open_group(intensity_path, mode="r+")
    store[INTENSITY].attrs.update(
        {**hazard[variable].attrs, "hazard_path": str(hazard_path), "hazard_variable": variable}
    )
    store.attrs.update(
        {k: v for k, v in hazard.attrs.items() if not k.startswith(("spatial:", "proj:", "zarr_conventions"))}
    )
    # snail consolidates the store's metadata: update the record with these attributes
    zarr.consolidate_metadata(intensity_path)

    mismatches = measured.mismatches(CONSERVATION_RTOL)
    if len(mismatches):
        worst = ", ".join(f"{i} ({r:.1%} off)" for i, r in mismatches.rel_diff.head(N_WORST).items())
        logging.warning(
            "%d assets have split lengths or areas differing from the unsplit asset by more than %.1f%%; worst: %s",
            len(mismatches),
            CONSERVATION_RTOL * 100,
            worst,
        )
    logging.info("Wrote %d splits (%d outside grid)", measured.n_splits, measured.n_outside)


if __name__ == "__main__":
    main()
