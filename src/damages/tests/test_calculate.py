import numpy as np
import pandas as pd
import pytest
import xarray as xr
from snail.damages import DamageModel, PiecewiseLinearDamageCurve

from damages.calculate import clean_intensity, sample_damages

LINEAR = PiecewiseLinearDamageCurve(pd.DataFrame({"intensity": [0.0, 1.0, 2.0], "damage": [0.0, 0.5, 1.0]}))
OFFSET = PiecewiseLinearDamageCurve(pd.DataFrame({"intensity": [0.0, 2.0], "damage": [0.1, 1.0]}))
QUANTILES = [0.05, 0.5, 0.95]


def _model(curve=LINEAR, cost_mean=2.0, **kwargs):
    return DamageModel(curves={"c": curve}, curve_weights={"c": 1.0}, cost_mean=cost_mean, **kwargs)


def _intensity(asset_id=("x", "x", "y")):
    """3 splits of 2 assets, 2 scenarios, 3 return periods. Scenario "b" is the same as "a"."""
    present = np.array([[0.0, 0.5, 1.0], [0.0, 1.0, 2.0], [0.0, 0.0, 0.0]])
    return xr.DataArray(
        np.stack([present, present], axis=1),
        dims=("split", "rcp", "return_period"),
        coords={"rcp": ["a", "b"], "return_period": [10, 100, 1000], "asset_id": ("split", list(asset_id))},
    )


def _sample(intensity, models, asset_type=("t", "t", "t"), quantity=(10.0, 5.0, 1.0), n_samples=20, **kwargs):
    return sample_damages(
        intensity,
        np.asarray(quantity),
        np.asarray(asset_type),
        models,
        quantiles=QUANTILES,
        n_samples=n_samples,
        seed=1,
        **kwargs,
    )


def test_clean_intensity():
    values = xr.DataArray([np.nan, -1.0, 0.0, 2.0])
    assert clean_intensity(values).values.tolist() == [0.0, 0.0, 0.0, 2.0]


def test_deterministic_damages():
    missing = xr.DataArray([False, True], dims="rcp", coords={"rcp": ["a", "b"]})
    out, metadata = _sample(_intensity(), {"t": _model()}, missing=missing)
    split, asset, total = (out[k].sel(rcp="a", quantile=0.5) for k in ("split", "asset", "asset_type"))
    np.testing.assert_allclose(split.damage_fraction, [[0, 0.25, 0.5], [0, 0.5, 1], [0, 0, 0]])
    np.testing.assert_allclose(split.damage_cost, [[0, 5, 10], [0, 5, 10], [0, 0, 0]])
    np.testing.assert_allclose(asset.damage_cost, [[0, 10, 20], [0, 0, 0]])
    np.testing.assert_allclose(total.damage_cost.sel(asset_type="t"), [0, 10, 20])
    assert asset.ead.values[0] > 0 and asset.ead.values[1] == 0
    # split EADs add up to asset EAD when there is no uncertainty
    assert float(split.ead[:2].sum()) == pytest.approx(float(asset.ead[0]))
    assert out["split"].return_period.values.tolist() == [10.0, 100.0, 1000.0]
    assert set(out["split"].damage_cost.dims) == {"split", "rcp", "return_period", "quantile"}
    assert set(out["asset"].ead.dims) == {"asset", "rcp", "quantile"}
    assert out["asset_type"].asset_type.values.tolist() == ["t"]
    # the missing scenario is NaN
    for ds in out.values():
        assert ds.sel(rcp="b").to_dataarray().isnull().all()
    assert metadata["seed"] == 1 and metadata["n_samples"] == 20


def test_nonzero_damage_at_zero_intensity_is_sampled():
    out, _ = _sample(_intensity(), {"t": _model(OFFSET)})
    assert float(out["split"].damage_fraction.sel(rcp="a", return_period=10, quantile=0.5)[2]) == pytest.approx(0.1)


def test_cost_uncertainty_spreads_quantiles():
    out, _ = _sample(_intensity(), {"t": _model(cost_systemic_cv=0.2, cost_asset_cv=0.2)}, n_samples=500)
    low, mid, high = out["asset"].damage_cost.sel(rcp="a", return_period=1000).values[0]
    assert low < mid < high
    assert mid == pytest.approx(20, rel=0.1)
    # damage fractions are unaffected by cost uncertainty
    np.testing.assert_allclose(out["split"].damage_fraction.sel(rcp="a", return_period=1000)[0], [0.5, 0.5, 0.5])


def test_assets_and_splits_share_samples():
    # with one split per asset, asset quantiles are split quantiles: they come from the same samples
    model = _model(cost_systemic_cv=0.3, cost_asset_cv=0.3)
    out, _ = _sample(_intensity(("x", "y", "z")), {"t": model}, n_samples=200)
    split = out["split"].damage_cost.transpose("split", ...).values
    asset = out["asset"].damage_cost.transpose("asset", ...).values
    np.testing.assert_allclose(split, asset)


def test_asset_types_zero_and_nan():
    # "t" is sampled, "zero" is not vulnerable (None), "unknown" has no model
    out, _ = _sample(_intensity(), {"t": _model(), "zero": None}, asset_type=("t", "zero", "unknown"))
    split = out["split"].damage_cost.sel(rcp="a", quantile=0.5).transpose("split", ...)
    np.testing.assert_allclose(split[0], [0, 5, 10])
    assert (split[1] == 0).all()
    assert split[2].isnull().all()
    totals = out["asset_type"].damage_cost.sel(rcp="a", quantile=0.5)
    assert totals.asset_type.values.tolist() == ["t", "unknown", "zero"]
    assert (totals.sel(asset_type="zero") == 0).all() and totals.sel(asset_type="unknown").isnull().all()


def test_key_namespace_separates_layers():
    models = {"t": _model(cost_asset_cv=0.3)}

    def asset_cost(namespace):
        out, metadata = _sample(_intensity(), models, n_samples=50, key_namespace=namespace)
        return out["asset"].damage_cost.values, metadata

    road, metadata = asset_cost("road")
    assert metadata["key_namespace"] == "road"
    np.testing.assert_array_equal(asset_cost("road")[0], road)
    # the same asset_id in another layer gets its own draws
    assert not np.allclose(asset_cost("rail")[0], road)
