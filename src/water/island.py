"""Build, run and summarise the island-wide potable water supply model.

Monthly Pywr allocation over the 25 river basins, the six Digest reservoirs that
feed treatment plants, seven treatment plants and six supply zones. ``build``
reads SWIO basin inflows (results/water/inflows) and processed asset and supply
data; ``run`` solves a baseline and one replay per isolated asset. Decisions in
config/water/island.yaml are listed in docs/src/water/island-model-decisions.md.
"""

import argparse
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pywr.domains.river  # noqa: F401
import yaml
from pywr.model import Model
from pywr.recorders import NumpyArrayNodeRecorder, NumpyArrayStorageRecorder

INPUT_TABLES = [
    "network.json",
    "inflow-monthly.parquet",
    "environmental-flow.parquet",
    "demand-monthly.parquet",
    "storage-observed.parquet",
]


def _lonlat(frame):
    points = frame.geometry.to_crs(4326)
    return {name: [round(p.x, 5), round(p.y, 5)] for name, p in zip(frame.index, points)}


def effective_area_km2(dam, depth_m):
    """Catchment area whose basin-average SWIO runoff depth supplies the reservoir's published inflow.

    The larger of the local area and the area yielding the regulated yield; or, for a
    reservoir with feeder canals, the local area plus the area equivalent to the feeder volume.
    """
    area = dam["local_area_km2"]
    if "regulated_yield_mm3_per_year" in dam:
        area = max(area, dam["regulated_yield_mm3_per_year"] / depth_m)
    if "feeder_inflow_mm3_per_year" in dam:
        area += dam["feeder_inflow_mm3_per_year"] / depth_m
    return float(area)


def build(data, output, settings_path):
    """Write model inputs: the network as JSON and monthly inflow, demand and storage tables."""
    network = yaml.safe_load(settings_path.read_text())
    sources = network.pop("sources")
    paths = {name: data / path for name, path in sources.items()}
    dates = pd.date_range(network["start"], network["end"], freq="MS", name="date")
    opening = dates[0] - pd.offsets.MonthBegin()

    basins = gpd.read_parquet(paths["basins"]).set_index("basin_id")
    runoff = pd.read_parquet(paths["basin_runoff"]).pivot(index="date", columns="basin_id", values="runoff_m3")
    network["basins"] = {b: {"area_km2": float(basins.at[b, "area_km2"])} for b in basins.index}
    register = gpd.read_parquet(paths["reservoirs"]).set_index("name").to_crs(basins.crs)
    located = gpd.sjoin(register, basins.reset_index()[["basin_id", "geometry"]], how="left")
    positions = _lonlat(register)
    observed = pd.read_parquet(paths["observed_storage"])
    observed = observed.pivot(index="date", columns="reservoir_name", values="mean_storage_m3")
    for dam in network["reservoirs"].values():
        name = dam["register_name"]
        dam["basin"] = located.at[name, "basin_id"]
        dam["max_volume_m3"] = float(register.at[name, "capacity_m3"])
        basin_area = network["basins"][dam["basin"]]["area_km2"]
        depth_m = runoff[dam["basin"]].mean() * 12 / (basin_area * 1e6)
        dam["effective_area_km2"] = effective_area_km2(dam, depth_m)
        dam["area_fraction"] = dam["effective_area_km2"] / basin_area
        dam["initial_volume_m3"] = float(observed.at[opening, dam["level_series_name"]])
        dam["initial_volume_source"] = f"{opening:%B %Y} mean, Water Statistics Digest 2024 levels"
        dam["position"] = positions[name]
    plants = gpd.read_parquet(paths["treatment_plants"]).set_index("name")
    plant_positions = _lonlat(plants)
    for plant in network["plants"].values():
        plant["max_flow_m3d"] = float(plants.at[plant["register_name"], "capacity_m3_per_day"])
        plant["position"] = plant_positions[plant["register_name"]]
    for transfer in network["transfers"].values():
        transfer["max_flow_m3d"] = transfer["capacity_m3s"] * 86400

    vmf = pd.read_parquet(paths["environmental_flow"])
    vmf = vmf.pivot(index="month", columns="basin_id", values="environmental_flow_m3_per_day")
    production = pd.read_parquet(paths["supply_zone_production"]).set_index(["supply_zone", "date"])
    demand = pd.concat(
        {
            zone: production.loc[settings["production_name"]].loc[dates, ["surface_water_m3", "borehole_m3"]]
            for zone, settings in network["zones"].items()
        },
        names=["zone", "date"],
    ).rename(columns={"surface_water_m3": "surface_m3"})
    storage = observed[[dam["level_series_name"] for dam in network["reservoirs"].values()]]
    storage.columns = list(network["reservoirs"])

    output.mkdir(parents=True, exist_ok=True)
    runoff.loc[dates].to_parquet(output / "inflow-monthly.parquet")
    vmf.to_parquet(output / "environmental-flow.parquet")
    demand.reset_index().to_parquet(output / "demand-monthly.parquet")
    storage.loc[opening : dates[-1]].to_parquet(output / "storage-observed.parquet")
    (output / "network.json").write_text(json.dumps(network, indent=2) + "\n")


