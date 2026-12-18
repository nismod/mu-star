import runpy

import numpy as np
import pytest
import xarray as xr

from damages.output import finish, summary_table
from damages.tests.conftest import REPO

QUANTILES = [0.05, 0.5, 0.95]
LIKE = xr.DataArray(
    np.zeros((2, 2)), dims=("rcp", "return_period"), coords={"rcp": ["a", "b"], "return_period": [10.0, 100.0]}
)


def test_finish_and_summary():
    cost = LIKE.expand_dims(asset_type=["t"], quantile=QUANTILES).transpose(..., "quantile") + 1.0
    totals = xr.Dataset({"damage_cost": cost, "ead": cost.isel(return_period=0, drop=True)})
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
