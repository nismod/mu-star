import openpyxl
import pandas as pd
import pytest

from water.preprocess import _clean_text, hdb_flows, reservoir_levels, supply_zone_production


@pytest.fixture
def digest(tmp_path):
    book = openpyxl.Workbook()
    production = book.active
    production.title = "Table 40"
    for row in [
        ["Back to Table of Contents"],
        [],
        ["Table 40 - production"],
        [],
        ["Month", "Port -Louis", None, None, "Total production", None, None],
        [None, "Surface", "Borehole", "Total", "Surface", "Borehole", "Total"],
        [2024, 12, 6, 18, 12, 6, 18],
        ["  Jan", 1.5, 0.5, 2, 1.5, 0.5, 2],
        ["  Feb", 1.2, 0.4, 1.6, 1.2, 0.4, 1.6],
        ["Source: Central Water Authority"],
    ]:
        production.append(row)
    levels = book.create_sheet("Table 39")
    for row in [
        ["Back to Table of Contents"],
        [],
        ["Table 39 - levels"],
        [],
        ["Period", "Average for\n1990-1999 (%)", 2023, None, None, 2024, None, None],
        [None, None, "Mean ", "Min. ", "Max. ", "Mean ", "Min. ", "Max. "],
        [None, "All reservoirs (Capacity 92.2 Mm3)"],
        ["Jan", 50, 60, 55, 65, 70, 65, 75],
        ["Midlands Dam (Capacity 25.5 Mm3)"],
        ["Jan", 40, 80, 75, 85, None, None, None],
    ]:
        levels.append(row)
    path = tmp_path / "digest.xlsx"
    book.save(path)
    return path


def test_supply_zone_production_is_tidy_in_m3(digest, tmp_path):
    supply_zone_production(digest, tmp_path / "production.parquet")
    table = pd.read_parquet(tmp_path / "production.parquet")
    assert table.supply_zone.unique().tolist() == ["Port Louis"]
    assert table.date.tolist() == [pd.Timestamp("2024-01-01"), pd.Timestamp("2024-02-01")]
    assert table.surface_water_m3.tolist() == pytest.approx([1.5e6, 1.2e6])
    assert table.borehole_m3.tolist() == pytest.approx([0.5e6, 0.4e6])


def test_reservoir_levels_skip_island_total_and_missing_years(digest, tmp_path):
    reservoir_levels(digest, tmp_path / "levels.parquet")
    table = pd.read_parquet(tmp_path / "levels.parquet")
    assert table.reservoir_name.tolist() == ["Midlands Dam"]
    assert table.capacity_m3.tolist() == pytest.approx([25.5e6])
    assert table.date.tolist() == [pd.Timestamp("2023-01-01")]
    assert table[["mean_level_pct", "min_level_pct", "max_level_pct"]].iloc[0].tolist() == [80, 75, 85]


def test_hdb_flows_drop_repeated_months_and_refuse_conflicts(tmp_path):
    row = {
        "book": "2006-2010",
        "station_code": "A03",
        "station_name": "Weir",
        "river": "Rempart",
        "catchment_code": "A",
        "catchment_area_km2": 4.28,
        "hydro_year": "2005/06",
        "year": 2006,
        "month": 1,
        "volume_Mm3": 1.095,
        "mean_m3s": 0.409,
        "max_m3s": 0.836,
        "min_m3s": 0.104,
    }
    source = tmp_path / "flows.csv"
    pd.DataFrame([row, {**row, "book": "2011-2015"}]).to_csv(source, index=False)
    hdb_flows(source, tmp_path / "flows.parquet")
    table = pd.read_parquet(tmp_path / "flows.parquet")
    assert len(table) == 1
    assert table.volume_m3.item() == pytest.approx(1.095e6)

    pd.DataFrame([row, {**row, "volume_Mm3": 2.0}]).to_csv(source, index=False)
    with pytest.raises(ValueError, match="Conflicting HDB flows"):
        hdb_flows(source, tmp_path / "flows.parquet")


def test_clean_text_repairs_mis_decoded_utf8():
    assert _clean_text("RiviÃ¨re  La\nChaux") == "Rivière La Chaux"


def test_grdc_stations_read_from_file_headers(tmp_path):
    import geopandas as gpd

    from water.preprocess import grdc_stations

    source = tmp_path / "1689200_Q_Day.csv"
    source.write_bytes(
        b"# GRDC-No.:              1689200\n"
        b"# River:                 RIVER CASCADE\n"
        b"# Station:               REDUIT NEAR TRUNK ROAD\n"
        b"# Latitude (DD):       -20.238752\n"
        b"# Longitude (DD):      57.490949\n"
        b"# Catchment area (km\xb2):      20.65\n"
        b"# Altitude (m ASL):        295.0\n"
        b"YYYY-MM-DD;hh:mm; Value\n"
    )
    grdc_stations([source], tmp_path / "stations.geoparquet")
    station = gpd.read_parquet(tmp_path / "stations.geoparquet").iloc[0]
    assert station.station_id == "1689200"
    assert station.river == "River Cascade"
    assert station.reported_catchment_area_km2 == 20.65
    assert station.geometry.x == pytest.approx(551278, abs=1)


def test_water_use_by_source_reads_digest_table_33(tmp_path):
    import openpyxl

    from water.preprocess import water_use_by_source

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Table 33-34"
    sheet.append(["Back to Table of Contents"])
    sheet.append(["Table 33 - Water utilisation by source"])
    sheet.append([None, None, None, None, 2023, None, None, None, None, 2024])
    sheet.append(["   Utilisation", None, None, None, "Source of water"])
    sheet.append([None, "Domestic, Industrial & tourism 1", None, None, 60, 110, 143, "-", 313, 66, 112, 154, "-", 332])
    sheet.append([None, "Agricultural 2", None, None, 232, 58, 5, 0.8, 296, 223, 51, 5, 0.8, 280])
    sheet.append(["Table 34 - Gross storage capacity"])
    sheet.append([None, "Agricultural 2", None, None, 999, 999, 999, 999, 999])
    book.save(tmp_path / "digest.xlsx")
    water_use_by_source(tmp_path / "digest.xlsx", tmp_path / "use.parquet")
    table = pd.read_parquet(tmp_path / "use.parquet").set_index(["year", "use", "source"]).volume_mm3
    assert table[(2024, "agricultural", "reservoirs")] == 51
    assert table[(2023, "domestic_industrial_tourism", "treated_wastewater")] == 0
    assert len(table) == 16
