"""Clean incoming water data into standard formats under the processed data folder.

Each command reads one incoming source and writes one processed dataset. File
formats, column names and units are standardised here so analysis code never
reads the incoming data or depends on its quirks:

- vectors as GeoParquet, tables as Parquet, rasters as Cloud Optimized GeoTIFF
  and gridded time series as netCDF;
- snake_case column names that state the quantity and unit, such as
  ``capacity_m3`` or ``mean_flow_m3_per_s``, and ``*_id`` for identifiers;
- volumes in m³ (not Mm³), and monthly dates as the first day of the month.
"""

import argparse
import calendar
import re
from pathlib import Path

import geopandas as gpd
import openpyxl
import pandas as pd
import rasterio.shutil

from water.swio import monthly_climate, monthly_runoff_depth

NATIONAL_CRS = "EPSG:32740"
MONTHS = {month: i for i, month in enumerate(calendar.month_abbr) if i}


def _clean_text(value):
    """Collapse whitespace and repair UTF-8 text that was decoded as Latin-1, such as "RiviÃ¨re"."""
    if value is None:
        return None
    text = str(value)
    try:
        text = text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return re.sub(r"\s+", " ", text).strip()


def dem(source, output):
    """Copy the DEM as a compressed Cloud Optimized GeoTIFF with internal overviews."""
    output.parent.mkdir(parents=True, exist_ok=True)
    rasterio.shutil.copy(
        source,
        output,
        driver="COG",
        COMPRESS="DEFLATE",
        PREDICTOR="FLOATING_POINT",
        BIGTIFF="YES",
        NUM_THREADS="ALL_CPUS",
        OVERVIEW_RESAMPLING="AVERAGE",
    )


def basins(source, output):
    """One polygon per lettered river basin (the 25 aggregated basins), in the national projected CRS."""
    frame = gpd.read_file(source).to_crs(NATIONAL_CRS).dissolve(by="basin").reset_index()
    frame = frame.rename(columns={"basin": "basin_id"})[["basin_id", "geometry"]]
    frame["area_km2"] = frame.area / 1e6
    frame.to_parquet(output)


def hdb_gauges(source, output):
    """Hydrology Data Book gauge locations and their reported drainage areas."""
    frame = gpd.read_file(source).to_crs(NATIONAL_CRS)
    frame = frame.rename(
        columns={
            "station": "station_id",
            "catchment_area_station_km2": "reported_catchment_area_km2",
            "catchment_area_sea_km2": "reported_basin_area_at_sea_km2",
        }
    )
    columns = ["station_id", "reported_catchment_area_km2", "reported_basin_area_at_sea_km2", "notes", "geometry"]
    frame[columns].to_parquet(output)


def hdb_flows(source, output):
    """Monthly gauged flows from the consolidated Hydrology Data Book tables, one row per station and month."""
    frame = pd.read_csv(source)
    frame = pd.DataFrame(
        {
            "station_id": frame.station_code,
            "date": pd.to_datetime(frame[["year", "month"]].assign(day=1)),
            "volume_m3": frame.volume_Mm3 * 1e6,
            "mean_flow_m3_per_s": frame.mean_m3s,
            "max_flow_m3_per_s": frame.max_m3s,
            "min_flow_m3_per_s": frame.min_m3s,
            "basin_id": frame.catchment_code,
            "reported_catchment_area_km2": frame.catchment_area_km2,
            "station_name": frame.station_name,
            "river": frame.river,
            "hydrology_book": frame.book,
        }
    )
    measures = ["volume_m3", "mean_flow_m3_per_s", "max_flow_m3_per_s", "min_flow_m3_per_s"]
    frame = frame.dropna(subset=measures, how="all")
    # Consecutive books repeat overlapping months; keep one copy and refuse disagreements.
    distinct = frame.drop_duplicates(subset=["station_id", "date", *measures])
    conflicts = distinct.duplicated(subset=["station_id", "date"], keep=False)
    if conflicts.any():
        raise ValueError(f"Conflicting HDB flows:\n{distinct.loc[conflicts].head()}")
    distinct.sort_values(["station_id", "date"]).to_parquet(output, index=False)


