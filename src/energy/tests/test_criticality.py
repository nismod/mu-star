import json
import math

import pandas as pd
import pypsa
import pytest

from energy.criticality import (
    build_criticality,
    estimated_run_hours,
    failure_assets,
    power_flow_failures,
    transmission_lines,
    transmission_model,
    unmet_demand,
)

SUPPLY_POINT_ISLANDS = pd.Series(
    {
        "bus::SUB_A": "mauritius",
        "bus::SUB_B": "mauritius",
        "bus::SUB_C": "mauritius",
        "asset::r1": "rodrigues",
        "asset::r2": "rodrigues",
    }
)


def _network():
    """Substations A - B - C on a 66 kV line, a thermal plant at A, a solar farm at C; two plants on Rodrigues.

    Each substation has an 11 kV bus, joined by a transformer to its 66 kV bus and by an 11 kV road line to the next
    substation's.
    """
    network = pypsa.Network()
    buses = pd.DataFrame(
        {
            "x": [57.0, 57.1, 57.2, 57.0, 57.1, 57.2, 63.40, 63.45],
            "y": [-20.0] * 6 + [-19.7, -19.7],
            "v_nom": [11.0] * 3 + [66.0] * 3 + [11.0] * 2,
            "region": ["mauritius"] * 6 + ["rodrigues"] * 2,
            "kind": ["substation"] * 3 + ["transformer"] * 3 + ["generator"] * 2,
            "asset_id": ["SUB_A", "SUB_B", "SUB_C", "", "", "", "r1", "r2"],
            "name": ["Alpha", "", "", "", "", "", "", ""],
        },
        index=["bus::SUB_A", "bus::SUB_B", "bus::SUB_C", "hv::A", "hv::B", "hv::C", "asset::r1", "asset::r2"],
    )
    network.import_components_from_dataframe(buses, "Bus")
    lines = pd.DataFrame(
        {
            "bus0": ["hv::A", "hv::B", "bus::SUB_A"],
            "bus1": ["hv::B", "hv::C", "bus::SUB_B"],
            "length": [10.0, 10.0, 12.0],
            "x": [1.0, 1.0, 1.0],
            "s_nom": [50.0, 50.0, 5.0],
            "source": ["provided_transmission", "provided_transmission", "osm"],
            "inferred": [False, False, True],  # the road line is estimated, as the build marks it
        },
        index=["ceb_ab", "ceb_bc", "road_ab"],
    )
    network.import_components_from_dataframe(lines, "Line")
    # Each substation's 66 kV and 11 kV buses are joined by a transformer, as the build joins them.
    transformers = pd.DataFrame(
        {
            "bus0": ["hv::A", "hv::B", "hv::C"],
            "bus1": ["bus::SUB_A", "bus::SUB_B", "bus::SUB_C"],
            "s_nom": 137.0,
            "x": 0.1,
        },
        index=["sub_a", "sub_b", "sub_c"],
    )
    network.import_components_from_dataframe(transformers, "Transformer")
    generators = pd.DataFrame(
        {
            "bus": ["bus::SUB_A", "bus::SUB_C", "asset::r1", "asset::r2"],
            "p_nom": [100.0, 10.0, 6.0, 6.0],
            "carrier": ["thermal", "solar", "thermal", "thermal"],
        },
        index=["thermal_a", "solar_c", "r1", "r2"],
    )
    network.import_components_from_dataframe(generators, "Generator")
    return network


def _line_circuits():
    return pd.DataFrame(
        {"route": ["R1", "R2"], "ends": ["A - B", "B - C"], "design_voltage_kv": [66, 66], "circuits": [1, 1]},
        index=pd.Index(["ceb_ab", "ceb_bc"], name="line_id"),
    )


def _demand(sub_c_mw=30.0):
    return pd.Series(
        {"bus::SUB_A": 10.0, "bus::SUB_B": 20.0, "bus::SUB_C": sub_c_mw, "asset::r1": 4.0, "asset::r2": 4.0}
    )


