import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point, box

from water.inflows import environmental_flow, observed_storage


def test_environmental_flow_uses_complete_years_and_pastor_fractions():
    dates = pd.date_range("2000-01-01", "2001-06-01", freq="MS")
    # One complete year: wet Jan to Mar, dry otherwise; the partial 2001 must be ignored.
    depth = [3000 if d.month <= 3 else 300 for d in dates]
    depth[-1] = 1e9
    runoff = pd.DataFrame(
        {"date": dates, "basin_id": "A", "runoff_m3": [v * d.days_in_month for v, d in zip(depth, dates)]}
    )
    table = environmental_flow(runoff).set_index("month")
    assert table.mean_flow_m3_per_day.loc[1] == pytest.approx(3000)
    assert table.mean_flow_m3_per_day.loc[6] == pytest.approx(300)
    assert table.flow_regime.loc[1] == "high flow"
    assert table.flow_regime.loc[6] == "low flow"
    assert table.environmental_flow_m3_per_day.loc[6] == pytest.approx(0.6 * 300)
    assert (table.first_year.unique(), table.last_year.unique()) == ([2000], [2000])


def test_observed_storage_matches_digest_names_and_locates_basins():
    basins = gpd.GeoDataFrame(
        {"basin_id": ["E", "W"]}, geometry=[box(0, 0, 10, 10), box(10, 0, 20, 10)], crs="EPSG:32740"
    )
    reservoirs = gpd.GeoDataFrame(
        {"name": ["Midlands", "Bagatelle"], "basin": ["A or Z", "W"], "id": ["res_10", "res_11"]},
        geometry=[Point(5, 5), Point(15, 5)],
        crs="EPSG:32740",
    )
    levels = pd.DataFrame(
        {
            "reservoir_name": ["Midlands Dam", "Bagatelle Dam"],
            "capacity_m3": [25.5e6, 14.76e6],
            "date": pd.to_datetime(["2024-01-01", "2024-01-01"]),
            "mean_level_pct": [50.0, 100.0],
            "min_level_pct": [40.0, 90.0],
            "max_level_pct": [60.0, 100.0],
            "source": "Digest",
        }
    )
    storage = observed_storage(levels, reservoirs, basins).set_index("reservoir_name")
    assert storage.basin_id.to_dict() == {"Bagatelle Dam": "W", "Midlands Dam": "E"}
    assert storage.reservoir_id.to_dict() == {"Bagatelle Dam": "res_11", "Midlands Dam": "res_10"}
    assert storage.at["Midlands Dam", "mean_storage_m3"] == pytest.approx(12.75e6)
    assert storage.at["Midlands Dam", "min_storage_m3"] == pytest.approx(10.2e6)