def grdc_flows(sources, output):
    """Monthly volumes from GRDC daily discharge, for complete months only."""
    tables = []
    for source in sources:
        raw = pd.read_csv(source, sep=";", comment="#", encoding="latin1")
        # GRDC marks missing days as -999.
        daily = raw[" Value"].where(raw[" Value"] >= 0).set_axis(pd.to_datetime(raw["YYYY-MM-DD"])) * 86400
        monthly = daily.resample("MS")
        count = monthly.count()
        complete = count.eq(count.index.days_in_month)
        tables.append(
            pd.DataFrame(
                {
                    "grdc_station_id": Path(source).name.split("_")[0],
                    "date": count.index[complete],
                    "volume_m3": monthly.sum()[complete].to_numpy(),
                }
            )
        )
    pd.concat(tables).to_parquet(output, index=False)


def grdc_stations(sources, output):
    """GRDC station locations and reported catchment areas, from the daily file headers."""
    fields = {
        "GRDC-No.": "station_id",
        "River": "river",
        "Station": "station_name",
        "Latitude (DD)": "latitude",
        "Longitude (DD)": "longitude",
        "Catchment area": "reported_catchment_area_km2",
        "Altitude (m ASL)": "altitude_m",
    }
    records = []
    for source in sources:
        record = {}
        with open(source, encoding="latin1") as lines:
            for line in lines:
                if not line.startswith("#"):
                    break
                key, _, value = line[1:].partition(":")
                key = re.sub(r"\s*\(km.*\)$", "", key.strip())
                if key in fields:
                    record[fields[key]] = value.strip()
        records.append(record)
    frame = pd.DataFrame(records)
    for column in ["latitude", "longitude", "reported_catchment_area_km2", "altitude_m"]:
        frame[column] = pd.to_numeric(frame[column])
    frame[["river", "station_name"]] = frame[["river", "station_name"]].apply(lambda c: c.str.title())
    points = gpd.points_from_xy(frame.pop("longitude"), frame.pop("latitude"), crs="EPSG:4326")
    gpd.GeoDataFrame(frame, geometry=points).to_crs(NATIONAL_CRS).to_parquet(output)


def ghcn(source_data, source_stations, output_monthly, output_stations):
    """NOAA GHCN daily station records summarised by month, and the station locations.

    Monthly precipitation is kept only for months with every day observed.
    Monthly mean daily maximum and minimum temperatures need at least 20 days.
    """
    daily = pd.read_csv(source_data, parse_dates=["date"])
    if set(daily.loc[daily.element.eq("PRCP"), "unit"]) != {"mm"}:
        raise ValueError("Expected GHCN precipitation in mm.")
    daily = daily.loc[daily.element.isin(["PRCP", "TMAX", "TMIN"])]
    table = daily.pivot_table(index=["station_id", "date"], columns="element", values="value")
    monthly = table.groupby([pd.Grouper(level="station_id"), pd.Grouper(level="date", freq="MS")])
    counts, sums, means = monthly.count(), monthly.sum(), monthly.mean()
    days = pd.Series(counts.index.get_level_values("date").days_in_month, index=counts.index)
    result = pd.DataFrame(
        {
            "precipitation_mm": sums.PRCP.where(counts.PRCP.eq(days)),
            "mean_daily_max_temperature_c": means.TMAX.where(counts.TMAX.ge(20)),
            "mean_daily_min_temperature_c": means.TMIN.where(counts.TMIN.ge(20)),
        }
    ).dropna(how="all")
    result.reset_index().to_parquet(output_monthly, index=False)
    stations = gpd.read_file(source_stations).rename(columns={"name": "station_name"}).drop(columns=["lat", "lon"])
    stations.to_parquet(output_stations)


def swio_climate(source, output):
    """Monthly SWIO rainfall and 2 m air temperature grids."""
    climate = monthly_climate(source)
    climate.to_netcdf(output, encoding={name: {"zlib": True, "complevel": 4} for name in climate.data_vars})


def swio_runoff(source, output):
    """Monthly SWIO runoff depth grids."""
    runoff = monthly_runoff_depth(source)
    runoff.to_netcdf(output, encoding={name: {"zlib": True, "complevel": 4} for name in runoff.data_vars})


def _sheet(path, name):
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        return list(book[name].values)
    finally:
        book.close()


