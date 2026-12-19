"""Tests for transport.open_stats: tiny in-memory fixtures, no network."""

import numpy as np
import pandas as pd
import pytest

from transport import open_stats as os_


def grid(rows):
    width = max(len(r) for r in rows)
    return pd.DataFrame([list(r) + [np.nan] * (width - len(r)) for r in rows])


def edu_grid(title, rows):
    return grid([["Back"], [title], ["District", "Total"], *rows, ["Table 999 - next"]])


def test_parse_district_total_and_build_enrolment():
    rows = [[d, 2] for d in os_.MAURITIUS_DISTRICTS]
    rows += [["Island of Mauritius", 18], ["Island of Rodrigues", 3], ["Republic  of  Mauritius", 21]]
    schools = {
        lvl: os_.parse_district_total(edu_grid("Table 120 - x", rows), "Table 120") for lvl in ("primary", "secondary")
    }
    enrol_rows = [[d, 100] for d in os_.MAURITIUS_DISTRICTS] + [
        ["Island of Mauritius", 900],
        ["Island of Rodrigues", 50],
    ]
    enrol = {lvl: os_.parse_district_total(edu_grid("Table 122", enrol_rows), "Table 122") for lvl in schools}
    out = os_.build_enrolment(schools, enrol, 2025, {"primary": "p", "secondary": "s"})
    assert len(out) == 20
    assert out["enrolment"].sum() == 2 * 950
    assert set(out["island"]) == {"mauritius", "rodrigues"}
    enrol["primary"]["Island of Mauritius"] = 901
    with pytest.raises(ValueError, match="published"):
        os_.build_enrolment(schools, enrol, 2025, {"primary": "p", "secondary": "s"})


def test_parse_district_total_missing_district():
    with pytest.raises(ValueError, match="missing"):
        os_.parse_district_total(edu_grid("Table 120", [["Port Louis", 1]]), "Table 120")


def passenger_grid():
    head = ["Year", "Arrivals in Rodrigues", None, None, "Departures from Rodrigues"]
    return grid(
        [
            ["Back"],
            ["Table 2a - Passenger traffic between Islands of Mauritius and Rodrigues, 2014-2015"],
            head,
            ["2014", 10, 5, 5, 11],
            ["2015 2", 20, 10, 10, 19],
            ["1 Includes residents and non-residents"],
            ["Table 2b - Passenger traffic between Islands of Rodrigues and Reunion, 2015"],
            head,
            [2015, 2, 1, 1, 3],
        ]
    )


def test_parse_rodrigues_passenger_blocks():
    out = os_.parse_rodrigues_passenger_blocks(passenger_grid())
    assert out["2a"]["arrivals_in_rodrigues"].tolist() == [10, 20]
    assert out["2a"]["year"].tolist() == [2014, 2015]
    assert out["2b"]["departures_from_rodrigues"].tolist() == [3]


def mode_grid():
    return grid(
        [
            ["Back"],
            ["Table 20 - Monthly passenger arrivals by mode of transport and sex, 2025"],
            [None],
            ["Month", "Air", None, None, "Sea", None, None, "Total"],
            [None, "Male", "Female", "Both Sexes", "Male", "Female", "Both Sexes", "Male", "Female", "Both Sexes"],
            ["January", 1, 1, 2, 0, 0, 0, 1, 1, 2],
            ["YEAR", 5, 5, 10, 1, 1, 2, 6, 6, 12],
        ]
    )


def test_parse_rodrigues_mode_year():
    assert os_.parse_rodrigues_mode_year(mode_grid()) == {"year": 2025, "air": 10, "sea": 2, "total": 12}


def exports_grid():
    return grid(
        [
            ["Table 30 - Export ... 2024 - 2025"],
            [None],
            ["Commodity", "Unit", 2024, 2025.0],
            ["Cattle", "Unit", 5, 6],
            ["Frozen octopus", "Tonnes", 100, 200],
            ["Honey", "Kg", 2500, "…"],
            ["1 footnote"],
        ]
    )


def test_exports_and_tonnes():
    ex = os_.parse_rodrigues_exports(exports_grid())
    assert len(ex) == 5  # the '...' cell is skipped
    assert os_.to_tonnes(2500, "Kg") == 2.5
    assert os_.to_tonnes(3, "Tonnes") == 3
    assert os_.to_tonnes(3, "Unit") is None
    traffic = os_.build_traffic(
        passenger_grid(),
        os_.parse_rodrigues_mode_year(mode_grid()),
        os_.parse_rodrigues_mode_year(mode_grid()),
        ex,
        {"tourism": "t", "rodrigues": "r"},
    )
    assert list(traffic.columns) == os_.TRAFFIC_COLUMNS
    freight = traffic[traffic["freight_t"] != ""]
    assert set(freight["commodity"]) == {"frozen octopus", "honey"}  # cattle counted in units: omitted
    assert freight.loc[freight["commodity"] == "honey", "freight_t"].iloc[0] == 2.5
    pax = traffic[(traffic["from_island"] == "mauritius") & (traffic["to_island"] == "rodrigues")]
    assert pax["passengers"].tolist() == [10, 20]
