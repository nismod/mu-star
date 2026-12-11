"""Jobs per H3 cell from the BHM model output and census employment by section.

Each ISIC section's employment is shared out over cells by the cell's share
of that section's modelled output:

    jobs[cell, s] = employment[s] * output[cell, s] / sum over cells of output[cell, s]

Only the share of output matters, so the currency, price year and measure of
the model output (gross output, USD) do not need to match the employment
year. Sections the model does not predict (A, B, T, U) get no jobs.

Census parsers read published Excel tables as raw cell grids
(``header=None``). They are strict: they look for headers and labels, and
raise ``ValueError`` when a table does not look as expected.
"""

from __future__ import annotations

import re
from pathlib import Path

import h3
import pandas as pd

ISIC_SECTIONS = list("ABCDEFGHIJKLMNOPQRSTU")

# Industry groups of the Digest of Labour Statistics -> ISIC Rev. 4 sections
# (Statistics Mauritius uses NSIC Rev. 2, which follows ISIC Rev. 4 at section
# level). "Other service activities" also contains section T.
INDUSTRY_GROUPS: list[tuple[str, str, tuple[str, ...]]] = [
    ("agriculture", r"^agriculture", ("A",)),
    ("mining", r"^mining", ("B",)),
    ("manufacturing", r"^manufacturing", ("C",)),
    ("electricity", r"^electricity", ("D",)),
    ("water", r"^water supply", ("E",)),
    ("construction", r"^construction", ("F",)),
    ("trade", r"^wholesale and retail trade; repair|^wholesale and retail trade and repair", ("G",)),
    ("transport", r"^transport", ("H",)),
    ("accommodation", r"^accomm?odation", ("I",)),
    ("ict", r"^information and communication", ("J",)),
    ("finance", r"^financial and insurance", ("K",)),
    ("real_estate", r"^real estate", ("L",)),
    ("professional", r"^professional", ("M",)),
    ("admin_support", r"^administrative and support", ("N",)),
    ("public_admin", r"^public administration", ("O",)),
    ("education", r"^education$", ("P",)),
    ("health", r"^human health", ("Q",)),
    ("arts", r"^arts", ("R",)),
    ("other_services", r"^other service", ("S", "T")),
]

# Model output columns: osm_<section>_var is the posterior mean of a section's
# output in a cell; y_std_var is the posterior standard deviation of the
# section on that row.
OUTPUT_COLUMN = re.compile(r"^osm_([A-U])_var$")
STD_COLUMN = "y_std_var"
CELL_COLUMN = "h3_id"


# ---------------------------------------------------------------------------
# Model output
# ---------------------------------------------------------------------------
def read_model_output(path: str | Path) -> pd.DataFrame:
    """Read a BHM model output as one row per cell and one column per section.

    The output may hold every section in one file, or one file per section in
    a folder: rows are matched by column name, as in economy.utilities.
    Returns h3_index, then output_<section> (posterior mean) and
    output_std_<section> (posterior standard deviation) for each section.
    """
    path = Path(path)
    files = sorted(path.glob("**/*_output.parquet")) if path.is_dir() else [path]
    if not files:
        raise FileNotFoundError(f"No *_output.parquet files under {path}")
    frames = []
    for file in files:
        frame = pd.read_parquet(file)
        frame = frame.drop(columns=[c for c in ("geometry", "geom") if c in frame.columns])
        frames.append(frame)
    raw = pd.concat(frames, ignore_index=True)
    if CELL_COLUMN not in raw.columns:
        raise ValueError(f"No {CELL_COLUMN!r} column in the model output; columns: {list(raw.columns)}")
    sections = sorted(m.group(1) for c in raw.columns if (m := OUTPUT_COLUMN.match(c)))
    if not sections:
        raise ValueError(f"No osm_<section>_var columns in the model output; columns: {list(raw.columns)}")

    out = pd.DataFrame({"h3_index": raw[CELL_COLUMN]})
    for s in sections:
        mean = raw[f"osm_{s}_var"]
        out[f"output_{s}"] = mean.fillna(0.0)
        # The standard deviation belongs to the section on that row; rows of
        # other sections have no value for this one. Variances add over rows.
        if STD_COLUMN in raw.columns:
            out[f"var_{s}"] = raw[STD_COLUMN].where(mean.notna()).fillna(0.0) ** 2
    out = out.groupby("h3_index", sort=True).sum()
    for s in sections:
        if f"var_{s}" in out.columns:
            out[f"output_std_{s}"] = out.pop(f"var_{s}") ** 0.5
    return out.reset_index()