def supply_zone_production(source, output):
    """Monthly potable water production by supply zone, from Water Statistics Digest Table 40."""
    rows = _sheet(source, "Table 40")
    zones = {i: _clean_text(cell).replace(" -", " ") for i, cell in enumerate(rows[4]) if i and cell}
    zones = {i: zone for i, zone in zones.items() if zone != "Total production"}
    if any(rows[5][i : i + 2] != ("Surface", "Borehole") for i in zones):
        raise ValueError("Unexpected Table 40 column layout.")
    records, year = [], None
    for row in rows[6:]:
        label = _clean_text(row[0])
        if label and label.isdigit():
            year = int(label)
        elif label in MONTHS:
            date = pd.Timestamp(year, MONTHS[label], 1)
            for i, zone in zones.items():
                # Table 40 reports million m³ per month.
                records.append((zone, date, float(row[i]) * 1e6, float(row[i + 1]) * 1e6))
    pd.DataFrame(records, columns=["supply_zone", "date", "surface_water_m3", "borehole_m3"]).assign(
        source="Water Statistics Digest 2024, Table 40"
    ).to_parquet(output, index=False)


def reservoir_levels(source, output):
    """Monthly reservoir levels as a percentage of capacity, from Water Statistics Digest Table 39."""
    rows = _sheet(source, "Table 39")
    years = {int(v): i for i, v in enumerate(rows[4]) if isinstance(v, int)}
    header = re.compile(r"^(?P<name>.+?)\s*\(Capacity (?P<capacity>[\d.]+) Mm3\)$")
    records, reservoir = [], None
    for row in rows[6:]:
        match = next((header.match(_clean_text(v)) for v in row[:2] if v and header.match(_clean_text(v))), None)
        label = _clean_text(row[0])
        if match:
            reservoir = match["name"], float(match["capacity"]) * 1e6
        elif label in MONTHS and reservoir[0] != "All reservoirs":
            for year, i in years.items():
                if row[i] is not None:
                    date = pd.Timestamp(year, MONTHS[label], 1)
                    records.append((*reservoir, date, *(float(v) for v in row[i : i + 3])))
    columns = ["reservoir_name", "capacity_m3", "date", "mean_level_pct", "min_level_pct", "max_level_pct"]
    pd.DataFrame(records, columns=columns).assign(source="Water Statistics Digest 2024, Table 39").sort_values(
        ["reservoir_name", "date"]
    ).to_parquet(output, index=False)


def water_use_by_source(source, output):
    """Annual water use by sector and source in Mm3, from Water Statistics Digest Table 33."""
    rows = _sheet(source, "Table 33-34")
    uses = {
        "Domestic, Industrial & tourism": "domestic_industrial_tourism",
        "Industrial": "industrial",
        "Agricultural": "agricultural",
        "Hydropower": "hydropower",
    }
    sources = ["river_offtakes", "reservoirs", "groundwater", "treated_wastewater"]
    records, years = [], {}
    for row in rows:
        row = (*row, None, None)
        if (_clean_text(row[0]) or "").startswith("Table 34"):
            break
        found = {i: v for i, v in enumerate(row) if isinstance(v, int) and 2000 < v < 2100}
        if found and len(found) == sum(v is not None and v != "" for v in row):
            years = found
            continue
        label = re.sub(r"\s*\d$", "", _clean_text(row[1]) or "")
        if label in uses:
            for i, year in years.items():
                for offset, name in enumerate(sources):
                    value = row[i + offset]
                    volume = 0.0 if value in ("-", None) else float(value)
                    records.append((year, uses[label], name, volume))
    table = pd.DataFrame(records, columns=["year", "use", "source", "volume_mm3"])
    table.assign(source_table="Water Statistics Digest 2024, Table 33").to_parquet(output, index=False)


