"""Sample direct damages to the splits of one layer, and summarise them by quantile.

This wraps :func:`snail.damages.summarise_direct_damages`, with one damage
model per asset type. Intensity has dimensions ``(split, ...scenario dims,
return_period)``, where the scenario dimensions are any other hazard
dimensions (climate scenario, epoch, GCM...). Damages are sampled once for
every split, then summed sample by sample to assets and to a total over the
assets of each type, and integrated over return periods to expected annual
damage (EAD), before taking quantiles. So split, asset and asset type damages
come from the same samples. Splits that are dry in every scenario and return
period are not sampled.

snail keys random draws by asset (within a namespace, such as the layer) and
uses the same draws in every scenario, so differences between scenarios are
not confounded by sampling noise. Curve choice and systemic cost draws depend
only on the seed (``systemic_key`` is not set, and systemic draws are shared
between asset types), so they are shared by every asset type, layer and
hazard run with the same seed.

Marginal per-split quantiles are reported; per-split quantiles do not sum to
per-asset quantiles.
"""

from collections.abc import Mapping, Sequence

import dask
import numpy as np
import xarray as xr
from snail.damages import DamageModel, summarise_direct_damages

from damages.plan import AssetTypePlan

SPLIT = "split"
ASSET = "asset"
ASSET_ID = "asset_id"
ASSET_TYPE = "asset_type"
RETURN_PERIOD = "return_period"
QUANTILE = "quantile"
MODEL_GROUP = "model_group"  # snail's name for the dimension of grouped totals


def damage_model(plan: AssetTypePlan, hazard_cv: float = 0.0, eta_sd: float = 0.0) -> DamageModel:
    """snail damage model for an asset type planned to be calculated."""
    return DamageModel(
        curves=plan.curves,
        curve_weights=plan.weights,
        cost_mean=plan.cost.mean,
        cost_systemic_cv=plan.cost.systemic_cv,
        cost_asset_cv=plan.cost.asset_cv,
        hazard_cv=hazard_cv,
        eta_sd=eta_sd,
    )


def clean_intensity(intensity: xr.DataArray) -> xr.DataArray:
    """Replace missing or negative intensity with zero.

    Missing values (outside the hazard grid, or no data in a cell) are taken
    to mean no hazard. Scenarios where the hazard has no data at all are made
    NaN after sampling: see ``missing`` in :func:`sample_damages`. Zeros, not
    NaN, let snail skip splits that are dry in every other scenario.
    """
    return intensity.where(np.isfinite(intensity) & (intensity > 0), 0.0)


def sample_damages(
    intensity: xr.DataArray,
    quantity: np.ndarray,
    asset_type: np.ndarray,
    models: Mapping[str, DamageModel | None],
    *,
    quantiles: Sequence[float],
    n_samples: int,
    seed: int,
    missing: xr.DataArray | None = None,
    key_namespace: str | None = None,
    threads: int | None = None,
) -> tuple[dict[str, xr.Dataset], dict]:
    """Quantiles of damage to splits, assets and the total over the assets of each type.

    Parameters
    ----------
    intensity : xarray.DataArray
        Hazard intensity of the splits of a layer, with dimensions ``split``,
        ``return_period`` (with return periods, in years, as its coordinate)
        and any others, which are scenarios. An ``asset_id`` coordinate on
        ``split`` gives each split's asset. Missing values are treated as
        described in :func:`clean_intensity`.
    quantity : numpy.ndarray
        Quantity of each split, in the units of its asset type's cost (zero
        for types with no model).
    asset_type : numpy.ndarray
        Asset type of each split.
    models : mapping of str to snail.damages.DamageModel or None
        Model for each asset type: damage curves, cost and uncertainty. None
        for types with zero damage. Types missing from the mapping have NaN
        damage.
    missing : xarray.DataArray, optional
        Boolean, on scenario dimensions only: scenarios with no hazard data,
        whose damages are NaN for every asset type.
    key_namespace : str, optional
        Namespace for each asset's random draws, such as the layer name, so
        that assets with the same ``asset_id`` in different layers get
        different draws.
    threads : int, optional
        Threads to compute samples with (default: dask's default).

    Returns
    -------
    dict of str to xarray.Dataset, dict
        Datasets keyed by ``split`` (``damage_fraction``, ``damage_cost`` and
        ``ead``), ``asset`` (``damage_cost`` and ``ead``, on an ``asset``
        dimension labelled by sorted ``asset_id``) and ``asset_type``
        (``damage_cost`` and ``ead``, with sorted asset types), each with a
        trailing ``quantile`` dimension; and snail's record of the run (seed,
        number of samples and models).
    """
    events = clean_intensity(intensity).assign_coords({RETURN_PERIOD: intensity[RETURN_PERIOD].values.astype(float)})
    exposure = xr.Dataset(
        {
            "intensity": events,
            "quantity": (SPLIT, np.asarray(quantity, dtype=float)),
            ASSET_TYPE: (SPLIT, np.asarray(asset_type, dtype=str)),
        }
    )
    summary = summarise_direct_damages(
        exposure,
        models=dict(models),
        by=ASSET_TYPE,
        quantiles=quantiles,
        n_samples=n_samples,
        seed=seed,
        event_dim=RETURN_PERIOD,
        key_namespace=key_namespace,
        # asset types may have costs in different currencies
        include_totals=False,
    )
    # One computation, so that samples are drawn once for all outputs
    with dask.config.set(scheduler="threads", num_workers=threads):
        summary = summary.compute()
    if missing is not None:
        summary = summary.where(~missing)

    asset_ids = np.unique(np.asarray(intensity[ASSET_ID].values, dtype=str))
    asset_types = np.unique(np.asarray(asset_type, dtype=str))
    split = xr.Dataset(
        {"damage_fraction": summary.split_fraction, "damage_cost": summary.split_cost, "ead": summary.split_ead}
    )
    asset = xr.Dataset({"damage_cost": summary.asset_cost, "ead": summary.asset_ead}).reindex({ASSET: asset_ids})
    totals = (
        xr.Dataset({"damage_cost": summary.group_cost, "ead": summary.group_ead})
        .reindex({MODEL_GROUP: asset_types})
        .rename({MODEL_GROUP: ASSET_TYPE})
    )
    result = {
        SPLIT: _drop_split_coords(split),
        ASSET: asset.drop_vars([c for c in asset.coords if ASSET in asset[c].dims]),
        ASSET_TYPE: totals.drop_vars([c for c in totals.coords if ASSET_TYPE in totals[c].dims and c != ASSET_TYPE]),
    }
    return result, dict(summary.attrs)


def _drop_split_coords(ds: xr.Dataset) -> xr.Dataset:
    return ds.drop_vars([c for c in ds.coords if SPLIT in ds[c].dims])
