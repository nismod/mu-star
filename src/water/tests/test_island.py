import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from shapely.geometry import box

from water.island import effective_area_km2, land_share_by_basin, non_potable_demand, run_case

COSTS = pd.Series(
    {
        "environmental_mrf": -100,
        "demand_municipal": -50,
        "reservoir": -5,
        "reservoir_reserve": -60,
        "interbasin_transfer": 1,
        "unlisted_intake": 2,
        "demand_non_potable": -20,
        "reservoir_potable_only": -30,
    }
)


def test_effective_area_meets_yield_or_adds_feeders():
    assert effective_area_km2({"local_area_km2": 5.0, "regulated_yield_mm3_per_year": 10.0}, 1.0) == 10.0
    assert effective_area_km2({"local_area_km2": 5.0, "regulated_yield_mm3_per_year": 2.0}, 1.0) == 5.0
    assert effective_area_km2({"local_area_km2": 5.0, "feeder_inflow_mm3_per_year": 4.0}, 2.0) == 7.0
    # A missing value is None in the network JSON.
    assert effective_area_km2({"local_area_km2": 5.0, "regulated_yield_mm3_per_year": None}, 1.0) == 5.0


def test_reservoir_fed_by_a_transfer_keeps_its_local_area():
    dam = {"local_area_km2": 5.0, "regulated_yield_mm3_per_year": 70.0}
    assert effective_area_km2(dam, 1.0, fed_by_transfer=True) == 5.0


def network():
    return {
        "basins": {"A": {"area_km2": 10.0}, "B": {"area_km2": 10.0}},
        "reservoirs": {
            "dam": {"basin": "A", "area_fraction": 0.5, "max_volume_m3": 1000.0, "initial_volume_m3": 1000.0}
        },
        "plants": {"wtp": {"intakes": ["dam"], "zones": ["town"], "max_flow_m3d": 100.0}},
        "transfers": {},
        "zones": {"town": {}},
        "unlisted_intakes": {"town": ["B"]},
        "reservoir_reserve_fraction": 0.3,
        "non_potable_cutoff_fraction": 0.3,
        "reservoir_minimum_fraction": 0.0,
    }


def case(failed=None):
    dates = pd.date_range("2024-01-01", periods=3, freq="MS", name="date")
    inflow = pd.DataFrame({"A": 0.0, "B": 0.0}, index=dates)
    demand = pd.DataFrame({"zone": "town", "date": dates, "surface_m3": 300.0, "borehole_m3": 30.0}).set_index(
        ["zone", "date"]
    )
    targets = pd.DataFrame({"A": 0.0, "B": 0.0}, index=dates)
    return run_case(network(), inflow, demand, targets, COSTS, failed, dates[1])


def test_reservoir_supplies_down_to_its_reserve_then_holds_back():
    monthly = case()
    # No runoff: 1000 m³ stored, 300 m³ reserve. Month 1 draws 300; month 2 starts above the
    # reserve and draws 300 (ending at 400); month 3 starts at 400 and draws 300, ending at 100.
    assert monthly.storage_dam_m3.tolist() == pytest.approx([700, 400, 100])
    assert monthly.delivered_town_m3.tolist() == pytest.approx([330, 330, 330])
    assert monthly.balance_residual_m3.abs().max() < 1e-6


def test_isolated_plant_leaves_its_zone_on_boreholes_for_the_outage_month():
    monthly = case("wtp")
    assert monthly.delivered_town_m3.tolist() == pytest.approx([330, 30, 330])
    assert monthly.unserved_town_m3.iloc[1] == pytest.approx(300)


def test_hard_minimum_stops_drawdown_within_the_month():
    dates = pd.date_range("2024-01-01", periods=3, freq="MS", name="date")
    settings = network() | {"reservoir_minimum_fraction": 0.5}
    zero = pd.DataFrame({"A": 0.0, "B": 0.0}, index=dates)
    demand = pd.DataFrame({"zone": "town", "date": dates, "surface_m3": 300.0, "borehole_m3": 30.0}).set_index(
        ["zone", "date"]
    )
    monthly = run_case(settings, zero, demand, zero, COSTS)
    assert monthly.storage_dam_m3.tolist() == pytest.approx([700, 500, 500])


def test_non_potable_demand_splits_reservoir_and_river_volumes():
    dates = pd.date_range("2023-01-01", "2023-12-01", freq="MS")
    use = pd.DataFrame(
        {
            "year": 2023,
            "use": ["agricultural", "agricultural", "industrial", "hydropower"],
            "source": ["reservoirs", "river_offtakes", "river_offtakes", "river_offtakes"],
            "volume_mm3": [30.0, 90.0, 10.0, 500.0],
        }
    )
    yields = {
        "dam": {"zone": "north", "yield_mm3_per_year": 2.0},
        "lake": {"zone": "west", "yield_mm3_per_year": 1.0},
    }
    zone_land = pd.Series({"north": 0.25, "west": 0.75})
    zone_basins = {"north": ["A"], "west": ["B", "C"]}
    monthly, demands = non_potable_demand(["agricultural", "industrial"], use, yields, zone_land, zone_basins, dates)
    annual = monthly.sum() / 1e6
    assert annual.reservoir_dam == pytest.approx(20)
    assert annual.reservoir_lake == pytest.approx(10)
    assert annual.rivers_north == pytest.approx(25)
    assert annual.rivers_west == pytest.approx(75)
    assert demands["rivers_west"] == {"zone": "west", "sources": ["river_B", "river_C"], "kind": "rivers"}
    assert monthly.rivers_north.iloc[1] / monthly.rivers_north.iloc[0] == pytest.approx(28 / 31)


def test_land_share_counts_class_area_by_basin(tmp_path):
    basins = gpd.GeoDataFrame(
        {"basin_id": ["A", "B"]}, geometry=[box(0, 0, 1000, 1000), box(1000, 0, 2000, 1000)], crs="EPSG:32740"
    ).set_index("basin_id")
    classes = np.full((10, 20), 10, dtype="uint8")
    classes[:, :15] = 40
    path = tmp_path / "land.tif"
    profile = {"driver": "GTiff", "width": 20, "height": 10, "count": 1, "dtype": "uint8", "crs": "EPSG:32740"}
    with rasterio.open(path, "w", transform=rasterio.transform.from_origin(0, 1000, 100, 100), **profile) as dst:
        dst.write(classes, 1)
    share = land_share_by_basin(path, 40, basins)
    assert share.to_dict() == pytest.approx({"A": 2 / 3, "B": 1 / 3})