def run_case(network, inflow, demand, targets, costs, failed_asset=None, outage_month=None):
    """Solve one monthly replay. Returns one row per month, with volumes in m³ and storage at month end."""
    costs = {name: float(value) for name, value in costs.items()}
    dates = inflow.index
    days = dates.days_in_month.to_numpy()
    reservoirs, zones = network["reservoirs"], network["zones"]
    unlimited = float(
        (inflow.sum(axis=1).max() + sum(dam["max_volume_m3"] for dam in reservoirs.values())) / days.min()
    )
    nodes, edges, parameters, flows, states = [], [], {}, {}, {}

    def node(name, kind, **attrs):
        nodes.append({"name": name, "type": kind, **attrs})
        return name

    def edge(start, end):
        edges.append([start, end])

    def series(name, values):
        parameters[name] = {"type": "arrayindexed", "values": np.broadcast_to(values, len(dates)).tolist()}
        return name

    def gate(name, capacity, asset):
        """Capacity, or zero in the outage month for the failed asset."""
        if asset != failed_asset:
            return capacity
        return series(name, np.where(dates == outage_month, 0.0, capacity))

    for basin in inflow.columns:
        river = node(f"river_{basin}", "link")
        target = series(f"target_{basin}", targets[basin])
        gauge = node(f"mrf_{basin}", "rivergauge", mrf=target, mrf_cost=costs["environmental_mrf"])
        edge(river, gauge)
        edge(gauge, node(f"sea_{basin}", "output"))
        flows[f"outflow_{basin}_m3"] = f"sea_{basin}"
        flows[f"vmf_met_{basin}_m3"] = f"{gauge} Sublink 0"
        local_dams = {name: dam for name, dam in reservoirs.items() if dam["basin"] == basin}
        local_fraction = 1.0 - sum(dam["area_fraction"] for dam in local_dams.values())
        if local_fraction < 0:
            raise ValueError(f"Reservoir catchments exceed basin {basin}.")
        rate = series(f"local_{basin}", inflow[basin] * local_fraction / days)
        edge(node(f"local_{basin}", "input", min_flow=rate, max_flow=rate), river)
        for name, dam in local_dams.items():
            local_rate = inflow[basin].to_numpy() * dam["area_fraction"] / days
            rate = series(f"local_{name}", local_rate)
            source = node(f"local_{name}", "input", min_flow=rate, max_flow=rate)
            store = node(
                name,
                "storage",
                max_volume=dam["max_volume_m3"],
                initial_volume=dam["initial_volume_m3"],
                cost=f"cost_{name}",
            )
            # Above the reserve, storage is worth less than supply; below it, more.
            parameters[f"cost_{name}"] = {
                "type": "controlcurve",
                "storage_node": name,
                "control_curves": [network["reservoir_reserve_fraction"]],
                "values": [costs["reservoir"], costs["reservoir_reserve"]],
            }
            intake = node(f"intake_{name}", "link", max_flow=gate(f"intake_gate_{name}", unlimited, name))
            release = node(f"release_{name}", "link", max_flow=gate(f"release_gate_{name}", unlimited, name))
            downstream = node(f"downstream_{name}", "link", max_flow=series(f"pass_{name}", local_rate))
            for start, end in [(source, intake), (intake, store), (store, release), (release, downstream)]:
                edge(start, end)
            edge(downstream, river)
            flows[f"spill_{name}_m3"] = downstream
            if name == failed_asset:
                # An isolated reservoir keeps its contents; its local runoff passes downstream.
                bypass_rate = series(f"bypass_gate_{name}", np.where(dates == outage_month, local_rate, 0))
                bypass = node(f"bypass_{name}", "link", max_flow=bypass_rate)
                edge(source, bypass)
                edge(bypass, downstream)
            states[f"storage_{name}_m3"] = store

    for name, transfer in network["transfers"].items():
        capacity = gate(f"transfer_gate_{name}", transfer["max_flow_m3d"], name)
        link = node(name, "link", max_flow=capacity, cost=costs["interbasin_transfer"])
        edge(f"release_{transfer['from']}", link)
        edge(link, f"intake_{transfer['to']}")
        flows[f"transfer_{name}_m3"] = link

    zone_demand = demand.surface_m3.add(demand.borehole_m3).unstack("zone")
    for zone in zones:
        rate = series(f"demand_{zone}", zone_demand[zone].loc[dates].to_numpy() / days)
        node(f"zone_{zone}", "output", max_flow=rate, cost=costs["demand_municipal"])
        bore = series(f"borehole_{zone}", demand.borehole_m3.xs(zone, level="zone").loc[dates].to_numpy() / days)
        edge(node(f"borehole_{zone}", "input", min_flow=bore, max_flow=bore), f"zone_{zone}")
        flows[f"delivered_{zone}_m3"] = f"zone_{zone}"
        unlisted = node(f"unlisted_{zone}", "link", cost=costs["unlisted_intake"])
        for basin in network["unlisted_intakes"][zone]:
            edge(f"river_{basin}", unlisted)
        edge(unlisted, f"zone_{zone}")
        flows[f"unlisted_{zone}_m3"] = unlisted

    for name, plant in network["plants"].items():
        link = node(name, "link", max_flow=gate(f"plant_gate_{name}", plant["max_flow_m3d"], name))
        for intake in plant["intakes"]:
            edge(f"release_{intake}" if intake in reservoirs else intake, link)
        flows[f"plant_{name}_m3"] = link
        for zone in plant["zones"]:
            supply = node(f"supply_{name}_{zone}", "link")
            edge(link, supply)
            edge(supply, f"zone_{zone}")
            flows[f"supply_{name}_{zone}_m3"] = supply

    schema = {
        "metadata": {"title": "Mauritius potable water supply", "minimum_version": "1.0"},
        "timestepper": {"start": dates[0].date().isoformat(), "end": dates[-1].date().isoformat(), "timestep": "M"},
        "solver": {"name": "glpk"},
        "nodes": nodes,
        "edges": edges,
        "parameters": parameters,
    }
    model = Model.load(schema)
    flow_recorders = {col: NumpyArrayNodeRecorder(model, model.nodes[name]) for col, name in flows.items()}
    state_recorders = {col: NumpyArrayStorageRecorder(model, model.nodes[name]) for col, name in states.items()}
    model.check()
    model.run()

    monthly = pd.DataFrame({col: rec.data[:, 0] * days for col, rec in flow_recorders.items()}, index=dates)
    for col, recorder in state_recorders.items():
        monthly[col] = recorder.data[:, 0]
    for basin in inflow:
        monthly[f"runoff_{basin}_m3"] = inflow[basin]
        monthly[f"vmf_target_{basin}_m3"] = targets[basin] * days
    for zone in zones:
        monthly[f"demand_{zone}_m3"] = zone_demand[zone].loc[dates]
        monthly[f"borehole_{zone}_m3"] = demand.borehole_m3.xs(zone, level="zone").loc[dates]
        monthly[f"unserved_{zone}_m3"] = (monthly[f"demand_{zone}_m3"] - monthly[f"delivered_{zone}_m3"]).clip(lower=0)
    monthly["unserved_m3"] = monthly[[f"unserved_{zone}_m3" for zone in zones]].sum(axis=1)
    end_storage = monthly[list(states)].sum(axis=1)
    initial = sum(dam["initial_volume_m3"] for dam in reservoirs.values())
    storage_change = end_storage.diff().fillna(end_storage.iloc[0] - initial)
    monthly["balance_residual_m3"] = (
        inflow.sum(axis=1)
        + monthly[[f"borehole_{zone}_m3" for zone in zones]].sum(axis=1)
        - monthly[[f"delivered_{zone}_m3" for zone in zones]].sum(axis=1)
        - monthly[[f"outflow_{basin}_m3" for basin in inflow]].sum(axis=1)
        - storage_change
    )
    if monthly.balance_residual_m3.abs().max() > 0.01:
        raise ValueError(f"Island monthly water balance did not close for {failed_asset or 'baseline'}.")
    return monthly.rename_axis("date")