def test_model_rates_lines_by_circuits_and_puts_demand_on_the_transmission_buses():
    model = transmission_model(_network(), SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits())

    assert list(model.lines.index) == ["ceb_ab", "ceb_bc"]  # the 11 kV road line is a distribution line
    assert model.lines.at["ceb_ab", "s_nom"] == pytest.approx(math.sqrt(3) * 66 * 0.47)  # 149-AL1/24-ST1A
    assert model.lines.at["ceb_ab", "x"] == pytest.approx(0.41 * 10)
    assert model.supply_points["bus"].to_dict() == {
        "bus::SUB_A": "hv::A",
        "bus::SUB_B": "hv::B",
        "bus::SUB_C": "hv::C",
        "asset::r1": "island::rodrigues",
        "asset::r2": "island::rodrigues",
    }
    assert model.plants["bus"].to_dict() == {
        "thermal_a": "hv::A",
        "solar_c": "hv::C",
        "r1": "island::rodrigues",
        "r2": "island::rodrigues",
    }
    two_circuits = _line_circuits().assign(circuits=[2, 1])
    doubled = transmission_model(_network(), SUPPLY_POINT_ISLANDS, line_circuits=two_circuits)
    assert doubled.lines.at["ceb_ab", "s_nom"] == pytest.approx(2 * model.lines.at["ceb_ab", "s_nom"])
    assert doubled.lines.at["ceb_ab", "x"] == pytest.approx(model.lines.at["ceb_ab", "x"] / 2)


def test_model_needs_every_transmission_line_in_the_circuits_table():
    with pytest.raises(ValueError, match="missing \\['ceb_bc'\\]"):
        transmission_model(_network(), SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits().loc[["ceb_ab"]])
    # A table that also lists lines the network does not have, as CEB's table does for inferred-osm, is fine.
    other = pd.DataFrame(
        {"route": ["R9"], "ends": ["X - Y"], "design_voltage_kv": [66], "circuits": [1]},
        index=pd.Index(["other"], name="line_id"),
    )
    model = transmission_model(_network(), SUPPLY_POINT_ISLANDS, line_circuits=pd.concat([_line_circuits(), other]))
    assert list(model.lines.index) == ["ceb_ab", "ceb_bc"]


def test_model_takes_only_the_lines_above_max_radial_line_voltage_kv():
    network = _network()
    network.buses.loc[["hv::A", "hv::B", "hv::C"], "v_nom"] = 33.0
    line_types = {33: "149-AL1/24-ST1A 110.0"}

    # At the default of 35 kV, 33 kV lines are distribution lines, so Mauritius is one bus.
    radial = transmission_model(network, SUPPLY_POINT_ISLANDS, line_types=line_types)
    assert radial.lines.empty
    assert set(radial.supply_points["bus"]) == {"island::mauritius", "island::rodrigues"}
    meshed = transmission_model(network, SUPPLY_POINT_ISLANDS, line_types=line_types, max_radial_line_voltage_kv=22.0)
    assert list(meshed.lines.index) == ["ceb_ab", "ceb_bc"]


def test_model_without_a_circuits_table_joins_segments_between_substations_at_the_network_voltage():
    network = _network()
    network.buses.loc[["hv::A", "hv::B", "hv::C"], "v_nom"] = 45.0
    # B - C in two segments, joined at a bend where nothing else meets.
    bend = pd.DataFrame({"x": [57.15], "y": [-20.0], "v_nom": [45.0], "region": ["mauritius"]}, index=["hv::bend"])
    network.import_components_from_dataframe(bend, "Bus")
    network.lines.loc["ceb_bc", "bus1"] = "hv::bend"
    second = pd.DataFrame(
        {"bus0": ["hv::bend"], "bus1": ["hv::C"], "length": [5.0], "x": [1.0], "source": ["provided_transmission"]},
        index=["ceb_bc_2"],
    )
    network.import_components_from_dataframe(second, "Line")

    model = transmission_model(network, SUPPLY_POINT_ISLANDS, line_types={45: "149-AL1/24-ST1A 110.0"})

    assert model.lines["route"].to_dict() == {"ceb_ab": "ceb_ab", "ceb_bc": "ceb_bc", "ceb_bc_2": "ceb_bc"}
    assert model.lines["circuits"].tolist() == [1, 1, 1]
    assert model.lines.at["ceb_ab", "s_nom"] == pytest.approx(math.sqrt(3) * 45 * 0.47)
    assets = failure_assets(model, network).set_index("asset_id")
    assert assets.at["ceb_bc", "lines"] == ("ceb_bc", "ceb_bc_2")
    assert assets.at["SUB_B", "name"] == "SUB_B"
    assert unmet_demand(model, _demand(), lines=assets.at["ceb_bc", "lines"])["bus::SUB_C"] == pytest.approx(30.0)
    with pytest.raises(ValueError, match="no line type for the design voltages \\[45\\] kV"):
        transmission_model(network, SUPPLY_POINT_ISLANDS)


