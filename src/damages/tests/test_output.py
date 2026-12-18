import runpy

import numpy as np
import pyarrow as pa
import pytest
import xarray as xr

from damages.output import combine, filled, finish, summary_table
from damages.tests.conftest import REPO

QUANTILES = [0.05, 0.5, 0.95]
LIKE = xr.DataArray(
    np.zeros((2, 2)), dims=("rcp", "return_period"), coords={"rcp": ["a", "b"], "return_period": [10.0, 100.0]}
)


def test_filled():
    ds = filled("split", "split", [3, 4], LIKE, QUANTILES, 0.0)
    assert set(ds.data_vars) == {"damage_fraction", "damage_cost", "ead"}
    assert ds.damage_cost.dims == ("split", "rcp", "return_period", "quantile")
    assert ds.ead.dims == ("split", "rcp", "quantile")
    assert (ds.damage_cost == 0).all()
    assert set(filled("asset", "asset_id", ["x"], LIKE, QUANTILES, 0.0).data_vars) == {"damage_cost", "ead"}
    assert filled("asset", "asset_id", [], LIKE, QUANTILES, np.nan).sizes["asset_id"] == 0


def test_combine_fills_missing_entities_with_nan():
    one = filled("asset", "asset_id", ["z"], LIKE, QUANTILES, 1.0).assign_coords(extra=("asset_id", [9]))
    two = filled("asset", "asset_id", ["x"], LIKE, QUANTILES, 2.0)
    template = filled("asset", "asset_id", [], LIKE, QUANTILES, np.nan)
    combined = combine([one, two], "asset_id", ["x", "y", "z"], template)
    assert combined.damage_cost.sel(rcp="a", return_period=10.0, quantile=0.5).values.tolist()[::2] == [2.0, 1.0]
    assert combined.sel(asset_id="y").to_dataarray().isnull().all()
    assert "extra" not in combined.coords
    assert combine([], "asset_id", ["x"], template).to_dataarray().isnull().all()


def test_finish_and_summary():
    totals = filled("asset_type", "asset_type", ["t"], LIKE, QUANTILES, 1.0)
    totals = finish(
        totals,
        "asset_type",
        ["rcp"],
        {"n_assets": [2], "status": np.array(["calculated"]), "currency": np.array(["usd"])},
    )
    assert totals.return_period.attrs["units"] == "years"
    assert totals.damage_cost.attrs["long_name"].startswith("Direct damage")

    table = summary_table(totals, layer="road", peril="flood")
    assert len(table) == 2 * 2 + 2  # damage cost by rcp and return period, plus EAD by rcp
    assert table.columns[:2].tolist() == ["layer", "peril"]
    assert {"q_5", "q_50", "q_95", "n_assets", "currency"} <= set(table.columns)
    assert table.loc[table.metric == "ead", "return_period"].isna().all()


def test_empty_summary_table():
    from damages.output import empty_summary_table

    table = empty_summary_table()
    assert table.empty
    assert {"layer", "peril", "subperil", "source", "metric", "asset_type", "return_period"} <= set(table.columns)


def test_summary_path_labels_include_source():
    labels = runpy.run_path(str(REPO / "workflow" / "1-damage" / "damage_summary.py"))["labels_from_path"]
    assert labels("data/results/damage/layer-road/rp/peril-flood/subperil-pluvial/source-jba/damage.zarr") == {
        "layer": "road",
        "peril": "flood",
        "subperil": "pluvial",
        "source": "jba",
    }
    with pytest.raises(ValueError, match="source"):
        labels("data/results/damage/layer-road/rp/peril-flood/subperil-pluvial/damage.zarr")


def test_exposure_batches_hold_whole_features():
    whole_features = runpy.run_path(str(REPO / "workflow" / "1-damage" / "damage_exposure.py"))["whole_features"]
    ids = [["a", "a", "b"], ["b", "b"], ["b", "c"], [], ["c", "d"]]
    batches = [pa.record_batch({"asset_id": pa.array(b, pa.string())}) for b in ids]
    out = [b.column("asset_id").to_pylist() for b in whole_features(iter(batches), "asset_id")]
    assert out == [["a", "a"], ["b", "b", "b", "b"], ["c", "c"], ["d"]]
