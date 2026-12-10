"""Open Statistics Mauritius tables for the transport analysis.

Parsers for published Excel tables (read with ``header=None``, i.e. as raw cell
grids) and the logic that turns them into two small inputs:

1. School enrolment by district and level (Digest of Education Statistics).
2. Published inter-island passenger and freight traffic (Digest of
   International Travel and Tourism Statistics; Digest of Rodrigues Statistics).

The parsers are deliberately strict: they look for headers and labels, and
raise ``ValueError`` when a table does not look as expected, rather than
guessing. Nothing here touches the network.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd


def normalise_label(label) -> str:
    """Lower-case, collapse whitespace, '&' -> 'and', drop footnote ellipses and punctuation noise."""
    text = str(label).replace("​", " ").replace("\xa0", " ").lower()
    text = text.replace("&", "and").replace("…", " ").replace("...", " ")
    text = re.sub(r"\s+", " ", text).strip(" .:")
    return text


def _first_year(value) -> int | None:
    """Year from a header cell such as 2022, 2022.0, '2022 1' or '2025 2'."""
    if isinstance(value, (int, float)) and not pd.isna(value) and 1900 < float(value) < 2200:
        return int(value)
    match = re.match(r"^\s*(\d{4})\b", str(value))
    return int(match.group(1)) if match else None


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


# ---------------------------------------------------------------------------
# 1. School enrolment by district (Digest of Education Statistics)
# ---------------------------------------------------------------------------
MAURITIUS_DISTRICTS = [
    "Port Louis",
    "Pamplemousses",
    "Riviere du Rempart",
    "Flacq",
    "Grand Port",
    "Savanne",
    "Plaines Wilhems",
    "Moka",
    "Black River",
]
EDUCATION_TABLES = {
    # level: (sheet, schools table title prefix, enrolment sheet, enrolment table title prefix)
    "primary": ("Table 120-121", "Table 120", "Table 122", "Table 122"),
    "secondary": ("Table 132-133", "Table 132", "Table 140-141", "Table 140"),
}


def parse_district_total(grid: pd.DataFrame, title_prefix: str) -> dict[str, float]:
    """First numeric value on each district row of the table whose title starts with ``title_prefix``.

    Returns {published row label: value} for the nine Mauritius districts and
    the 'Island of Mauritius', 'Island of Rodrigues' and 'Republic of Mauritius' rows.
    """
    start = None
    for r in range(len(grid)):
        cell = grid.iat[r, 0]
        if isinstance(cell, str) and re.match(rf"^\s*{re.escape(title_prefix)}\b", cell):
            start = r
            break
    if start is None:
        raise ValueError(f"Table {title_prefix!r} not found")
    wanted = {normalise_label(d): d for d in MAURITIUS_DISTRICTS}
    wanted.update(
        {
            "island of mauritius": "Island of Mauritius",
            "island of rodrigues": "Island of Rodrigues",
            "republic of mauritius": "Republic of Mauritius",
        }
    )
    out: dict[str, float] = {}
    for r in range(start + 1, len(grid)):
        cell = grid.iat[r, 0]
        if isinstance(cell, str) and re.match(r"^\s*Table \d+", cell):
            break
        if not isinstance(cell, str):
            continue
        key = normalise_label(cell)
        if key not in wanted:
            continue
        for c in range(1, grid.shape[1]):
            value = _as_number(grid.iat[r, c])
            if value is not None:
                out[wanted[key]] = value
                break
    missing = [n for n in [*MAURITIUS_DISTRICTS, "Island of Mauritius", "Island of Rodrigues"] if n not in out]
    if missing:
        raise ValueError(f"Rows missing from {title_prefix!r}: {missing}")
    return out


def build_enrolment(schools: dict[str, dict], enrolment: dict[str, dict], year: int, sources: dict[str, str]):
    """Tidy table from parsed schools/enrolment dicts per level, with consistency checks."""
    rows = []
    for level in ("primary", "secondary"):
        s, e = schools[level], enrolment[level]
        for island, names in (("mauritius", MAURITIUS_DISTRICTS), ("rodrigues", ["Island of Rodrigues"])):
            for name in names:
                rows.append(
                    {
                        "island": island,
                        "district": "Rodrigues" if island == "rodrigues" else name,
                        "level": level,
                        "schools": int(s[name]),
                        "enrolment": int(e[name]),
                        "year": year,
                        "source": sources[level],
                    }
                )
        mu_s = sum(s[n] for n in MAURITIUS_DISTRICTS)
        mu_e = sum(e[n] for n in MAURITIUS_DISTRICTS)
        if mu_s != s["Island of Mauritius"] or mu_e != e["Island of Mauritius"]:
            raise ValueError(
                f"{level}: districts sum to {mu_s}/{mu_e}, "
                f"published {s['Island of Mauritius']}/{e['Island of Mauritius']}"
            )
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 2. Inter-island traffic
# ---------------------------------------------------------------------------
def parse_rodrigues_passenger_blocks(grid: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Tables 2a and 2b of the Digest of International Travel and Tourism Statistics.

    2a: passenger traffic between the Islands of Mauritius and Rodrigues;
    2b: between Rodrigues and Reunion. Columns used: total arrivals in
    Rodrigues and total departures from Rodrigues. Returns
    {"2a": DataFrame(year, arrivals_in_rodrigues, departures_from_rodrigues), "2b": ...}.
    """
    blocks: dict[str, list] = {}
    current = None
    for r in range(len(grid)):
        cell = grid.iat[r, 0]
        if isinstance(cell, str):
            match = re.match(r"^\s*Table\s+(2[ab])\b", cell)
            if match:
                current = match.group(1)
                blocks[current] = []
                continue
        if current is None:
            continue
        if str(grid.iat[r, 1]).startswith("Arrivals in Rodrigues"):
            if not str(grid.iat[r, 4]).startswith("Departures from Rodrigues"):
                raise ValueError("Unexpected column layout in passenger traffic table")
            continue
        year = _first_year(cell)
        arr, dep = _as_number(grid.iat[r, 1]), _as_number(grid.iat[r, 4])
        if year is not None and arr is not None and dep is not None:
            blocks[current].append((year, int(arr), int(dep)))
    out = {}
    for key, values in blocks.items():
        if not values:
            raise ValueError(f"No data rows for Table {key}")
        out[key] = pd.DataFrame(values, columns=["year", "arrivals_in_rodrigues", "departures_from_rodrigues"])
    if set(out) != {"2a", "2b"}:
        raise ValueError(f"Expected Tables 2a and 2b, found {sorted(out)}")
    return out