def test_demand_cut_off_from_thermal_and_hydro_plants_is_unmet():
    model = transmission_model(_network(), SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits())
    demand = _demand()

    assert unmet_demand(model, demand).sum() == pytest.approx(0.0)
    # C keeps only its solar farm, which cannot run without the grid.
    assert unmet_demand(model, demand, lines=("ceb_bc",)).to_dict() == pytest.approx(
        {"bus::SUB_A": 0.0, "bus::SUB_B": 0.0, "bus::SUB_C": 30.0, "asset::r1": 0.0, "asset::r2": 0.0}
    )
    with_solar = unmet_demand(model, demand, lines=("ceb_bc",), grid_forming_carriers=("thermal", "solar"))
    assert with_solar["bus::SUB_C"] == pytest.approx(20.0)
    # Losing B also cuts off C.
    assert unmet_demand(model, demand, buses=("hv::B",)).sum() == pytest.approx(50.0)
    # Losing the only thermal plant leaves Mauritius with the solar farm alone.
    assert unmet_demand(model, demand, plants=("thermal_a",)).sum() == pytest.approx(60.0)
    # Rodrigues has 6 MW left for 8 MW, shared between its two areas.
    rodrigues = unmet_demand(model, demand, plants=("r1",))
    assert rodrigues[["asset::r1", "asset::r2"]].tolist() == pytest.approx([1.0, 1.0])


def test_criticality_separates_unmet_demand_due_to_line_ratings():
    network = _network()
    model = transmission_model(network, SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits())
    network.buses.loc["bus::SUB_B", "name"] = "Bravo"
    assets = failure_assets(model, network, _line_circuits())

    assert assets.groupby("asset_type").size().to_dict() == {"plant": 4, "substation": 3, "transmission_line": 2}
    assert assets.set_index("asset_id").at["SUB_B", "name"] == "Bravo"
    assert assets.set_index("asset_id").at["R2", "lines"] == ("ceb_bc",)

    # Without the solar farm, A - B must carry 60 MW at peak: more than its 53.7 MVA. At average demand
    # (C at 30 MW) it carries 50 MW, within its rating, so the per-day value misses this shortfall.
    checked = assets[assets["asset_id"].isin(["SUB_B", "R2", "solar_c"])]  # fail only the components checked
    summary, by_area, intact = power_flow_failures(model, checked, _demand(sub_c_mw=40.0), _demand())

    row = summary.set_index("asset_id").loc["solar_c"]
    assert row["unmet_peak_mw"] == pytest.approx(60 - math.sqrt(3) * 66 * 0.47, abs=1e-3)
    assert row["unmet_peak_due_to_ratings_mw"] == pytest.approx(row["unmet_peak_mw"], abs=1e-3)
    assert row["unmet_mwh_per_day"] == pytest.approx(0.0, abs=1e-6)
    # Losing B - C cuts off C all day: 30 MW at average demand, 40 MW at peak.
    r2 = summary.set_index("asset_id").loc["R2", ["unmet_mwh_per_day", "unmet_peak_mw", "unmet_peak_due_to_ratings_mw"]]
    assert r2.tolist() == pytest.approx([24 * 30.0, 40.0, 0.0])
    assert intact["peak"].sum() == pytest.approx(0.0)
    assert intact["average"].sum() == pytest.approx(0.0)
    assert set(by_area.loc[by_area["asset_id"].eq("SUB_B"), "area_bus_id"]) == {"bus::SUB_B", "bus::SUB_C"}


def test_unmet_demand_of_a_failure_is_the_rise_in_the_total():
    network = _network()
    network.generators.loc["thermal_a", "p_nom"] = 45.0  # with the 10 MW solar farm, 5 MW short of 60 MW
    model = transmission_model(network, SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits())
    assets = failure_assets(model, network, _line_circuits())

    summary, _, intact = power_flow_failures(model, assets[assets["asset_id"].eq("R2")], _demand(), _demand())

    assert intact["peak"].sum() == pytest.approx(5.0)
    # Losing B - C cuts off C (30 MW; its solar farm cannot run alone) and leaves A and B 45 MW for 30 MW, so the
    # total rises by 25 MW, wherever the power flow shed the 5 MW with nothing failed.
    assert summary.set_index("asset_id").at["R2", "unmet_peak_mw"] == pytest.approx(25.0)


