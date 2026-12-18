"""Relate split geometries to the units in which rehabilitation costs are given.

Costs in the damage configuration workbook have a ``cost_unit`` such as:

- ``mur`` - cost of the whole asset, distributed over its splits by share of
  length (lines) or area (polygons); a point has a single split, share 1
- ``mur_per_m``, ``mur_per_km`` - cost per unit length (lines only)
- ``mur_per_m2``, ``mur_per_km2`` - cost per unit area (polygons only)
- ``mur_per_<attribute>`` - cost per unit of an asset attribute, such as
  ``mur_per_capacity_mw``, which reads the ``capacity_mw`` column from the
  asset data and distributes it over splits by share

The currency is the part before ``_per_``. Units are case-insensitive, but
attribute names are matched exactly against asset data columns.

Splits are measured with :mod:`snail.measurement`: lengths and areas in
metres and square metres, planar if the data are in a projected CRS with
metre units, otherwise geodesic, on the WGS84 ellipsoid.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd
from snail.measurement import AREA_M2, GEOM_KIND, LENGTH_M, SHARE

LENGTH_UNITS = {"m": 1.0, "km": 1e-3}
AREA_UNITS = {"m2": 1.0, "km2": 1e-6}


@dataclass(frozen=True)
class CostUnit:
    currency: str
    per: str | None

    @property
    def kind(self) -> str:
        """One of "asset", "length", "area" or "attribute"."""
        if self.per is None:
            return "asset"
        if self.per.lower() in LENGTH_UNITS:
            return "length"
        if self.per.lower() in AREA_UNITS:
            return "area"
        return "attribute"


def parse_cost_unit(unit: str) -> CostUnit:
    """Parse a cost unit string such as ``mur_per_km`` or ``usd``."""
    if not isinstance(unit, str) or not unit.strip():
        raise ValueError(f"Cost unit must be a non-empty string, got {unit!r}")
    unit = unit.strip()
    currency, sep, per = unit.partition("_per_")
    if not currency:
        raise ValueError(f"Cost unit {unit!r} has no currency")
    if sep and not per:
        raise ValueError(f"Cost unit {unit!r} has nothing after '_per_'")
    return CostUnit(currency=currency.lower(), per=per if sep else None)


def _check_kind(splits: pd.DataFrame, measure: str, required: str, unit: CostUnit) -> None:
    """Raise if splits are not of the geometry kind a per-length or per-area cost needs.

    Zero-measure splits (slivers) of the right kind are fine: their quantity is 0. Without a
    ``geom_kind`` column, only splits that all have zero measure are rejected.
    """
    if GEOM_KIND in splits.columns:
        wrong = splits[GEOM_KIND] != required
        if wrong.any():
            found = sorted(set(splits.loc[wrong, GEOM_KIND]))
            raise ValueError(f"Cost unit per {unit.per} requires {required} geometries, found {found}")
    elif len(splits) and (splits[measure] <= 0).all():
        raise ValueError(f"Cost unit per {unit.per} requires {required} geometries with positive {measure}")


def split_quantity(splits: pd.DataFrame, unit: CostUnit) -> np.ndarray:
    """Quantity of each split, in the units of the per-unit cost.

    ``splits`` must have the columns added by :func:`snail.measurement.measure_splits`. Splits
    with zero length or area (slivers) have quantity 0.
    """
    kind = unit.kind
    if kind == "asset":
        return splits[SHARE].to_numpy(dtype=float)
    if kind == "length":
        _check_kind(splits, LENGTH_M, "line", unit)
        return splits[LENGTH_M].to_numpy(dtype=float) * LENGTH_UNITS[unit.per.lower()]
    if kind == "area":
        _check_kind(splits, AREA_M2, "polygon", unit)
        return splits[AREA_M2].to_numpy(dtype=float) * AREA_UNITS[unit.per.lower()]
    if unit.per not in splits.columns:
        raise KeyError(f"Cost unit per {unit.per} requires an asset attribute column named {unit.per!r}")
    values = pd.to_numeric(splits[unit.per], errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values < 0).any():
        raise ValueError(f"Attribute {unit.per!r} must be finite and non-negative for all assets")
    return values * splits[SHARE].to_numpy(dtype=float)


def asset_measures(splits: pd.DataFrame, asset_id: str = "asset_id") -> pd.Series:
    """Total length (lines) or area (polygons) of each asset's splits, indexed by asset id.

    ``splits`` are measured as by :func:`snail.measurement.measure_splits`. Unlike
    :func:`snail.measurement.conservation_mismatches`, this works on a batch of
    splits at a time: add up the results of each batch.
    """
    if GEOM_KIND in splits.columns:
        kind = splits[GEOM_KIND]
        measure = np.where(kind == "line", splits[LENGTH_M], np.where(kind == "polygon", splits[AREA_M2], 0.0))
    else:
        measure = splits[LENGTH_M].to_numpy() + splits[AREA_M2].to_numpy()
    return pd.Series(measure, index=splits[asset_id].to_numpy()).groupby(level=0).sum()


def total_mismatches(
    expected: pd.Series, actual: pd.Series, asset_id: str = "asset_id", rtol: float = 1e-3
) -> pd.DataFrame:
    """Assets whose total split measure ``actual`` differs from ``expected``.

    As :func:`snail.measurement.conservation_mismatches`, from per-asset
    totals: for example totals of batches of splits, added up (see
    :func:`asset_measures`).
    """
    actual = actual.groupby(level=0).sum().reindex(expected.index, fill_value=0.0).astype(float)
    expected = expected.astype(float)
    positive = expected > 0
    rel_diff = (actual - expected).abs() / expected.where(positive)
    result = pd.DataFrame({"expected": expected, "actual": actual, "rel_diff": rel_diff})
    result = result[positive & (rel_diff > rtol)]
    result.index.name = asset_id
    return result.sort_values("rel_diff", ascending=False)
