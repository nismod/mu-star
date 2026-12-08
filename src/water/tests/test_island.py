import pandas as pd
import pytest

from water.island import effective_area_km2, run_case

COSTS = pd.Series(
    {
        "environmental_mrf": -100,
        "demand_municipal": -50,
        "reservoir": -5,
        "reservoir_reserve": -60,
        "interbasin_transfer": 1,
        "unlisted_intake": 2,
    }
)


def test_effective_area_meets_yield_or_adds_feeders():
    assert effective_area_km2({"local_area_km2": 5.0, "regulated_yield_mm3_per_year": 10.0}, 1.0) == 10.0
    assert effective_area_km2({"local_area_km2": 5.0, "regulated_yield_mm3_per_year": 2.0}, 1.0) == 5.0
    assert effective_area_km2({"local_area_km2": 5.0, "feeder_inflow_mm3_per_year": 4.0}, 2.0) == 7.0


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