def _inputs(tmp_path, network=None):
    """Write the network (``_network`` unless given), circuits, weights and demand levels; return them as
    build_criticality arguments.

    Each supply point is a node of its own service area, so the 11 kV road line between A and B joins two areas.
    """
    (network or _network()).export_to_netcdf(tmp_path / "network.nc")
    _line_circuits().reset_index().to_csv(tmp_path / "circuits.csv", index=False)
    shares = [10 / 60, 20 / 60, 30 / 60, 0.5, 0.5]
    weights = pd.DataFrame(
        {"bus_id": SUPPLY_POINT_ISLANDS.index, "island": SUPPLY_POINT_ISLANDS.to_numpy(), "service_weight": shares}
    )
    weights.to_csv(tmp_path / "weights.csv", index=False)
    weights.assign(area_bus_id=SUPPLY_POINT_ISLANDS.index).to_csv(tmp_path / "nodes.csv", index=False)
    levels = pd.DataFrame(
        {
            "level": ["peak", "peak", "average", "average"],
            "island": ["mauritius", "rodrigues", "mauritius", "rodrigues"],
            "demand_mw": [60.0, 8.0, 40.0, 5.0],
        }
    )
    levels.to_csv(tmp_path / "levels.csv", index=False)
    return {
        "network_path": tmp_path / "network.nc",
        "substation_weights_path": tmp_path / "weights.csv",
        "node_weights_path": tmp_path / "nodes.csv",
        "demand_levels_path": tmp_path / "levels.csv",
    }


def test_build_criticality_writes_the_tables_and_metadata(tmp_path):
    inputs = _inputs(tmp_path)

    outputs = build_criticality(
        **inputs,
        line_circuits_path=tmp_path / "circuits.csv",
        output_dir=tmp_path / "criticality",
    )

    summary = pd.read_csv(outputs.criticality).set_index("asset_id")
    assert list(summary.columns) == [
        "asset_type",
        "name",
        "island",
        "inferred",
        "line_ids",
        "unmet_mwh_per_day",
        "unmet_peak_mw",
        "unmet_peak_due_to_ratings_mw",
        "in_service",
        "inferred_in_service",
        "method",
    ]
    assert summary.groupby(["asset_type", "method"]).size().to_dict() == {
        ("distribution_line", "connectivity"): 1,
        ("plant", "power_flow"): 4,
        ("substation", "power_flow"): 3,
        ("transmission_line", "power_flow"): 2,
    }
    # Substations, transmission lines, plants, then distribution lines.
    assert list(summary["asset_type"].drop_duplicates()) == [
        "substation",
        "transmission_line",
        "plant",
        "distribution_line",
    ]
    assert summary.at["SUB_A", "name"] == "Alpha"
    # Losing B - C cuts off C: 30 MW at peak and 20 MW at average demand.
    assert summary.at["R2", "unmet_peak_mw"] == pytest.approx(30.0)
    assert summary.at["R2", "unmet_mwh_per_day"] == pytest.approx(24 * 20.0)
    # The road line between two areas is open, so it cuts off nothing; the power flow does not rate it.
    road = summary.loc["road_ab"]
    assert (road["unmet_peak_mw"], road["in_service"]) == (0.0, False)
    assert math.isnan(road["unmet_peak_due_to_ratings_mw"])
    # The network marks the road line as estimated and gives no line's state, so the analysis set every line's.
    assert summary["inferred"].to_dict() == {asset: asset == "road_ab" for asset in summary.index}
    assert summary.loc[["R1", "R2", "road_ab"], "inferred_in_service"].tolist() == [True, True, True]
    assert summary.loc[["SUB_A", "thermal_a"], "inferred_in_service"].isna().all()
    assert summary.loc[summary["method"].eq("power_flow"), "in_service"].all()
    by_area = pd.read_csv(outputs.by_area)
    assert list(by_area.columns) == ["asset_id", "area_bus_id", "area_name", "unmet_mwh_per_day", "unmet_peak_mw"]
    # Areas take the name the network gives their substation, or the substation's id.
    assert by_area.set_index(["asset_id", "area_bus_id"]).loc[("SUB_A", "bus::SUB_A"), "area_name"] == "Alpha"
    assert set(by_area.loc[by_area["asset_id"].eq("R2"), "area_name"]) == {"SUB_C"}
    metadata = json.loads(outputs.metadata.read_text())
    assert metadata["unmet_with_nothing_failed"] == {"unmet_mwh_per_day": 0.0, "unmet_peak_mw": 0.0}
    assert metadata["max_radial_line_voltage_kv"] == 35.0
    assert metadata["power_flow"] == {"buses": 4, "line_segments": 2, "transformers": 0}
    assert metadata["warnings"] == []
    ratings = pd.read_csv(outputs.line_ratings)
    assert list(ratings.columns) == [
        "line_id",
        "asset_id",
        "design_voltage_kv",
        "circuits",
        "nominal_voltage_kv",
        "rating_mva",
        "inferred_rating",
    ]
    assert ratings["asset_id"].tolist() == ["R1", "R2"]
    assert ratings["inferred_rating"].tolist() == [True, True]