def output_sections(activity: pd.DataFrame) -> list[str]:
    """Sections with an output_<section> column, in order."""
    return [c.removeprefix("output_") for c in activity.columns if re.fullmatch(r"output_[A-U]", c)]


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------
def allocate_jobs(activity: pd.DataFrame, employment: pd.Series, resolution: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Share each section's employment over cells by the cell's share of its output.

    activity: h3_index plus output_<section> (from read_model_output), at the
    zoning resolution or finer. employment: persons by section letter.
    Returns (cells, summary). cells has h3_index at ``resolution``, jobs (all
    sections), output (all sections) and jobs_<section> per section. summary
    has one row per section of either input, with what was allocated.
    """
    sections = output_sections(activity)
    cell_res = {h3.get_resolution(c) for c in activity["h3_index"].unique()}
    if any(r < resolution for r in cell_res):
        raise ValueError(f"Model output resolution {sorted(cell_res)} is coarser than H3 resolution {resolution}")
    parents = [h3.cell_to_parent(c, resolution) for c in activity["h3_index"]]
    output = activity[[f"output_{s}" for s in sections]].groupby(parents).sum()
    output.columns = sections
    output.index.name = "h3_index"

    totals = output.sum()
    empty = sorted(s for s in sections if totals[s] <= 0 and employment.get(s, 0) > 0)
    if empty:
        raise ValueError(f"Sections with employment but no modelled output: {empty}")

    allocated = [s for s in sections if s in employment.index and totals[s] > 0]
    jobs = output[allocated] / totals[allocated] * employment[allocated]
    jobs.columns = [f"jobs_{s}" for s in allocated]
    cells = pd.DataFrame({"jobs": jobs.sum(axis=1), "output": output.sum(axis=1)}).join(jobs).reset_index()

    rows = []
    for s in sorted(set(sections) | set(employment.index)):
        modelled = s in sections
        employed = float(employment.get(s, 0.0))
        if modelled and s in allocated:
            note = "allocated by share of modelled output"
        elif modelled:
            note = "modelled output but no employment figure: no jobs"
        else:
            note = "not modelled: no jobs (no destinations for this section)"
        rows.append(
            {
                "section": s,
                "employment": employed,
                "jobs_allocated": float(jobs[f"jobs_{s}"].sum()) if s in allocated else 0.0,
                "modelled_output": float(totals[s]) if modelled else None,
                "cells_with_output": int((output[s] > 0).sum()) if modelled else 0,
                "note": note,
            }
        )
    return cells, pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Census employment by section (2022 census, Table CA3)
# ---------------------------------------------------------------------------
def read_sheet(path, sheet: str) -> pd.DataFrame:
    """Read one sheet as a raw grid; the sheet name is matched ignoring surrounding spaces."""
    xls = pd.ExcelFile(path)
    wanted = sheet.strip()
    matches = [s for s in xls.sheet_names if s.strip() == wanted]
    if not matches:
        raise ValueError(f"No sheet {sheet!r} in {path}; sheets: {xls.sheet_names[:12]}...")
    return xls.parse(matches[0], header=None)


def _as_number(value) -> float | None:
    if isinstance(value, (int, float)) and not pd.isna(value):
        return float(value)
    if isinstance(value, str):
        text = value.replace(",", "").replace("\xa0", " ").strip()
        if re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
            return float(text)
    return None


def normalise_label(label) -> str:
    """Lower-case, collapse whitespace, '&' -> 'and', drop footnote ellipses and punctuation noise."""
    text = str(label).replace("​", " ").replace("\xa0", " ").lower()
    text = text.replace("&", "and").replace("…", " ").replace("...", " ")
    return re.sub(r"\s+", " ", text).strip(" .:")


def classify_group(label) -> str | None:
    """Return the industry group key for a published label, or None."""
    text = normalise_label(label)
    for key, pattern, _ in INDUSTRY_GROUPS:
        if re.search(pattern, text):
            return key
    return None


def _first_year(value) -> int | None:
    """Year from a header cell such as 2022, 2022.0, '2022 1' or '2025 2'."""
    if isinstance(value, (int, float)) and not pd.isna(value) and 1900 < float(value) < 2200:
        return int(value)
    match = re.match(r"^\s*(\d{4})\b", str(value))
    return int(match.group(1)) if match else None


def parse_census_employment(grid: pd.DataFrame, area: str = "REPUBLIC OF MAURITIUS") -> dict:
    """Currently employed population by ISIC section, both sexes, for one area.

    Parses census Table CA3 (rows: area blocks with Both sexes / Male / Female;
    columns: Total, then sections A..U, then 'Not Stated'). Returns
    {"total": int, "sections": {letter: int}, "not_stated": int}.
    """
    header_row = None
    for r in range(len(grid)):
        cells = [str(v).strip() for v in grid.iloc[r, 2:].tolist()]
        if "A" in cells and "U" in cells:
            header_row = r
            break
    if header_row is None:
        raise ValueError("No section header row (A..U) found in the census table")
    col_name = {}
    for c in range(2, grid.shape[1]):
        name = str(grid.iat[header_row, c]).strip()
        if name in ISIC_SECTIONS:
            col_name[c] = name
        elif name.lower().replace(" ", "") == "notstated":
            col_name[c] = "not_stated"
    area_row = None
    for r in range(header_row + 1, len(grid)):
        if str(grid.iat[r, 0]).strip().upper() == area.upper():
            area_row = r
            break
    if area_row is None:
        raise ValueError(f"Area {area!r} not found in the census table")
    row = None
    for r in range(area_row + 1, min(area_row + 6, len(grid))):
        if str(grid.iat[r, 0]).strip().lower() == "both sexes":
            row = r
            break
    if row is None:
        raise ValueError(f"No 'Both sexes' row under {area!r}")
    sections = {}
    not_stated = 0
    for c, name in col_name.items():
        value = _as_number(grid.iat[row, c])
        if value is None:
            raise ValueError(f"Non-numeric census count in column {name!r}")
        if name == "not_stated":
            not_stated = int(value)
        else:
            sections[name] = int(value)
    missing = [s for s in ISIC_SECTIONS if s not in sections]
    if missing:
        raise ValueError(f"Census sections missing: {missing}")
    total = _as_number(grid.iat[row, 1])
    if total is None:
        raise ValueError("Non-numeric census total")
    return {"total": int(total), "sections": sections, "not_stated": not_stated}


def parse_labour_employment(grid: pd.DataFrame, year: int) -> dict:
    """Employment by industry group (persons, both sexes) from the Digest of Labour Statistics, Table 1.4.

    The table is in thousands, from the Continuous Multi Purpose Household
    Survey plus the Survey of Employment and Earnings. Returns
    {group_key: persons, "total": persons}.
    """
    header_row = None
    year_col = None
    for r in range(min(len(grid), 10)):
        for c in range(1, grid.shape[1]):
            if _first_year(grid.iat[r, c]) == year:
                header_row, year_col = r, c
                break
        if header_row is not None:
            break
    if header_row is None:
        raise ValueError(f"Year {year} not found in the labour table header")
    # Columns are Male, Female, Total per year: the total is two columns right.
    sub = [str(grid.iat[header_row + 1, c]).strip().lower() for c in range(year_col, year_col + 3)]
    if sub != ["male", "female", "total"]:
        raise ValueError(f"Unexpected sub-header under year {year}: {sub}")
    total_col = year_col + 2
    out: dict = {}
    for r in range(header_row + 2, len(grid)):
        label = grid.iat[r, 0]
        if not isinstance(label, str):
            continue
        text = normalise_label(label)
        value = _as_number(grid.iat[r, total_col])
        if text == "total":
            out["total"] = round(value * 1000)
            break
        if text.startswith("of which") or value is None:
            continue
        key = classify_group(label)
        if key is not None and key not in out:
            out[key] = round(value * 1000)
    return out


def build_employment(
    census: dict,
    source: str,
    expected_total: int | None = None,
    labour: dict | None = None,
    labour_year: int | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Employment by section, and a reconciliation of the census with the labour survey.

    Returns (table, reconciliation). The table has one row per ISIC section:
    section, employment, source. The reconciliation has one row per industry
    group (census and labour survey), then 'not stated' and the totals.
    """
    sections = census["sections"]
    total = sum(sections.values()) + census["not_stated"]
    if total != census["total"]:
        raise ValueError(f"Census sections plus 'not stated' sum to {total}, not the published {census['total']}")
    if expected_total is not None and census["total"] != expected_total:
        raise ValueError(f"Census total {census['total']} differs from the expected {expected_total}")
    table = pd.DataFrame(
        {"section": ISIC_SECTIONS, "employment": [sections[s] for s in ISIC_SECTIONS], "source": source}
    )

    labour = labour or {}
    rec = [
        {
            "item": "+".join(secs),
            "industry_group": key,
            "employment_census": sum(sections[s] for s in secs),
            "employment_labour_survey": labour.get(key),
            "labour_survey_year": labour_year if labour else None,
        }
        for key, _, secs in INDUSTRY_GROUPS
    ]
    rec.append({"item": "U", "industry_group": "(none)", "employment_census": sections["U"]})
    rec.append({"item": "not_stated", "industry_group": "(none)", "employment_census": census["not_stated"]})
    rec.append(
        {
            "item": "TOTAL",
            "industry_group": "",
            "employment_census": census["total"],
            "employment_labour_survey": labour.get("total"),
            "labour_survey_year": labour_year if labour else None,
        }
    )
    return table, pd.DataFrame(rec)
