"""Baseline assignment of peak-period demand (journeys to work and, if enabled,
to school) on the multimodal network.

Uses transport_flow_model sequential assignment, capacity constrained (bus and
metro links have finite capacity; roads are unconstrained unless
road.capacity_constrained is true).

Outputs
    link-flows.parquet    edge_id, layer, mode, asset_id, flow (persons in period),
                          capacity, utilisation
    paths.parquet         tfm path table: origin_id, destination_id, flow, edge_path, cost
                          (the base for disruption)
    od-journeys.parquet   origin_id, destination_id, mode, flow, time_min, length_km,
                          fare (exact stage fares where stage data exist), cost
                          (means per trip) and *_total (summed over flow)
    purpose-shares.parquet origin_id, destination_id, purpose, share: each node
                          pair's demand by purpose (purposes share paths)
    unassigned.parquet    origin_id, destination_id, mode, value
    summary.json          totals by mode; node pairs dropped under
                          assignment.min_od_flow (their flow is moved to the
                          origin's other pairs); loading rounds
    rounds.parquet        one row per loading round of each assignment pass
                          (pass, round, origins_searched, pairs_routed,
                          pairs_pending, flow_pending, flow_loaded,
                          links_saturated, seconds)
"""

import json
import logging

import click
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from transport_flow_model import AssignmentResult, Demand, Network, assign

from transport.costs import journey_metrics, od_metrics
from transport.fares import path_fares
from transport.land import drop_small_od, read_config

NETWORK_COLUMNS = ["edge_id", "edge_from", "edge_to", "cost", "capacity"]


def load_network(links: pd.DataFrame) -> Network:
    # Infinite capacity (roads, walking) is unconstrained in tfm.
    return Network(links[NETWORK_COLUMNS].copy())


def mode_of(node_ids: pd.Series) -> pd.Series:
    """zone/<id>/<mode> -> <mode> (car, bus or metro)."""
    return node_ids.str.rsplit("/", n=1).str[-1]


