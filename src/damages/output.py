"""Assemble damage quantile arrays into labelled xarray datasets.

The damage Zarr store for a layer and hazard has three groups:

- ``split``: per split, ``damage_fraction``, ``damage_cost`` and ``ead``
- ``asset``: per asset, ``damage_cost`` and ``ead``
- ``asset_type``: totals over all assets of each type, ``damage_cost`` and
  ``ead``

Each variable has a ``quantile`` dimension, the hazard's scenario dimensions
(e.g. ``rcp``, ``epoch``) and, except for ``ead``, ``return_period``. Results
for each asset type are combined with :func:`combine`. Split
geometries are not repeated here: the ``split`` dimension is aligned with the
rows of the split GeoParquet file, and labelled by ``asset_id`` and
``split_id`` coordinates.
"""

from collections.abc import Sequence

import numpy as np
import pandas as pd
import xarray as xr
from snail.damages import quantile_column_names

from damages.calculate import QUANTILE, RETURN_PERIOD

SPLIT = "split"
ASSET = "asset"
ASSET_TYPE = "asset_type"
VARIABLES = {
    SPLIT: ("damage_fraction", "damage_cost", "ead"),
    ASSET: ("damage_cost", "ead"),
    ASSET_TYPE: ("damage_cost", "ead"),
}
ATTRS = {
    "damage_fraction": {"long_name": "Damage fraction", "units": "1"},
    "damage_cost": {"long_name": "Direct damage (rehabilitation) cost"},
    "ead": {"long_name": "Expected annual damage (rehabilitation) cost, per year"},
}


def filled(group: str, dim: str, labels, like: xr.DataArray, quantiles: Sequence[float], value: float) -> xr.Dataset:
    """A group's variables, all equal to ``value``, for entities ``labels`` along ``dim``.

    ``like`` has the scenario and ``return_period`` dimensions of the
    damages, for example the intensity of one split.
    """
    like = like.drop_vars([c for c in like.coords if c not in like.dims])
    cost = (
        xr.full_like(like, value, dtype=float)
        .expand_dims({dim: np.asarray(labels), QUANTILE: np.asarray(quantiles, dtype=float)})
        .transpose(dim, ..., RETURN_PERIOD, QUANTILE)
    )
    variables = {"damage_fraction": cost, "damage_cost": cost, "ead": cost.isel({RETURN_PERIOD: 0}, drop=True)}
    return xr.Dataset({name: variables[name] for name in VARIABLES[group]})


def bare(ds: xr.Dataset, dim: str) -> xr.Dataset:
    """Drop coordinates along ``dim``, other than its index, to combine datasets along it."""
    return ds.drop_vars([name for name, c in ds.coords.items() if dim in c.dims and name != dim])


def combine(parts: list[xr.Dataset], dim: str, labels, template: xr.Dataset) -> xr.Dataset:
    """Combine datasets of some entities along ``dim`` into one for all ``labels``, in order.

    Entities with no part are NaN, as are all of them if there are no parts.
    ``template`` gives the variables and dimensions, for when there are none.
    """
    if not parts:
        return template.reindex({dim: labels})
    combined = xr.concat([bare(p, dim) for p in parts], dim, data_vars="all", coords="minimal", join="exact")
    return combined.reindex({dim: labels})


def finish(ds: xr.Dataset, dim: str, scenario_dims: Sequence[str], coords: dict) -> xr.Dataset:
    """Order dimensions, label entities and describe variables, for writing a group."""
    ds = ds.transpose(dim, *scenario_dims, *([RETURN_PERIOD] if RETURN_PERIOD in ds.dims else []), QUANTILE)
    ds = ds.assign_coords({name: (dim, np.asarray(values)) for name, values in coords.items()})
    ds[RETURN_PERIOD].attrs["units"] = "years"
    for name in ds.data_vars:
        ds[name].attrs = ATTRS[name]
    return ds


def summary_table(totals: xr.Dataset, **labels) -> pd.DataFrame:
    """Long-form table of asset-type totals from an ``asset_type`` group.

    Columns are the given labels (e.g. layer, peril, subperil, source), then
    ``asset_type``, any scenario dimensions, ``metric`` ("damage_cost" or
    "ead"), ``return_period`` (NaN for EAD), and one column per quantile.
    """
    frames = []
    extra_coords = [c for c in ("n_assets", "status", "currency") if c in totals.coords]
    for metric in ("damage_cost", "ead"):
        da = totals[metric]
        frame = da.to_series().unstack(QUANTILE)
        frame.columns = quantile_column_names(list(frame.columns))
        frame = frame.reset_index()
        if RETURN_PERIOD not in frame:
            frame[RETURN_PERIOD] = np.nan
        frame.insert(0, "metric", metric)
        frames.append(frame)
    table = pd.concat(frames, ignore_index=True)
    coord_frame = totals[extra_coords].to_dataframe().reset_index()[[ASSET_TYPE, *extra_coords]]
    table = table.merge(coord_frame, on=ASSET_TYPE, how="left")
    for i, (key, value) in enumerate(labels.items()):
        table.insert(i, key, value)
    return table


EMPTY_SUMMARY_COLUMNS = [
    "layer",
    "peril",
    "subperil",
    "source",
    "metric",
    "asset_type",
    "return_period",
    "n_assets",
    "status",
    "currency",
]


def empty_summary_table() -> pd.DataFrame:
    """Header-only summary table, for when there are no damage outputs to summarise.

    Has the label, metric and asset type columns of :func:`summary_table`, but
    no scenario dimension or quantile columns, as these are not known.
    """
    return pd.DataFrame(columns=EMPTY_SUMMARY_COLUMNS)