def parse_rodrigues_mode_year(grid: pd.DataFrame) -> dict:
    """Monthly arrivals/departures by mode (Rodrigues Digest Tables 20 and 22): the YEAR row.

    Returns {"year": int, "air": int, "sea": int, "total": int} (both sexes).
    """
    year = None
    for r in range(min(len(grid), 4)):
        cell = grid.iat[r, 0]
        match = re.search(r"\b(20\d\d)\b", str(cell)) if isinstance(cell, str) else None
        if match and "Table" in str(cell):
            year = int(match.group(1))
    if year is None:
        raise ValueError("Reference year not found in the table title")
    header = None
    for r in range(min(len(grid), 8)):
        if [str(grid.iat[r, c]).strip() for c in (1, 4, 7)] == ["Air", "Sea", "Total"]:
            header = r
    if header is None:
        raise ValueError("Air / Sea / Total header not found")
    for r in range(header, len(grid)):
        if str(grid.iat[r, 0]).strip().upper() == "YEAR":
            air, sea = _as_number(grid.iat[r, 3]), _as_number(grid.iat[r, 6])
            total = _as_number(grid.iat[r, 9]) if grid.shape[1] > 9 else None
            if air is None or sea is None:
                raise ValueError("Non-numeric YEAR row")
            return {"year": year, "air": int(air), "sea": int(sea), "total": None if total is None else int(total)}
    raise ValueError("YEAR row not found")


def parse_rodrigues_exports(grid: pd.DataFrame) -> pd.DataFrame:
    """Rodrigues Digest Table 30: exports of selected commodities to Mauritius, annual columns.

    Returns long rows: commodity, unit, year, quantity (as published unit).
    Cells that are not numbers ('...', 'NA') are skipped (not published).
    """
    header = None
    for r in range(len(grid)):
        if str(grid.iat[r, 0]).strip() == "Commodity":
            header = r
            break
    if header is None:
        raise ValueError("'Commodity' header not found")
    years = {c: _first_year(grid.iat[header, c]) for c in range(2, grid.shape[1])}
    years = {c: y for c, y in years.items() if y is not None}
    rows = []
    for r in range(header + 1, len(grid)):
        name = grid.iat[r, 0]
        unit = grid.iat[r, 1]
        if not isinstance(name, str) or not isinstance(unit, str):
            continue
        for c, y in years.items():
            q = _as_number(grid.iat[r, c])
            if q is not None:
                rows.append({"commodity": name.strip(), "unit": unit.strip(), "year": y, "quantity": q})
    if not rows:
        raise ValueError("No commodity rows parsed")
    return pd.DataFrame(rows)