@click.command()
@click.option("--config", "config_path", required=True)
@click.option("--links", "links_path", required=True)
@click.option("--demand", "demand_path", required=True)
@click.option("--output-link-flows", required=True)
@click.option("--output-paths", required=True)
@click.option("--output-od-journeys", required=True)
@click.option("--output-unassigned", required=True)
@click.option("--output-summary", required=True)
@click.option("--output-purpose-shares", required=True)
@click.option("--output-rounds", required=True)
@click.option("--island", default=None)
@click.option("--scenario", default=None)
@click.option("--metro-fare-stages", default="")
def main(
    config_path,
    links_path,
    demand_path,
    output_link_flows,
    output_paths,
    output_od_journeys,
    output_unassigned,
    output_summary,
    output_purpose_shares,
    output_rounds,
    island,
    scenario,
    metro_fare_stages,
):
    # tfm logs each capacity-constrained loading round at INFO.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    cfg = read_config(config_path, island=island, scenario=scenario)
    links = pd.read_parquet(links_path)
    network = load_network(links)
    demand = pd.read_parquet(demand_path)
    if "purpose" not in demand:
        demand["purpose"] = "work"
    od = demand.groupby(["origin_id", "destination_id"], as_index=False)["value"].sum()
    assignment = cfg.get("assignment") or {}
    od, small_od = drop_small_od(od, float(assignment.get("min_od_flow", 0.0)))
    logging.info(
        f"Node pairs: {small_od['pairs_kept']:,} of {small_od['pairs']:,} kept (min {small_od['min_od_flow']}); "
        f"{small_od['value_moved']:.0f} moved to kept pairs, {small_od['value_lost']:.0f} lost"
    )
    by_purpose = demand.groupby(["origin_id", "destination_id", "purpose"], as_index=False)["value"].sum()
    by_purpose["share"] = by_purpose["value"] / by_purpose.groupby(["origin_id", "destination_id"])["value"].transform(
        "sum"
    )
    by_purpose[["origin_id", "destination_id", "purpose", "share"]].to_parquet(output_purpose_shares, index=False)

    options = dict(
        capacity_constrained=True,
        directed=True,
        residual_tolerance=float(assignment.get("residual_tolerance", 0.0)),
        min_residual_flow=float(assignment.get("min_residual_flow", 0.0)),
    )
    result = assign(network, Demand(od), "sequential", include_paths=True, **options)
    paths = result.paths.to_pandas()
    unassigned = result.unassigned.to_pandas()
    rounds = [result.rounds.to_pandas().assign(**{"pass": 1})]
    reports = {"pass_1": dict(result.report)}
    # Link totals in network link order; replaced by the second pass's totals,
    # which include the first pass's loads.
    assigned_flows = result.link_flows

    if cfg["mode_split"]["pt_overflow"] == "car":
        # Second pass: bus/metro trips that did not fit go by car, on top of the first-pass loads.
        is_pt = mode_of(unassigned.origin_id).isin(["bus", "metro"])
        overflow = unassigned[is_pt].copy()
        if len(overflow):
            for column in ("origin_id", "destination_id"):
                overflow[column] = overflow[column].str.replace(r"/(bus|metro)$", "/car", regex=True)
            loaded = links[NETWORK_COLUMNS].copy()
            loaded = loaded.merge(result.link_flows.to_pandas()[["edge_id", "flow"]], on="edge_id")
            second = assign(Network(loaded), Demand(overflow), "sequential", include_paths=True, **options)
            paths = pd.concat([paths, second.paths.to_pandas()], ignore_index=True)
            unassigned = pd.concat([unassigned[~is_pt], second.unassigned.to_pandas()], ignore_index=True)
            rounds.append(second.rounds.to_pandas().assign(**{"pass": 2}))
            reports["pass_2"] = dict(second.report)
            # tfm counts the network's existing "flow" as occupied capacity and
            # includes it in the returned link totals.
            assigned_flows = second.link_flows

    rounds = pd.concat(rounds, ignore_index=True)
    rounds.to_parquet(output_rounds, index=False)

    # Link totals from tfm, rather than by exploding the path lists (one Python
    # object per path element, too many on a large network).
    edge_flow = pd.Series(
        assigned_flows["flow"].to_numpy(zero_copy_only=False),
        index=assigned_flows["edge_id"].to_pandas(),
    )
    link_flows = links[["edge_id", "layer", "mode", "asset_id", "capacity"]].copy()
    link_flows["flow"] = link_flows["edge_id"].map(edge_flow).fillna(0.0)
    link_flows["utilisation"] = link_flows["flow"] / link_flows["capacity"]
    link_flows.to_parquet(output_link_flows, index=False)

    # Saved in tfm's path schema so that disrupt() can take it as the base.
    base = AssignmentResult.from_tables(
        pa.Table.from_pandas(link_flows[["edge_id", "flow"]], preserve_index=False),
        paths=pa.Table.from_pandas(paths, preserve_index=False),
    )
    pq.write_table(base.paths, output_paths)

    stage_cfg = cfg["cost"].get("stage_fares") or {}
    metro_stages = pd.read_csv(metro_fare_stages, dtype=str) if metro_fare_stages else None

    def fare_fn(p, edge_table):
        return path_fares(p, edge_table, stage_cfg.get("bus"), stage_cfg.get("metro"), metro_stages)

    journeys = od_metrics(journey_metrics(paths, links, fare_fn), ("time_min", "length_km", "fare", "cost"))
    journeys["mode"] = mode_of(journeys["origin_id"])
    journeys.to_parquet(output_od_journeys, index=False)

    unassigned["mode"] = mode_of(unassigned["origin_id"])
    unassigned.to_parquet(output_unassigned, index=False)

    by_mode = journeys.groupby("mode")[["flow", "time_min_total", "length_km_total", "fare_total", "cost_total"]].sum()
    pt_links = link_flows[link_flows.layer.isin(["bus", "metro"])]
    summary = {
        "demand": float(demand.value.sum()),
        "small_od_pairs": small_od,
        "loading": {"rounds": len(rounds), **reports},
        "assigned": float(journeys.flow.sum()),
        "unassigned_by_mode": unassigned.groupby("mode")["value"].sum().to_dict(),
        "by_mode": by_mode.to_dict(orient="index"),
        "pt_links_at_capacity": int((pt_links.utilisation >= 0.999).sum()),
        "demand_by_purpose": demand.groupby("purpose")["value"].sum().to_dict(),
        "currency": cfg["cost"]["currency"],
    }
    with open(output_summary, "w") as fh:
        json.dump(summary, fh, indent=2, default=float)


if __name__ == "__main__":
    main()
