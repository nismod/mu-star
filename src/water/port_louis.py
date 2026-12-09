"""Build model inputs for, run and summarize the Port Louis pilot.

Reads only processed data (see workflow/0-preprocess/water.smk) and writes results.
"""

import argparse
import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
import xarray as xr
import yaml

from water.pilot import run_case, vmf
from water.swio import monthly_volumes

INPUT_TABLES = [
    "network.json",
    "inflow-monthly.parquet",
    "environmental-flow.parquet",
    "demand-monthly.parquet",
    "storage-observed.parquet",
    "flow-validation.parquet",
]


def _supply(paths, network, dates):
    production = pd.read_parquet(paths["supply_zone_production"])
    zone = production.loc[production.supply_zone.eq(network["zone"])].set_index("date")
    if zone.empty:
        raise ValueError(f"No production series for supply zone {network['zone']!r}.")
    demand = zone.loc[dates, ["surface_water_m3", "borehole_m3", "source"]].rename(
        columns={"surface_water_m3": "surface_m3"}
    )

    levels = pd.read_parquet(paths["reservoir_levels"]).set_index(["reservoir_name", "date"])
    level_dates = dates.insert(0, dates[0] - pd.offsets.MonthBegin()).rename("date")
    observed = pd.DataFrame(
        {
            name: levels.loc[dam["level_series_name"]].mean_level_pct.loc[level_dates] * dam["max_volume_m3"] / 100
            for name, dam in network["reservoirs"].items()
        },
        index=level_dates,
    )
    observed["source"] = f"{levels.source.iloc[0]} monthly means"
    return demand, observed


def _validation(paths, settings, runoff, catchments):
    hdb = pd.read_parquet(paths["hdb_flows"]).dropna(subset=["volume_m3"]).set_index("date")
    grdc = pd.read_parquet(paths["grdc_flows"]).set_index("date")
    results = []
    for station, config in settings.items():
        modeled = runoff[station].rename("swio_m3")
        observations = {"HDB": hdb.loc[hdb.station_id.eq(station), "volume_m3"]}
        if "grdc" in config:
            observations["GRDC"] = grdc.loc[grdc.grdc_station_id.eq(config["grdc"]), "volume_m3"]
        area = catchments.at[station, "delineated_catchment_area_km2"]
        for source, values in observations.items():
            table = pd.concat([modeled, values.rename("observed_m3")], axis=1, join="inner").dropna()
            results.append(
                table.assign(station_id=station, basin_id=config["basin"], source=source, catchment_area_km2=area)
            )
    return pd.concat(results).rename_axis("date")


def build(processed, output, settings_path, gauge_catchments):
    network = yaml.safe_load(settings_path.read_text())
    sources = network.pop("sources")
    paths = {name: processed / path for name, path in sources.items()}

    basins = gpd.read_parquet(paths["basins"]).set_index("basin_id")
    source_basins = sorted({dam["basin"] for dam in network["reservoirs"].values()})
    basins = basins.loc[source_basins]
    reservoirs = gpd.read_parquet(paths["reservoirs"]).set_index("name")
    plants = gpd.read_parquet(paths["treatment_plants"]).set_index("name")
    for dam in network["reservoirs"].values():
        dam["max_volume_m3"] = float(reservoirs.at[dam["register_name"], "capacity_m3"])
        dam["area_fraction"] = float(dam["local_area_km2"] / basins.at[dam["basin"], "area_km2"])
        dam["source"] = sources["reservoirs"]
    for plant in network["plants"].values():
        plant["max_flow_m3d"] = float(plants.at[plant["register_name"], "capacity_m3_per_day"])
        plant["source"] = sources["treatment_plants"]
    for transfer in network["transfers"].values():
        transfer["max_flow_m3d"] = transfer["capacity_m3s"] * 86400
        transfer["source"] = "Mauritius Water Resources Unit, Reservoirs"

    dates = pd.date_range(network["start"], network["end"], freq="MS", name="date")
    demand, observed = _supply(paths, network, dates)
    for name, dam in network["reservoirs"].items():
        dam["initial_volume_m3"] = float(observed[name].iloc[0])
        dam["initial_volume_source"] = f"October 2023 mean, {observed['source'].iloc[0]}"

    stations = list(network["validation_gauges"])
    catchments = gpd.read_parquet(gauge_catchments).set_index("station_id")
    missing = sorted(set(stations) - set(catchments.index))
    if missing:
        raise ValueError(f"No delineated drainage area for validation gauges {missing}.")
    catchments = catchments.loc[stations].to_crs(basins.crs)
    areas_of_interest = pd.concat([basins[["geometry"]], catchments[["geometry"]]])
    with xr.open_dataset(paths["swio_runoff"]) as runoff_depth:
        integrated = monthly_volumes(runoff_depth, areas_of_interest)
    runoff = integrated[source_basins]
    comparisons = _validation(paths, network["validation_gauges"], integrated[stations], catchments)
    output.mkdir(parents=True, exist_ok=True)
    runoff.assign(source=sources["swio_runoff"]).to_parquet(output / "inflow-monthly.parquet")
    vmf(runoff).rename_axis("month").assign(source="Pastor VMF from SWIO").to_parquet(
        output / "environmental-flow.parquet"
    )
    demand.to_parquet(output / "demand-monthly.parquet")
    observed.to_parquet(output / "storage-observed.parquet")
    comparisons.to_parquet(output / "flow-validation.parquet")
    (output / "network.json").write_text(json.dumps(network, indent=2) + "\n")


def run(inputs, output, costs_path):
    network = json.loads((inputs / "network.json").read_text())
    costs = pd.read_csv(costs_path, index_col="component")["cost"]
    runoff = pd.read_parquet(inputs / "inflow-monthly.parquet").drop(columns="source")
    demand = pd.read_parquet(inputs / "demand-monthly.parquet").drop(columns="source")
    vmf_profile = pd.read_parquet(inputs / "environmental-flow.parquet").drop(columns="source")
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

    gauges = pd.read_parquet(inputs / "flow-validation.parquet")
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
    pd.DataFrame(metrics).to_csv(output / "runoff-validation.csv", index=False)
    observed = pd.read_parquet(inputs / "storage-observed.parquet")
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
    pd.concat(storage_rows).to_csv(output / "storage-validation.csv", index_label="date")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["build", "run"])
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("--gauge-catchments", type=Path, help="Delineated gauge drainage areas (build)")
    args = parser.parse_args()
    if args.command == "build":
        if args.gauge_catchments is None:
            parser.error("build requires --gauge-catchments")
        build(args.input, args.output, args.config, args.gauge_catchments)
    else:
        run(args.input, args.output, args.config)


if __name__ == "__main__":
    main()