def to_tonnes(quantity: float, unit: str) -> float | None:
    """Convert a published quantity to tonnes, or None if the unit is not a weight."""
    unit = unit.lower().strip()
    if unit == "tonnes":
        return quantity
    if unit == "kg":
        return quantity / 1000.0
    return None


TRAFFIC_COLUMNS = [
    "from_island",
    "to_island",
    "mode",
    "year",
    "passengers",
    "freight_t",
    "commodity",
    "source",
    "table",
]


def build_traffic(
    tourism_grid: pd.DataFrame,
    arrivals_mode: dict,
    departures_mode: dict,
    exports: pd.DataFrame,
    sources: dict[str, str],
) -> pd.DataFrame:
    """Assemble ``traffic-published.csv`` from the parsed publications.

    Row meaning (see the ``table`` column of the output):
      - Mauritius <-> Rodrigues passengers, all passengers (residents and
        non-residents), air and sea combined (mode 'all': not split by mode
        in this table). Arrivals in Rodrigues are the Mauritius -> Rodrigues
        direction; departures from Rodrigues are Rodrigues -> Mauritius.
      - Rodrigues <-> Reunion passengers, same definition.
      - Rodrigues arrivals/departures by mode, ALL origins/destinations
        (Mauritius, Reunion, other countries), latest year only.
      - Rodrigues exports to Mauritius by commodity in tonnes (selected
        commodities; mode not stated; items counted in units are omitted).
    """
    blocks = parse_rodrigues_passenger_blocks(tourism_grid)
    rows = []
    spec = {
        "2a": ("mauritius", "Table 2a: passenger traffic between the Islands of Mauritius and Rodrigues"),
        "2b": ("reunion", "Table 2b: passenger traffic between the Islands of Rodrigues and Reunion"),
    }
    for key, (other, title) in spec.items():
        for rec in blocks[key].itertuples():
            base = {"mode": "all", "year": rec.year, "freight_t": "", "commodity": "all", "source": sources["tourism"]}
            rows.append(
                {
                    **base,
                    "from_island": other,
                    "to_island": "rodrigues",
                    "passengers": rec.arrivals_in_rodrigues,
                    "table": f"{title}; arrivals in Rodrigues; residents and non-residents; air and sea combined",
                }
            )
            rows.append(
                {
                    **base,
                    "from_island": "rodrigues",
                    "to_island": other,
                    "passengers": rec.departures_from_rodrigues,
                    "table": f"{title}; departures from Rodrigues; residents and non-residents; air and sea combined",
                }
            )
    for direction, data, tab in (
        ("arrivals", arrivals_mode, "Table 20"),
        ("departures", departures_mode, "Table 22"),
    ):
        for mode in ("air", "sea"):
            frm, to = ("all-origins", "rodrigues") if direction == "arrivals" else ("rodrigues", "all-destinations")
            rows.append(
                {
                    "from_island": frm,
                    "to_island": to,
                    "mode": mode,
                    "year": data["year"],
                    "passengers": data[mode],
                    "freight_t": "",
                    "commodity": "all",
                    "source": sources["rodrigues"],
                    "table": f"{tab}: monthly passenger {direction} by mode of transport, YEAR row, both sexes; "
                    "all passengers, ALL origins/destinations (Mauritius, Reunion, other countries)",
                }
            )
    for rec in exports.itertuples():
        tonnes = to_tonnes(rec.quantity, rec.unit)
        if tonnes is None:
            continue
        rows.append(
            {
                "from_island": "rodrigues",
                "to_island": "mauritius",
                "mode": "all",
                "year": rec.year,
                "passengers": "",
                "freight_t": round(tonnes, 3),
                "commodity": rec.commodity.lower(),
                "source": sources["rodrigues"],
                "table": "Table 30: export of selected commodities to the Island of Mauritius "
                f"(published in {rec.unit}, converted to tonnes); cargo manifests; air or sea not stated",
            }
        )
    return pd.DataFrame(rows)[TRAFFIC_COLUMNS]


def ensure_parent(path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
