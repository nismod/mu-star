"""Monthly allocation and outage replay for the Port Louis supply network."""

import numpy as np
import pandas as pd
import pywr.domains.river  # noqa: F401
from pywr.model import Model
from pywr.recorders import NumpyArrayNodeRecorder, NumpyArrayStorageRecorder


def vmf(runoff_m3):
    """Return the 12 Pastor VMF targets in m³/day for each source basin."""
    days = pd.Series(runoff_m3.index.days_in_month, index=runoff_m3.index)
    month = runoff_m3.index.month
    monthly_rate = runoff_m3.groupby(month).sum().div(days.groupby(month).sum(), axis=0)
    annual_rate = runoff_m3.sum() / days.sum()
    fraction = np.select([monthly_rate <= 0.4 * annual_rate, monthly_rate <= 0.8 * annual_rate], [0.6, 0.45], 0.3)
    return monthly_rate * fraction


def run_case(network, inflow, demand, targets, costs, failed_asset=None, outage_month=None):
    """Solve one replay and return monthly volumes and reservoir states."""
    costs = {name: float(value) for name, value in costs.items()}
    dates = inflow.index
    days = dates.days_in_month.to_numpy()
    nodes, edges, parameters = [], [], {}
    capacity_m3d = float(
        (inflow.sum(axis=1).max() + sum(dam["max_volume_m3"] for dam in network["reservoirs"].values())) / days.min()
    )
    flow_recorders, storage_recorders = {}, {}

    def node(name, kind, **attrs):
        nodes.append({"name": name, "type": kind, **attrs})
        return name

    def edge(start, end):
        edges.append([start, end])

    def series(name, values):
        parameters[name] = {"type": "arrayindexed", "values": np.broadcast_to(values, len(dates)).tolist()}
        return name

    def gate(name, capacity, asset):
        if asset != failed_asset:
            return capacity
        return series(name, np.where(dates == outage_month, 0.0, capacity))

    for basin in inflow.columns:
        river = node(f"river_{basin}", "link")
        gauge = node(
            f"mrf_{basin}",
            "rivergauge",
            mrf=series(f"target_{basin}", targets[basin]),
            mrf_cost=costs["environmental_mrf"],
        )
        edge(river, gauge)
        edge(gauge, node(f"sea_{basin}", "output"))
        flow_recorders[f"sea_{basin}_m3"] = f"sea_{basin}"
        flow_recorders[f"mrf_{basin}_m3"] = f"{gauge} Sublink 0"
        # Split local inflow once so reservoir catchments are also counted in the basin outlet.
        reservoirs = {name: dam for name, dam in network["reservoirs"].items() if dam["basin"] == basin}
        local_fraction = 1.0 - sum(dam["area_fraction"] for dam in reservoirs.values())
        if local_fraction < 0:
            raise ValueError(f"Reservoir catchments exceed source basin {basin}.")
        local = f"local_{basin}"
        rate = series(local, inflow[basin] * local_fraction / days)
        edge(node(local, "input", min_flow=rate, max_flow=rate), river)
        for name, dam in reservoirs.items():
            local_rate = inflow[basin].to_numpy() * dam["area_fraction"] / days
            rate = series(f"local_{name}", local_rate)
            source = node(f"local_{name}", "input", min_flow=rate, max_flow=rate)
            storage = node(
                name,
                "storage",
                max_volume=dam["max_volume_m3"],
                initial_volume=dam["initial_volume_m3"],
                cost=costs["reservoir"],
            )
            intake = node(f"intake_{name}", "link", max_flow=gate(f"intake_gate_{name}", capacity_m3d, name))
            release = node(f"release_{name}", "link", max_flow=gate(f"release_gate_{name}", capacity_m3d, name))
            edge(source, intake)
            edge(intake, storage)
            edge(storage, release)
            downstream = node(f"downstream_{name}", "link")
            edge(release, downstream)
            edge(downstream, river)
            if name == failed_asset:
                bypass = node(
                    f"bypass_{name}",
                    "link",
                    max_flow=series(f"bypass_gate_{name}", np.where(dates == outage_month, local_rate, 0)),
                )
                edge(source, bypass)
                edge(bypass, downstream)
            storage_recorders[f"storage_{name}_m3"] = storage

    for name, transfer in network["transfers"].items():
        link = node(name, "link", max_flow=transfer["max_flow_m3d"], cost=costs["interbasin_transfer"])
        edge(transfer["from"], link)
        edge(link, f"intake_{transfer['to']}")
        flow_recorders[f"{name}_m3"] = link

    municipal = node(
        "municipal", "output", max_flow=series("demand", demand.sum(axis=1) / days), cost=costs["demand_municipal"]
    )
    borehole_rate = series("borehole", demand["borehole_m3"] / days)
    edge(node("borehole", "input", min_flow=borehole_rate, max_flow=borehole_rate), municipal)
    for name, plant in network["plants"].items():
        intake = plant["intake"]
        if intake in network["reservoirs"]:
            intake = f"release_{intake}"
        link = node(name, "link", max_flow=gate(f"plant_gate_{name}", plant["max_flow_m3d"], name))
        edge(intake, link)
        edge(link, municipal)
        flow_recorders[f"{name}_m3"] = link
    flow_recorders["delivered_m3"] = municipal

    schema = {
        "metadata": {"title": "Port Louis water supply", "minimum_version": "1.0"},
        "timestepper": {"start": dates[0].date().isoformat(), "end": dates[-1].date().isoformat(), "timestep": "M"},
        "solver": {"name": "glpk"},
        "nodes": nodes,
        "edges": edges,
        "parameters": parameters,
    }
    model = Model.load(schema)
    flows = {col: NumpyArrayNodeRecorder(model, model.nodes[name]) for col, name in flow_recorders.items()}
    states = {col: NumpyArrayStorageRecorder(model, model.nodes[name]) for col, name in storage_recorders.items()}
    model.check()
    model.run()

    monthly = pd.DataFrame({col: rec.data[:, 0] * days for col, rec in flows.items()}, index=dates)
    monthly["demand_m3"] = demand.sum(axis=1)
    monthly["runoff_m3"] = inflow.sum(axis=1)
    monthly["borehole_m3"] = demand["borehole_m3"]
    monthly["unserved_m3"] = (monthly["demand_m3"] - monthly["delivered_m3"]).clip(lower=0)
    for basin in inflow:
        monthly[f"mrf_target_{basin}_m3"] = targets[basin] * days
    for col, recorder in states.items():
        monthly[col] = recorder.data[:, 0]
    end_storage = monthly[list(states)].sum(axis=1)
    initial = sum(dam["initial_volume_m3"] for dam in network["reservoirs"].values())
    monthly["storage_change_m3"] = end_storage.diff().fillna(end_storage.iloc[0] - initial)
    monthly["balance_residual_m3"] = (
        monthly["runoff_m3"]
        + monthly["borehole_m3"]
        - monthly["delivered_m3"]
        - monthly[[f"sea_{basin}_m3" for basin in inflow]].sum(axis=1)
        - monthly["storage_change_m3"]
    )
    if monthly["balance_residual_m3"].abs().max() > 0.001:
        raise ValueError(f"Port Louis monthly water balance did not close for {failed_asset or 'baseline'}.")
    return monthly
