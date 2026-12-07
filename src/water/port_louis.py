"""Preprocess, run and summarize the Port Louis pilot."""

import argparse
import calendar
import json
from pathlib import Path

import geopandas as gpd
import openpyxl
import pandas as pd
import yaml

from water.pilot import run_case, vmf
from water.swio import monthly_runoff

MONTHS = {month: i for i, month in enumerate(calendar.month_abbr) if i}


def _digest(path, network, dates):
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = list(book["Table 40"].values)
        zone_column = next(i for i, cell in enumerate(rows[4]) if str(cell).replace("-", "").strip() == "Port Louis")
        year = None
        production = {}
        for row in rows[6:]:
            label = str(row[0]).strip()
            if label.isdigit():
                year = int(label)
            elif label in MONTHS:
                date = pd.Timestamp(year, MONTHS[label], 1)
                production[date] = [float(v) * 1e6 for v in row[zone_column : zone_column + 2]]
        demand = pd.DataFrame.from_dict(production, orient="index", columns=["surface_m3", "borehole_m3"]).loc[dates]

        rows = list(book["Table 39"].values)
        mean_columns = {int(v): i for i, v in enumerate(rows[4]) if isinstance(v, int)}
        storage = {}
        for name, dam in network["reservoirs"].items():
            register_name = dam["register_name"].lower()
            header = next(
                i
                for i, row in enumerate(rows[6:], start=6)
                if any(register_name in str(v).lower() and "(capacity" in str(v).lower() for v in row[:2])
            )
            storage[name] = {
                date: float(rows[header + date.month][mean_columns[date.year]]) * dam["max_volume_m3"] / 100
                for date in dates.insert(0, dates[0] - pd.offsets.MonthBegin())
            }
        observed = pd.DataFrame(storage).rename_axis("date")
    finally:
        book.close()
    demand["source"] = "Water Statistics Digest 2024, Table 40"
    observed["source"] = "Water Statistics Digest 2024, Table 39 monthly means"
    return demand, observed


def _validation(roots, settings, runoff, catchments):
    hdb = pd.read_csv(roots["hdb_flows"])
    results = []
    for station, config in settings.items():
        basin = config["basin"]
        modeled = runoff[station].rename("swio_m3")
        selected = hdb.loc[hdb.station_code.eq(station)].dropna(subset=["volume_Mm3"])
        observed = selected.assign(date=pd.to_datetime(selected[["year", "month"]].assign(day=1)))
        distinct = observed[["date", "volume_Mm3"]].drop_duplicates().set_index("date")
        if not distinct.index.is_unique:
            raise ValueError(f"Conflicting HDB streamflows for {station}.")
        observations = {"HDB": distinct["volume_Mm3"] * 1e6}
        if "grdc" in config:
            raw = pd.read_csv(roots[config["grdc"]], sep=";", comment="#", encoding="latin1")
            daily = raw[" Value"].where(raw[" Value"] >= 0).set_axis(pd.to_datetime(raw["YYYY-MM-DD"])) * 86400
            monthly = daily.resample("MS")
            count = monthly.count()
            observations["GRDC"] = monthly.sum().loc[count.eq(count.index.days_in_month)]
        area = catchments.at[station, "delineated_area_km2"]
        for source, values in observations.items():
            table = pd.concat([modeled, values.rename("observed_m3")], axis=1, join="inner").dropna()
            results.append(table.assign(station_id=station, basin=basin, source=source, catchment_area_km2=area))
    return pd.concat(results).rename_axis("date")


def preprocess(incoming, output, settings_path, gauge_catchments):
    network = yaml.safe_load(settings_path.read_text())
    sources = network.pop("sources")
    roots = {name: incoming / path for name, path in sources.items()}
    for gauge in network["validation_gauges"].values():
        station = gauge.get("grdc")
        if station:
            roots[station] = incoming / f"Natural/Hydrology/GRDC/{station}_Q_Day.csv"

    basins = gpd.read_file(roots["basins"]).dissolve(by="main_basin")
    source_basins = sorted({dam["basin"] for dam in network["reservoirs"].values()})
    basins = basins.loc[source_basins]
    areas = basins.area / 1e6
    reservoirs = gpd.read_file(roots["reservoirs"]).set_index("name")
    plants = gpd.read_file(roots["plants"]).set_index("Name")
    for dam in network["reservoirs"].values():
        dam["max_volume_m3"] = float(reservoirs.at[dam["register_name"], "capacity_Mm3"]) * 1e6
        dam["area_fraction"] = float(dam["local_area_km2"] / areas[dam["basin"]])
        dam["source"] = sources["reservoirs"]
    for plant in network["plants"].values():
        plant["max_flow_m3d"] = float(plants.at[plant["register_name"], "cap_m3d"])
        plant["source"] = sources["plants"]
    for transfer in network["transfers"].values():
        transfer["max_flow_m3d"] = transfer["capacity_m3s"] * 86400
        transfer["source"] = "Mauritius Water Resources Unit, Reservoirs"

    dates = pd.date_range(network["start"], network["end"], freq="MS", name="date")
    demand, observed = _digest(roots["digest"], network, dates)
    for name, dam in network["reservoirs"].items():
        dam["initial_volume_m3"] = float(observed[name].iloc[0])
        dam["initial_volume_source"] = f"October 2023 mean, {observed['source'].iloc[0]}"

    # Integrate gauge drainage areas in the same pass over the runoff archive.
    stations = list(network["validation_gauges"])
    catchments = gpd.read_file(gauge_catchments).set_index("station")
    missing = sorted(set(stations) - set(catchments.index))
    if missing:
        raise ValueError(f"No delineated drainage area for validation gauges {missing}.")
    catchments = catchments.loc[stations].to_crs(basins.crs)
    areas_of_interest = pd.concat([basins[["geometry"]], catchments[["geometry"]]])
    integrated = monthly_runoff(roots["swio"], areas_of_interest)
    runoff = integrated[source_basins]
    comparisons = _validation(roots, network["validation_gauges"], integrated[stations], catchments)
    output.mkdir(parents=True, exist_ok=True)
    runoff.assign(source=sources["swio"]).to_parquet(output / "inflow_monthly.parquet")
    vmf(runoff).rename_axis("month").assign(source="Pastor VMF from SWIO").to_parquet(
        output / "environmental_flow.parquet"
    )
    demand.to_parquet(output / "demand_monthly.parquet")
    observed.to_parquet(output / "storage_observed.parquet")
    comparisons.to_parquet(output / "flow_validation.parquet")
    (output / "network.json").write_text(json.dumps(network, indent=2) + "\n")


