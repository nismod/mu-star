import pandas as pd
import pypsa
import pytest

from energy.connectivity import distribution_failures

GRID_FORMING_CARRIERS = ("thermal", "hydro")


def _feeders():
    """Substation S feeds d1 to d4 through a loop d1 - d2 - d3 and a spur d3 - d4; T feeds t1; d4 - t1 joins the
    two areas."""
    network = pypsa.Network()
    names = ["bus::S", "d1", "d2", "d3", "d4", "bus::T", "t1"]
    buses = pd.DataFrame({"v_nom": 11.0, "x": range(7), "y": 0.0}, index=names)
    network.import_components_from_dataframe(buses, "Bus")
    lines = pd.DataFrame(
        [
            ("anchor::S::osm", "bus::S", "d1", 0.01, "substation_anchor"),
            ("l12", "d1", "d2", 1.0, "osm"),
            ("l13", "d1", "d3", 1.0, "osm"),
            ("l23", "d2", "d3", 1.5, "osm"),
            ("l34", "d3", "d4", 1.0, "osm"),
            ("tie", "d4", "t1", 1.0, "osm"),
            ("anchor::T::osm", "bus::T", "t1", 0.01, "substation_anchor"),
        ],
        columns=["name", "bus0", "bus1", "length", "source"],
    ).set_index("name")
    network.import_components_from_dataframe(lines.assign(x=0.1), "Line")
    weights = pd.DataFrame(
        {
            "bus_id": names,
            "service_weight": [0.0, 0.1, 0.1, 0.2, 0.2, 0.0, 0.4],
            "area_bus_id": ["bus::S"] * 5 + ["bus::T"] * 2,
            "island": "mauritius",
        }
    )
    return network, weights


def test_distribution_lines_run_radially_cut_off_the_nodes_downstream_of_them():
    network, weights = _feeders()
    demand = {"peak": pd.Series({"mauritius": 100.0}), "average": pd.Series({"mauritius": 50.0})}

    table, not_joined, counts = distribution_failures(
        network.lines, network.generators, weights, demand, grid_forming_carriers=GRID_FORMING_CARRIERS
    )

    # l12 feeds d2 (10 MW) and l13 feeds d3 and d4 (40 MW), so l23, a longer route to d3, is open. The tie between
    # the areas is open too, and the build's connections fail with their substation, so they have no row.
    assert table["unmet_peak_mw"].to_dict() == pytest.approx(
        {"l12": 10.0, "l13": 40.0, "l23": 0.0, "l34": 20.0, "tie": 0.0}
    )
    assert table["in_service"].to_dict() == {"l12": True, "l13": True, "l23": False, "l34": True, "tie": False}
    assert table.at["l13", "unmet_average_mw"] == pytest.approx(20.0)
    assert table.at["tie", "area_bus_id"] == ""
    assert not_joined == {"peak": 0.0, "average": 0.0}
    assert counts == {"in_service": 3, "between_areas": 1, "connections_to_roads": 2, "within_substations": 0}

    # A 30 MW thermal plant at d4 keeps d4 supplied, and supplies 30 of the 40 MW downstream of l13.
    network.import_components_from_dataframe(
        pd.DataFrame({"bus": ["d4"], "p_nom": [30.0], "carrier": ["thermal"]}, index=["plant_d4"]), "Generator"
    )
    with_plant, _, _ = distribution_failures(
        network.lines, network.generators, weights, demand, grid_forming_carriers=GRID_FORMING_CARRIERS
    )
    assert with_plant.loc[["l13", "l34"], "unmet_peak_mw"].tolist() == pytest.approx([10.0, 0.0])


def test_a_failure_starts_from_the_supply_with_nothing_failed():
    network, weights = _feeders()
    demand = {"peak": pd.Series({"mauritius": 100.0}), "average": pd.Series({"mauritius": 50.0})}
    # With nothing failed, the transmission network supplies only half of S's area at peak.
    supplied = {"peak": pd.Series({"bus::S": 0.5, "bus::T": 1.0}), "average": pd.Series({"bus::S": 1.0})}

    table, _, _ = distribution_failures(
        network.lines,
        network.generators,
        weights,
        demand,
        grid_forming_carriers=GRID_FORMING_CARRIERS,
        supplied_share=supplied,
    )

    assert table.at["l13", "unmet_peak_mw"] == pytest.approx(20.0)
    assert table.at["l13", "unmet_average_mw"] == pytest.approx(20.0)


def test_lines_the_network_marks_as_out_of_service_stay_open():
    network, weights = _feeders()
    demand = {"peak": pd.Series({"mauritius": 100.0}), "average": pd.Series({"mauritius": 50.0})}
    network.lines["in_service"] = None
    network.lines.loc["l13", "in_service"] = False  # a normally open point
    network.lines.loc["l12", "in_service"] = True

    table, _, _ = distribution_failures(
        network.lines, network.generators, weights, demand, grid_forming_carriers=GRID_FORMING_CARRIERS
    )

    # With l13 open, S feeds d3 and d4 through l12 and l23.
    assert table["unmet_peak_mw"].to_dict() == pytest.approx(
        {"l12": 50.0, "l13": 0.0, "l23": 40.0, "l34": 20.0, "tie": 0.0}
    )
    assert table["in_service"].to_dict() == {"l12": True, "l13": False, "l23": True, "l34": True, "tie": False}
    # The network gives the state of l12 and l13; the analysis sets the others'.
    assert table["inferred_in_service"].to_dict() == {
        "l12": False,
        "l13": False,
        "l23": True,
        "l34": True,
        "tie": True,
    }


def test_a_transformer_fails_like_a_line_unless_it_is_within_a_substation():
    network, weights = _feeders()
    demand = {"peak": pd.Series({"mauritius": 100.0}), "average": pd.Series({"mauritius": 50.0})}
    # Transformer ts joins S's bus to a second bus of its substation, s2; transformer t4 feeds e1 from d4.
    transformers = pd.DataFrame(
        {"bus0": ["bus::S", "d4"], "bus1": ["s2", "e1"], "length": 0.0, "source": ""}, index=["ts", "t4"]
    )
    branches = pd.concat([network.lines[["bus0", "bus1", "length", "source"]], transformers])
    extra_nodes = pd.DataFrame(
        {"bus_id": ["s2", "e1"], "service_weight": [0.0, 0.1], "area_bus_id": "bus::S", "island": "mauritius"}
    )

    table, _, counts = distribution_failures(
        branches,
        network.generators,
        pd.concat([weights, extra_nodes], ignore_index=True),
        demand,
        grid_forming_carriers=GRID_FORMING_CARRIERS,
        substations={"bus::S": {"bus::S", "s2"}, "bus::T": {"bus::T"}},
    )

    # t4 cuts off e1 (10 MW), and l34 now d4 and e1 (30 MW); ts fails with substation S, so it has no row.
    assert table.loc[["t4", "l34"], "unmet_peak_mw"].tolist() == pytest.approx([10.0, 30.0])
    assert "ts" not in table.index
    assert counts["within_substations"] == 1