def _supplying_basins(network):
    basins = {dam["basin"] for dam in network["reservoirs"].values()}
    basins |= {i.removeprefix("river_") for p in network["plants"].values() for i in p["intakes"] if "river_" in i}
    return sorted(basins | {b for zone in network["unlisted_intakes"].values() for b in zone})


def run(inputs, output, costs_path):
    """Run the baseline and one replay per isolated plant, reservoir and transfer."""
    network = json.loads((inputs / "network.json").read_text())
    costs = pd.read_csv(costs_path, index_col="component")["cost"]
    inflow = pd.read_parquet(inputs / "inflow-monthly.parquet")
    demand = pd.read_parquet(inputs / "demand-monthly.parquet").set_index(["zone", "date"])
    vmf = pd.read_parquet(inputs / "environmental-flow.parquet")
    targets = vmf.loc[inflow.index.month].set_axis(inflow.index)
    # [D8] Each asset is isolated in the month of lowest runoff over the basins that supply the system.
    outage_month = inflow[_supplying_basins(network)].sum(axis=1).idxmin()

    baseline = run_case(network, inflow, demand, targets, costs)
    cases = [None, *network["plants"], *network["reservoirs"], *network["transfers"]]
    zones = list(network["zones"])
    summaries = []
    for failed in cases:
        monthly = run_case(network, inflow, demand, targets, costs, failed, outage_month) if failed else baseline
        scenario = failed or "baseline"
        (output / scenario).mkdir(parents=True, exist_ok=True)
        monthly.to_parquet(output / scenario / "monthly.parquet")
        row = {
            "scenario": scenario,
            "asset_type": next(
                (kind for kind in ["plants", "reservoirs", "transfers"] if failed in network[kind]), "baseline"
            ),
            "outage_month": outage_month.date().isoformat() if failed else None,
            "unserved_m3": monthly.unserved_m3.sum(),
            "outage_month_additional_unserved_m3": round(
                monthly.at[outage_month, "unserved_m3"] - baseline.at[outage_month, "unserved_m3"], 3
            ),
            "additional_unserved_m3": round(monthly.unserved_m3.sum() - baseline.unserved_m3.sum(), 3),
        }
        for zone in zones:
            row[f"additional_unserved_{zone}_m3"] = round(
                monthly[f"unserved_{zone}_m3"].sum() - baseline[f"unserved_{zone}_m3"].sum(), 3
            )
        row["max_abs_balance_residual_m3"] = monthly.balance_residual_m3.abs().max()
        summaries.append(row)
    pd.DataFrame(summaries).sort_values("additional_unserved_m3", ascending=False, kind="stable").to_csv(
        output / "outages.csv", index=False
    )

    observed = pd.read_parquet(inputs / "storage-observed.parquet")
    rows = []
    for name, dam in network["reservoirs"].items():
        end = baseline[f"storage_{name}_m3"]
        start = end.shift().fillna(dam["initial_volume_m3"])
        rows.append(
            pd.DataFrame(
                {
                    "reservoir": name,
                    "capacity_m3": dam["max_volume_m3"],
                    "modelled_month_end_m3": end,
                    "modelled_month_mean_proxy_m3": (start + end) / 2,
                    "observed_month_mean_m3": observed[name].loc[end.index],
                }
            )
        )
    pd.concat(rows).to_csv(output / "storage-validation.csv", index_label="date")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="Write model inputs")
    b.add_argument("data", type=Path, help="Data root, holding processed/ and results/")
    b.add_argument("output", type=Path)
    b.add_argument("config", type=Path)
    r = sub.add_parser("run", help="Run the baseline and outage replays")
    r.add_argument("inputs", type=Path)
    r.add_argument("output", type=Path)
    r.add_argument("costs", type=Path)
    args = parser.parse_args()
    if args.command == "build":
        build(args.data, args.output, args.config)
    else:
        run(args.inputs, args.output, args.costs)


if __name__ == "__main__":
    main()