def test_transmission_lines_stop_when_max_radial_line_voltage_kv_takes_in_distribution_lines():
    network = _network()

    assert list(transmission_lines(network, 35.0).index) == ["ceb_ab", "ceb_bc"]
    assert transmission_lines(network, 70.0).empty  # a warning in build_criticality
    # Below 11 kV the road line would enter the power flow.
    with pytest.raises(ValueError, match="puts 1 of the estimated distribution network's lines into the power flow"):
        transmission_lines(network, 10.0)


def test_run_time_estimate_grows_with_the_network():
    # Mauritius: 59 buses and 85 failures, well under an hour; a network of 10,000 buses with 20,000 components
    # would take thousands of hours.
    assert estimated_run_hours(59, 85) < 0.01
    assert estimated_run_hours(10_000, 20_000) == pytest.approx(2 * 20_001 * 4.0 * 10**1.9 / 3600)
    assert estimated_run_hours(10_000, 20_000) > 1_000


def test_model_keeps_the_ratings_and_reactances_the_network_gives():
    network = _network()
    network.lines["s_nom_inferred"] = [False, True, True]  # ceb_ab, ceb_bc, road_ab
    network.lines["x_inferred"] = [False, True, True]

    model = transmission_model(network, SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits())

    assert model.lines.at["ceb_ab", "s_nom"] == pytest.approx(50.0)
    assert model.lines.at["ceb_bc", "s_nom"] == pytest.approx(math.sqrt(3) * 66 * 0.47)  # the default
    assert model.lines["inferred_rating"].to_dict() == {"ceb_ab": False, "ceb_bc": True}
    assert model.lines["x"].to_dict() == pytest.approx({"ceb_ab": 1.0, "ceb_bc": 0.41 * 10})  # given, default
    # A line given by its PyPSA type, as in PyPSA-Earth's networks, takes the type's reactance.
    network.lines.loc["ceb_ab", ["type", "x"]] = ["243-AL1/39-ST1A 110.0", 0.0]
    model = transmission_model(network, SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits())
    assert model.lines.at["ceb_ab", "x"] == pytest.approx(0.39 * 10)
    network.lines.loc["ceb_ab", "s_nom"] = 0.0
    with pytest.raises(ValueError, match="need a rating \\(s_nom, MVA\\) above zero: \\['ceb_ab'\\]"):
        transmission_model(network, SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits())


def _two_voltage_network():
    """``_network`` with its thermal plant at a 132 kV power station, joined to substation A by a 132 kV line and a
    132/66 kV transformer at A, and a second thermal plant behind its own step-up transformer at the power station."""
    network = _network()
    buses = pd.DataFrame(
        {
            "x": [57.0, 56.9, 56.9],
            "y": [-20.0, -20.0, -20.0],
            "v_nom": [132.0, 132.0, 11.0],
            "region": ["mauritius"] * 3,
            "kind": ["transformer", "generator", "generator"],
            "asset_id": ["", "PS", "PS2"],
        },
        index=["hv132::A", "hv132::PS", "gen::PS2"],
    )
    network.import_components_from_dataframe(buses, "Bus")
    line = pd.DataFrame(
        {
            "bus0": ["hv132::PS"],
            "bus1": ["hv132::A"],
            "length": [10.0],
            "x": [1.0],
            "source": ["provided_transmission"],
        },
        index=["ceb_ps_a"],
    )
    network.import_components_from_dataframe(line, "Line")
    transformers = pd.DataFrame(
        {
            "bus0": ["hv132::A", "gen::PS2"],
            "bus1": ["hv::A", "hv132::PS"],
            "s_nom": [100.0, 50.0],
            "x": [0.1, 0.1],
            "name": ["A 132/66 kV", "PS2 step-up"],
        },
        index=["tx_a", "tx_ps2"],
    )
    network.import_components_from_dataframe(transformers, "Transformer")
    network.generators.loc["thermal_a", "bus"] = "hv132::PS"
    plant = pd.DataFrame({"bus": ["gen::PS2"], "p_nom": [20.0], "carrier": ["thermal"]}, index=["thermal_ps2"])
    network.import_components_from_dataframe(plant, "Generator")
    return network