def land_cover(source, output):
    """Copy ESA WorldCover 2021 land cover classes as a compressed Cloud Optimized GeoTIFF.

    The grid and class codes are unchanged (10 tree cover, 20 shrubland, 30 grassland,
    40 cropland, 50 built-up, 60 bare, 80 permanent water, 90 herbaceous wetland,
    95 mangroves; 0 no data). Overviews take the most common class.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    rasterio.shutil.copy(
        source,
        output,
        driver="COG",
        COMPRESS="DEFLATE",
        NUM_THREADS="ALL_CPUS",
        OVERVIEW_RESAMPLING="MODE",
    )


def water_assets(reservoirs, treatment_plants, wastewater_plants, outputs):
    """Water supply and wastewater asset layers with clear attribute names and asset identifiers."""
    layers = {
        "reservoir": (
            gpd.read_file(reservoirs)
            .assign(capacity_m3=lambda f: f.capacity_Mm3 * 1e6)
            .rename(columns={"max_area_km2": "max_surface_area_km2", "comments": "notes"})
            .drop(columns=["capacity_Mm3", "lat", "lon"]),
            "res",
        ),
        "water_treatment_works": (
            gpd.read_file(treatment_plants).rename(
                columns={
                    "Name": "name",
                    "cap_m3d": "capacity_m3_per_day",
                    "ZoneServed": "zones_served",
                    "WaterSource": "water_sources",
                    "proposed_cap": "proposed_capacity_m3_per_day",
                }
            ),
            "wtw",
        ),
        "waste_water_treatment_works": (
            gpd.read_file(wastewater_plants)
            .rename(
                columns={
                    "ID": "source_id",
                    "WWTP Name": "name",
                    "District (Location)": "district",
                    "Capacity (m3/day)": "capacity_m3_per_day",
                    "Treatment Level": "treatment_level",
                    "Built Year": "year_built",
                    "Discharge Type": "discharge_type",
                    "Discharge Description": "discharge_description",
                    "Discharge Reference (Exact Source)": "discharge_reference",
                }
            )
            .drop(columns=["lat", "long"]),
            "wwtw",
        ),
    }
    for (asset_type, (frame, prefix)), output in zip(layers.items(), outputs):
        text = frame.select_dtypes("object").columns.drop("geometry", errors="ignore")
        frame[text] = frame[text].apply(lambda column: column.map(_clean_text, na_action="ignore"))
        frame["asset_type"] = asset_type
        frame["id"] = [f"{prefix}_{i}" for i in range(len(frame))]
        frame.to_parquet(output)


COMMANDS = {
    "dem": dem,
    "basins": basins,
    "hdb-gauges": hdb_gauges,
    "hdb-flows": hdb_flows,
    "swio-runoff": swio_runoff,
    "swio-climate": swio_climate,
    "supply-zone-production": supply_zone_production,
    "reservoir-levels": reservoir_levels,
    "water-use-by-source": water_use_by_source,
    "land-cover": land_cover,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        command = commands.add_parser(name, help=COMMANDS[name].__doc__.splitlines()[0])
        command.add_argument("source", type=Path)
        command.add_argument("output", type=Path)
    command = commands.add_parser("grdc-flows", help=grdc_flows.__doc__)
    command.add_argument("sources", type=Path, nargs="+")
    command.add_argument("output", type=Path)
    command = commands.add_parser("grdc-stations", help=grdc_stations.__doc__)
    command.add_argument("sources", type=Path, nargs="+")
    command.add_argument("output", type=Path)
    command = commands.add_parser("ghcn", help=ghcn.__doc__.splitlines()[0])
    command.add_argument("source_data", type=Path)
    command.add_argument("source_stations", type=Path)
    command.add_argument("output_monthly", type=Path)
    command.add_argument("output_stations", type=Path)
    command = commands.add_parser("water-assets", help=water_assets.__doc__)
    command.add_argument("reservoirs", type=Path)
    command.add_argument("treatment_plants", type=Path)
    command.add_argument("wastewater_plants", type=Path)
    command.add_argument("outputs", type=Path, nargs=3)
    args = parser.parse_args()
    if args.command == "grdc-flows":
        grdc_flows(args.sources, args.output)
    elif args.command == "grdc-stations":
        grdc_stations(args.sources, args.output)
    elif args.command == "ghcn":
        ghcn(args.source_data, args.source_stations, args.output_monthly, args.output_stations)
    elif args.command == "water-assets":
        water_assets(args.reservoirs, args.treatment_plants, args.wastewater_plants, args.outputs)
    else:
        COMMANDS[args.command](args.source, args.output)


if __name__ == "__main__":
    main()
