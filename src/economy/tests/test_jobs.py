"""Jobs per H3 cell from a toy BHM model output in the real file format."""

import h3
import pandas as pd
import pytest

from economy.jobs import allocate_jobs, build_employment, parse_census_employment, read_model_output

# Two resolution-9 cells in one resolution-8 parent, and one in another.
PARENT_A = h3.latlng_to_cell(-20.16, 57.50, 8)
PARENT_B = h3.latlng_to_cell(-20.30, 57.55, 8)
A1, A2 = sorted(h3.cell_to_children(PARENT_A, 9))[:2]
B1 = sorted(h3.cell_to_children(PARENT_B, 9))[0]


def _section_rows(section, values, std):
    """Rows of one section as the model writes them: osm_<X>_var, y_total_var, y_std_var."""
    cells = list(values)
    return pd.DataFrame(
        {
            "h3_id": cells,
            "geometry": [b"\x00"] * len(cells),
            "y_total_var": [values[c] for c in cells],
            "y_std_var": [std] * len(cells),
            "std_frac": [0.1] * len(cells),
            f"osm_{section}_var": [values[c] for c in cells],
        }
    )


@pytest.fixture
def per_section(tmp_path):
    """One folder per section, as in the macle run."""
    _section_rows("C", {A1: 30.0, A2: 10.0, B1: 60.0}, 2.0).to_parquet(tmp_path / "c.parquet")
    (tmp_path / "C").mkdir()
    (tmp_path / "c.parquet").rename(tmp_path / "C" / "MUS_output.parquet")
    (tmp_path / "I").mkdir()
    _section_rows("I", {B1: 5.0}, 1.0).to_parquet(tmp_path / "I" / "MUS_output.parquet")
    return tmp_path


@pytest.fixture
def stacked(tmp_path):
    """Every section in one file (rows of each section, other sections null)."""
    rows = pd.concat(
        [_section_rows("C", {A1: 30.0, A2: 10.0, B1: 60.0}, 2.0), _section_rows("I", {B1: 5.0}, 1.0)],
        ignore_index=True,
    )
    path = tmp_path / "MUS_output.parquet"
    rows.to_parquet(path)
    return path


@pytest.mark.parametrize("layout", ["per_section", "stacked"])
def test_read_model_output_layouts_agree(layout, request):
    activity = read_model_output(request.getfixturevalue(layout)).set_index("h3_index")
    assert activity.loc[A1, "output_C"] == 30.0
    assert activity.loc[B1, "output_I"] == 5.0
    assert activity.loc[A1, "output_I"] == 0.0
    # Standard deviations stay with their own section.
    assert activity.loc[B1, "output_std_C"] == pytest.approx(2.0)
    assert activity.loc[B1, "output_std_I"] == pytest.approx(1.0)
    assert activity.loc[A1, "output_std_I"] == 0.0


def test_allocate_jobs_by_output_share(stacked):
    activity = read_model_output(stacked)
    employment = pd.Series({"A": 1000.0, "C": 200.0, "I": 50.0})
    cells, summary = allocate_jobs(activity, employment, resolution=8)
    cells = cells.set_index("h3_index")

    # C: 40% of output in parent A (30 + 10 of 100), 60% in parent B.
    assert cells.loc[PARENT_A, "jobs_C"] == pytest.approx(80.0)
    assert cells.loc[PARENT_B, "jobs_C"] == pytest.approx(120.0)
    assert cells.loc[PARENT_B, "jobs_I"] == pytest.approx(50.0)
    assert cells["jobs"].sum() == pytest.approx(250.0)

    # A has employment but is not modelled: no jobs, and the summary says so.
    a = summary.set_index("section").loc["A"]
    assert a["jobs_allocated"] == 0.0
    assert "not modelled" in a["note"]


def test_allocate_jobs_rejects_coarser_output(stacked):
    activity = read_model_output(stacked)
    with pytest.raises(ValueError, match="coarser"):
        allocate_jobs(activity, pd.Series({"C": 1.0}), resolution=10)


def test_allocate_jobs_rejects_employment_without_output(stacked):
    activity = read_model_output(stacked)
    activity["output_D"] = 0.0
    with pytest.raises(ValueError, match="no modelled output"):
        allocate_jobs(activity, pd.Series({"C": 1.0, "D": 5.0}), resolution=8)


def _ca3_grid():
    sections = list("ABCDEFGHIJKLMNOPQRSTU")
    header = ["", "Total", *sections, "Not Stated"]
    both = ["Both sexes", 210 + 5, *[10] * 21, 5]
    return pd.DataFrame(
        [
            ["Table CA3", *[None] * 23],
            header,
            ["REPUBLIC OF MAURITIUS", *[None] * 23],
            both,
            ["Male", *[None] * 23],
        ]
    )


def test_census_employment_and_reconciliation():
    census = parse_census_employment(_ca3_grid())
    assert census["sections"]["C"] == 10
    assert census["not_stated"] == 5
    table, rec = build_employment(census, source="toy", expected_total=215, labour={"other_services": 25})
    assert list(table["section"]) == list("ABCDEFGHIJKLMNOPQRSTU")
    other = rec.set_index("industry_group").loc["other_services"]
    assert other["employment_census"] == 20  # S + T
    assert other["employment_labour_survey"] == 25
    with pytest.raises(ValueError, match="expected"):
        build_employment(census, source="toy", expected_total=1)
