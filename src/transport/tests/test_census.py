"""Tests for transport.census: jobs by district against census workplaces."""

import pandas as pd
import pytest

from transport.census import compare_jobs_by_district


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
