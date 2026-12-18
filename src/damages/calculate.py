"""Sample direct damages for the splits of one asset type, and summarise them by quantile.

This wraps :func:`snail.damages.sample_direct_damages`. Intensity has
dimensions ``(split, ...scenario dims, return_period)``, where the scenario
dimensions are any other hazard dimensions (climate scenario, epoch, GCM...).
Damages are sampled once for every split, then summed sample by sample to
assets and to a total over all assets, and integrated over return periods to
expected annual damage (EAD), before taking quantiles. So split, asset and
total damages come from the same samples.

snail keys random draws by asset and uses the same draws in every scenario,
so differences between scenarios are not confounded by sampling noise. Curve
choice and systemic cost draws depend only on the seed (``systemic_key`` is
not set), so they are shared by every asset type, layer and hazard run with
the same seed.

Marginal per-split quantiles are reported; per-split quantiles do not sum to
per-asset quantiles.
"""

from collections.abc import Sequence

import dask
import numpy as np
import xarray as xr
from snail.damages import (
    DamageModel,
    expected_annual_damage,
    sample_direct_damages,
    sum_by_asset,
    summarise_samples,
)

from damages.plan import AssetTypePlan

SPLIT = "split"
ASSET = "asset"
ASSET_ID = "asset_id"
RETURN_PERIOD = "return_period"
QUANTILE = "quantile"
EVENT = "event"  # snail's name for the dimension of hazard events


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
    to mean no hazard. Cases where the hazard has no data at all are made NaN
    after sampling: see ``missing`` in :func:`sample_damages`.
    """
    return intensity.where(np.isfinite(intensity) & (intensity > 0), 0.0)


def sample_damages(
    intensity: xr.DataArray,
    quantity: np.ndarray,
    model: DamageModel,
    *,
    quantiles: Sequence[float],
    n_samples: int,
    seed: int,
    missing: xr.DataArray | None = None,
    threads: int | None = None,
) -> tuple[dict[str, xr.Dataset], dict]:
    """Quantiles of damage to splits, assets and the total over all assets.

    Parameters
    ----------
    intensity : xarray.DataArray
        Hazard intensity of the splits of one asset type, with dimensions
        ``split``, ``return_period`` (with return periods, in years, as its
        coordinate) and any others, which are scenarios. An ``asset_id``
        coordinate on ``split`` gives each split's asset. Missing values are
        treated as described in :func:`clean_intensity`.
    quantity : numpy.ndarray
        Quantity of each split, in the units of the model's cost.
    model : snail.damages.DamageModel
        Damage curves, cost and uncertainty.
    missing : xarray.DataArray, optional
        Boolean, on scenario dimensions only: scenarios with no hazard data,
        whose damages are NaN.
    threads : int, optional
        Threads to compute samples with (default: dask's default).

    Returns
    -------
    dict of str to xarray.Dataset, dict
        Datasets keyed by ``split`` (``damage_fraction``, ``damage_cost`` and
        ``ead``), ``asset`` (``damage_cost`` and ``ead``, on an ``asset_id``
        dimension with sorted labels) and ``total`` (``damage_cost`` and
        ``ead``), each with a trailing ``quantile`` dimension; and snail's
        record of the run (seed, number of samples and model).
    """
    return_periods = intensity[RETURN_PERIOD].values
    events = (
        clean_intensity(intensity)
        .rename({RETURN_PERIOD: EVENT})
        .assign_coords({RETURN_PERIOD: (EVENT, return_periods.astype(float))})
    )
    exposure = xr.Dataset({"intensity": events, "quantity": (SPLIT, np.asarray(quantity, dtype=float))})
    # TODO: snail keys each asset's draws by asset_id alone, so the same asset_id in two layers gets the same
    # draws. Salt the keys by layer once snail allows it, or make asset_id unique across layers.
    samples = sample_direct_damages(exposure, model, n_samples=n_samples, seed=seed)

    cost = samples.damage_cost
    asset_cost = sum_by_asset(cost, ASSET_ID)
    total_cost = cost.sum(SPLIT)
    lazy = {
        SPLIT: xr.Dataset(
            {
                "damage_fraction": samples.damage_fraction,
                "damage_cost": cost,
                "ead": expected_annual_damage(cost),
            }
        ),
        ASSET: xr.Dataset({"damage_cost": asset_cost, "ead": expected_annual_damage(asset_cost)}),
        "total": xr.Dataset({"damage_cost": total_cost, "ead": expected_annual_damage(total_cost)}),
    }
    summaries = {name: summarise_samples(ds, quantiles) for name, ds in lazy.items()}
    # One computation, so that samples are drawn once for all three
    with dask.config.set(scheduler="threads", num_workers=threads):
        (summaries,) = dask.compute(summaries)

    result = {}
    for name, ds in summaries.items():
        ds = ds.swap_dims({EVENT: RETURN_PERIOD}).drop_vars(EVENT)
        if missing is not None:
            ds = ds.where(~missing)
        result[name] = ds.drop_vars("sample", errors="ignore")
    return result, dict(samples.attrs)