def test_power_flow_joins_voltages_through_transformers():
    network = _two_voltage_network()

    model = transmission_model(network, SUPPLY_POINT_ISLANDS)

    assert sorted(model.lines.index) == ["ceb_ab", "ceb_bc", "ceb_ps_a"]
    assert list(model.transformers.index) == ["tx_a"]  # the step-up transformer has a side below the setting
    assert model.supply_points.at["bus::SUB_A", "bus"] == "hv::A"  # the lower of A's two voltages
    assert model.plants.loc[["thermal_a", "thermal_ps2"], "bus"].tolist() == ["hv132::PS", "hv132::PS"]
    demand = _demand()
    assert unmet_demand(model, demand).sum() == pytest.approx(0.0)
    # Without the transformer, A, B and C keep only the solar farm, which cannot run alone.
    assert unmet_demand(model, demand, transformers=("tx_a",)).sum() == pytest.approx(60.0)

    assets = failure_assets(model, network).set_index("asset_id")
    assert assets.at["tx_a", "asset_type"] == "transmission_transformer"
    assert assets.at["tx_a", "name"] == "A 132/66 kV"
    assert assets.at["SUB_A", "buses"] == ("hv132::A", "hv::A")
    # Losing substation A takes both of its buses, so B and C are cut off too.
    assert unmet_demand(model, demand, buses=assets.at["SUB_A", "buses"]).sum() == pytest.approx(60.0)
    checked = assets.loc[["tx_a", "thermal_a"]].reset_index()
    summary, _, _ = power_flow_failures(model, checked, demand, demand)
    assert summary.set_index("asset_id")["unmet_peak_mw"].to_dict() == pytest.approx({"tx_a": 60.0, "thermal_a": 30.0})


def test_power_flow_needs_the_rating_and_reactance_of_its_transformers():
    network = _two_voltage_network()
    # A transformer given by its PyPSA type takes the type's rating and reactance.
    network.transformers.loc["tx_a", ["type", "s_nom", "x"]] = ["63 MVA 110/10 kV", 0.0, 0.0]
    assert transmission_model(network, SUPPLY_POINT_ISLANDS).transformers.at["tx_a", "s_nom"] == pytest.approx(63.0)
    network.transformers.loc["tx_a", ["type", "s_nom"]] = ["", 0.0]
    with pytest.raises(ValueError, match="need a rating \\(s_nom, MVA\\) above zero: \\['tx_a'\\]"):
        transmission_model(network, SUPPLY_POINT_ISLANDS)
    network.lines.loc["ceb_ps_a", "bus1"] = "hv::A"  # a 132 kV line ending on a 66 kV bus
    with pytest.raises(ValueError, match="joins buses of different voltages"):
        transmission_model(network, SUPPLY_POINT_ISLANDS)


def test_a_substation_on_an_island_that_is_one_bus_takes_out_its_own_demand_and_plants():
    network = _network()
    # At 70 kV no line is above the setting, so Mauritius is one bus.
    model = transmission_model(network, SUPPLY_POINT_ISLANDS, max_radial_line_voltage_kv=70.0)
    assets = failure_assets(model, network).set_index("asset_id")
    assert assets.at["SUB_B", "points"] == ("bus::SUB_B",)
    assert assets.at["SUB_A", "plants"] == ("thermal_a",)

    summary, _, _ = power_flow_failures(model, assets.loc[["SUB_A", "SUB_B"]].reset_index(), _demand(), _demand())

    # Losing B loses B's own 20 MW. Losing A also loses Mauritius's only thermal plant, and the solar farm at C cannot
    # run alone.
    assert summary.set_index("asset_id")["unmet_peak_mw"].to_dict() == pytest.approx({"SUB_A": 60.0, "SUB_B": 20.0})