def run(processed, output, costs_path):
    network = json.loads((processed / "network.json").read_text())
    costs = pd.read_csv(costs_path, index_col="component")["cost"]
    runoff = pd.read_parquet(processed / "inflow_monthly.parquet").drop(columns="source")
    demand = pd.read_parquet(processed / "demand_monthly.parquet").drop(columns="source")
    vmf_profile = pd.read_parquet(processed / "environmental_flow.parquet").drop(columns="source")
    inflow = runoff.loc[demand.index]
    targets = vmf_profile.loc[inflow.index.month].set_axis(inflow.index)
    outage_month = inflow.sum(axis=1).idxmin()
    summaries = []
    baseline = run_case(network, inflow, demand, targets, costs)
    cases = [None, *network["plants"], *network["reservoirs"]]
    for failed in cases:
        monthly = run_case(network, inflow, demand, targets, costs, failed, outage_month) if failed else baseline
        destination = output / (failed or "baseline")
        destination.mkdir(parents=True, exist_ok=True)
        monthly.to_parquet(destination / "monthly.parquet")
        summary = {
            "scenario": failed or "baseline",
            "outage_month": outage_month.date().isoformat() if failed else None,
            "delivered_m3": monthly.delivered_m3.sum(),
            "unserved_m3": monthly.unserved_m3.sum(),
            "outage_month_unserved_m3": monthly.at[outage_month, "unserved_m3"],
            "outage_month_additional_unserved_m3": (
                round(monthly.at[outage_month, "unserved_m3"] - baseline.at[outage_month, "unserved_m3"], 6)
                if failed
                else 0.0
            ),
            "max_abs_balance_residual_m3": monthly.balance_residual_m3.abs().max(),
        }
        pd.DataFrame([summary]).to_csv(destination / "summary.csv", index=False)
        summaries.append(summary)
    ranking = pd.DataFrame(summaries)
    ranking["additional_unserved_m3"] = (ranking.unserved_m3 - baseline.unserved_m3.sum()).round(6)
    ranking.sort_values("outage_month_additional_unserved_m3", ascending=False, kind="stable").to_csv(
        output / "outages.csv", index=False
    )

    gauges = pd.read_parquet(processed / "flow_validation.parquet")
    metrics = []
    for (station, source), rows in gauges.groupby(["station_id", "source"]):
        m, o = rows.swio_m3, rows.observed_m3
        metrics.append(
            {
                "station_id": station,
                "source": source,
                "catchment_area_km2": rows.catchment_area_km2.iloc[0],
                "months": len(rows),
                "volume_bias_pct": (m.sum() / o.sum() - 1) * 100,
                "monthly_correlation": m.corr(o),
            }
        )
    pd.DataFrame(metrics).to_csv(output / "runoff_validation.csv", index=False)
    observed = pd.read_parquet(processed / "storage_observed.parquet")
    storage_rows = []
    for name in network["reservoirs"]:
        prior = float(network["reservoirs"][name]["initial_volume_m3"])
        end = baseline[f"storage_{name}_m3"]
        start = end.shift().fillna(prior)
        storage_rows.append(
            pd.DataFrame(
                {
                    "asset_id": name,
                    "modeled_month_end_m3": end,
                    "modeled_month_mean_proxy_m3": (start + end) / 2,
                    "observed_month_mean_m3": observed[name].loc[end.index],
                }
            )
        )
    pd.concat(storage_rows).to_csv(output / "storage_validation.csv", index_label="date")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["preprocess", "run"])
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("--gauge-catchments", type=Path, help="Delineated gauge drainage areas (preprocess)")
    args = parser.parse_args()
    if args.command == "preprocess":
        if args.gauge_catchments is None:
            parser.error("preprocess requires --gauge-catchments")
        preprocess(args.input, args.output, args.config, args.gauge_catchments)
    else:
        run(args.input, args.output, args.config)


if __name__ == "__main__":
    main()
