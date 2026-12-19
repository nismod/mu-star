"""Tests for transport.census: jobs by district against census workplaces."""

import pandas as pd
import pytest

from transport.census import compare_jobs_by_district, scale_jobs_to_districts


def test_compare_jobs_by_district_shares_and_flags():
    zones = pd.DataFrame({"district": ["11", "11", "12", "13"], "jobs": [30.0, 30.0, 30.0, 10.0]})
    od = pd.DataFrame(
        {
            "origin_district": ["11", "12", "12", "13"],
            "destination_district": [11, 11, 12, 13],  # codes may be read as numbers
            "workers": [250.0, 250.0, 300.0, 200.0],
        }
    )
    out = compare_jobs_by_district(zones, od, tolerance=1.25).set_index("district")

    assert out.loc["11", "jobs_share"] == pytest.approx(0.6)
    assert out.loc["11", "census_share"] == pytest.approx(0.5)
    assert out.loc["11", "share_ratio"] == pytest.approx(1.2)
    assert not out.loc["11", "flagged"]
    # 13: 10% of jobs against 20% of census workplaces.
    assert out.loc["13", "share_ratio"] == pytest.approx(0.5)
    assert out.loc["13", "flagged"]


def test_scale_jobs_to_districts_matches_census_shares_and_keeps_total():
    zones = pd.DataFrame(
        {
            "district": ["11", "11", "12", "13", "14"],
            "jobs": [30.0, 30.0, 30.0, 10.0, 0.0],
            "jobs_C": [15.0, 30.0, 0.0, 10.0, 0.0],
            "jobs_model": [30.0, 30.0, 30.0, 10.0, 0.0],
        }
    )
    od = pd.DataFrame(
        {"destination_district": [11, 12, 13, 14], "workers": [250.0, 300.0, 200.0, 250.0]}
    )  # 14 has workplaces but no modelled jobs: left at zero, the others share its part
    scaled, factor = scale_jobs_to_districts(zones, od)
    assert scaled["jobs"].sum() == pytest.approx(100.0)
    by = scaled.groupby("district")["jobs"].sum()
    assert by["11"] / by["12"] == pytest.approx(250 / 300)
    assert by["13"] / by["12"] == pytest.approx(200 / 300)
    assert by["14"] == 0
    # The pattern within a district is kept, section columns included.
    assert scaled.loc[0, "jobs"] == scaled.loc[1, "jobs"]
    assert scaled.loc[1, "jobs_C"] == pytest.approx(30.0 * factor["11"])
    assert scaled["jobs_model"].tolist() == zones["jobs_model"].tolist()  # kept for the check