def test_power_flow_solves_an_island_that_is_one_bus_with_many_plants():
    network = _network()
    names = [f"pv_{number}" for number in range(25)]
    rooftops = pd.DataFrame({"bus": "bus::SUB_B", "p_nom": 1.0, "carrier": "solar"}, index=names)
    network.import_components_from_dataframe(rooftops, "Generator")
    # At 70 kV, Mauritius is one bus with 27 plants, more than the 20 attached components that PyPSA 0.30 handles on
    # one bus next to buses with fewer.
    model = transmission_model(network, SUPPLY_POINT_ISLANDS, max_radial_line_voltage_kv=70.0)

    assert unmet_demand(model, _demand()).sum() == pytest.approx(0.0)


def test_lines_the_network_marks_as_out_of_service_carry_no_flow():
    network = _network()
    network.lines["in_service"] = [True, False, None]  # B - C is open; the road line's state is not given

    model = transmission_model(network, SUPPLY_POINT_ISLANDS, line_circuits=_line_circuits())

    assert list(model.lines.index) == ["ceb_ab"]
    assert "hv::C" in model.buses.index  # the open line's bus stays, cut off
    # C is cut off with only its solar farm, which cannot run alone.
    assert unmet_demand(model, _demand())["bus::SUB_C"] == pytest.approx(30.0)
    assets = failure_assets(model, network, _line_circuits()).set_index("asset_id")
    assert assets.at["R1", "inferred_in_service"] == False  # noqa: E712, the network gives A - B's state


def test_a_distribution_transformer_fails_alone_and_a_substations_transformer_with_the_substation(tmp_path):
    network = _network()
    # Substation A also has a 6.6 kV bus, joined to its 11 kV bus by transformer t_a; an 11 kV feeder from A ends at a
    # transformer, t_d1, to a 6.6 kV node.
    buses = pd.DataFrame(
        {"x": 57.0, "y": [-20.01, -20.02, -20.02], "v_nom": [6.6, 11.0, 6.6], "region": "mauritius"},
        index=["lv::A", "d1", "lv::d1"],
    )
    network.import_components_from_dataframe(buses, "Bus")
    feeder = pd.DataFrame(
        {"bus0": ["bus::SUB_A"], "bus1": ["d1"], "length": [1.0], "x": [0.4], "s_nom": [5.0], "source": ["osm"]},
        index=["feeder_a"],
    )
    network.import_components_from_dataframe(feeder, "Line")
    step_down = pd.DataFrame(
        {"bus0": ["bus::SUB_A", "d1"], "bus1": ["lv::A", "lv::d1"], "s_nom": 1.0, "x": 0.1, "name": ["", "D1"]},
        index=["t_a", "t_d1"],
    )
    network.import_components_from_dataframe(step_down, "Transformer")
    inputs = _inputs(tmp_path, network)
    # A's 10 MW at peak: 4 MW at its 11 kV bus, 2 MW at its 6.6 kV bus and 4 MW beyond the feeder's transformer.
    nodes = pd.read_csv(inputs["node_weights_path"])
    nodes.loc[nodes["bus_id"].eq("bus::SUB_A"), "service_weight"] = 4 / 60
    a_nodes = pd.DataFrame(
        {
            "bus_id": ["lv::A", "d1", "lv::d1"],
            "island": "mauritius",
            "service_weight": [2 / 60, 0.0, 4 / 60],
            "area_bus_id": "bus::SUB_A",
        }
    )
    pd.concat([nodes, a_nodes]).to_csv(inputs["node_weights_path"], index=False)

    outputs = build_criticality(
        **inputs, line_circuits_path=tmp_path / "circuits.csv", output_dir=tmp_path / "criticality"
    )

    summary = pd.read_csv(outputs.criticality).set_index("asset_id")
    failed = summary.loc[["feeder_a", "t_d1"]]
    assert failed["asset_type"].tolist() == ["distribution_line", "distribution_transformer"]
    assert failed["method"].tolist() == ["connectivity", "connectivity"]
    assert failed["unmet_peak_mw"].tolist() == pytest.approx([4.0, 4.0])
    assert summary.at["t_d1", "name"] == "D1"
    assert pd.isna(summary.at["t_d1", "line_ids"])  # a transformer has no line segments
    assert "t_a" not in summary.index  # within substation A, so it fails with A
    metadata = json.loads(outputs.metadata.read_text())
    assert metadata["distribution_network"]["within_substations"] == 1
    assert metadata["warnings"] == []
