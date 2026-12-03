"""Unmet demand when each line and transformer of the distribution network is failed individually in turn, from the
connectivity of the network (N-1 criticality).

The distribution network is the lines and transformers with neither end above ``max_radial_line_voltage_kv``. It is in
radial operation, the normal operation of distribution networks. Each supply point feeds the nodes of its service area
(``area_bus_id`` in ``service_weights_nodes.csv``) from its substation, along a shortest-path tree (not a minimum
spanning tree) through the area's lines and transformers. The substation is the supply point's bus and the buses of
the distribution network that transformers join to it, such as the 22 kV bus of a 66/22/11 kV substation whose 11 kV
bus is the supply point. The area's other lines and transformers, and those between areas, are open (``in_service`` is
false), as are those the network marks as out of service (``in_service`` false), such as an operator's normally open
points. A failed line or transformer cuts off the nodes downstream of it until it is repaired: switching, which could
restore supply to some of them through another path, is not modelled. A part cut off keeps supply only from a plant of a
``grid_forming_carriers`` type (thermal, hydro) within it, up to the plant's capacity. The transformers within a
substation fail with it, and the lines that the build adds from a substation or plant to the nearest road
(connections, with a ``source`` ending in ``_anchor``) with the substation or plant: neither fails separately.

Without switching, a power flow would give the same unmet demand: in radial operation, a failure cuts off the nodes
downstream of the failed line or transformer and can only reduce the flows on the lines and transformers that remain
in service. ``energy.criticality`` therefore uses this analysis for the distribution network, and a linear optimal
power flow for the meshed network above it.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

import networkx as nx
import pandas as pd


def given_in_service(branches: pd.DataFrame) -> pd.Series:
    """Return each line's or transformer's ``in_service`` where the network gives it (true, or false for a normally
    open one), and None where it does not."""
    if "in_service" not in branches:
        return pd.Series(None, index=branches.index, dtype=object)
    return branches["in_service"].astype(object).where(branches["in_service"].notna(), None)


def substation_buses(
    transformers: pd.DataFrame, supply_points: Iterable[str], distribution_buses: Collection[str]
) -> dict[str, set[str]]:
    """Return the buses of each supply point's substation in the distribution network: the supply point's bus and the
    ``distribution_buses`` that ``transformers`` (``bus0`` and ``bus1``) join to it, through buses of any voltage."""
    graph = nx.Graph()
    graph.add_edges_from(zip(transformers["bus0"].astype(str), transformers["bus1"].astype(str)))
    distribution_buses = set(distribution_buses)
    return {
        point: {point} | (nx.node_connected_component(graph, point) & distribution_buses if point in graph else set())
        for point in map(str, supply_points)
    }


# What a line or transformer in service cuts off when it fails: the nodes' share of their island's demand, the capacity
# of their plants (MW), and whether one of those plants can supply a part cut off (``grid_forming_carriers``).
CUT_COLUMNS = {"service_weight": float, "plant_capacity_mw": float, "has_grid_forming_plant": bool}


def _area_failures(
    area_branches: pd.DataFrame, supply_point: str, substation: set[str], node_values: pd.DataFrame
) -> tuple[pd.DataFrame, float]:
    """Return, for one service area, what each line or transformer in service cuts off when it fails, and the service
    weight of the nodes that the area's lines and transformers do not join to its substation.

    The lines and transformers in service are those on the shortest paths from the buses of the ``substation`` of
    ``supply_point`` through ``area_branches`` (``bus0``, ``bus1`` and ``length``); of two between the same nodes, the
    shorter. ``node_values`` has the ``CUT_COLUMNS`` of each node of the area. Returns a frame indexed by the id of each
    line or transformer in service, with the ``CUT_COLUMNS`` of the nodes downstream of it.
    """
    graph = nx.Graph()
    graph.add_nodes_from([supply_point, *node_values.index])
    # The other buses of the substation are fed with the supply point's: links of no length that do not fail.
    graph.add_edges_from((supply_point, bus, {"weight": 0.0, "branch": None}) for bus in substation - {supply_point})
    for branch, bus0, bus1, length in zip(
        area_branches.index, area_branches["bus0"], area_branches["bus1"], area_branches["length"]
    ):
        if bus0 != bus1 and (not graph.has_edge(bus0, bus1) or length < graph[bus0][bus1]["weight"]):
            graph.add_edge(bus0, bus1, weight=float(length), branch=branch)
    parent_of, _ = nx.dijkstra_predecessor_and_distance(graph, supply_point, weight="weight")
    tree = nx.DiGraph((parents[0], node) for node, parents in parent_of.items() if parents)
    tree.add_node(supply_point)
    downstream = node_values.reindex(list(parent_of), fill_value=0).astype(CUT_COLUMNS).to_dict("index")
    rows = {}
    for node in nx.dfs_postorder_nodes(tree, supply_point):  # each node after the nodes downstream of it
        if node == supply_point:
            continue
        parent = parent_of[node][0]
        downstream[parent]["service_weight"] += downstream[node]["service_weight"]
        downstream[parent]["plant_capacity_mw"] += downstream[node]["plant_capacity_mw"]
        downstream[parent]["has_grid_forming_plant"] |= downstream[node]["has_grid_forming_plant"]
        branch = graph[parent][node]["branch"]
        if branch is not None:
            rows[branch] = downstream[node]
    cut = pd.DataFrame.from_dict(rows, orient="index", columns=list(CUT_COLUMNS)).astype(CUT_COLUMNS)
    not_joined = float(node_values["service_weight"].drop(index=list(parent_of), errors="ignore").sum())
    return cut, not_joined


def distribution_failures(
    branches: pd.DataFrame,
    plants: pd.DataFrame,
    node_weights: pd.DataFrame,
    island_demand: dict[str, pd.Series],
    *,
    grid_forming_carriers: tuple[str, ...],
    substations: dict[str, set[str]] | None = None,
    supplied_share: dict[str, pd.Series] | None = None,
) -> tuple[pd.DataFrame, dict[str, float], dict[str, int]]:
    """Return the unmet demand (MW) when each line or transformer of the distribution network fails, in radial
    operation.

    ``branches`` are the lines and transformers of the distribution network, indexed by their ids, with ``bus0``,
    ``bus1``, ``length`` (km; zero for a transformer), ``source`` and, if the network gives it, ``in_service``;
    ``plants`` are the network's generators (``bus``, ``p_nom`` and ``carrier``). A line whose ``source`` ends in
    ``_anchor`` is a connection that the build adds from a substation or plant to the nearest road: it fails with the
    substation or plant, not alone. ``substations`` maps each supply point to the buses of its substation (see
    ``substation_buses``; the supply point's bus alone where it is not given): a line or transformer between two of
    them fails with the substation. ``node_weights`` is ``service_weights_nodes.csv``; ``island_demand`` maps each level
    to each island's demand (MW); ``supplied_share`` maps each level to the share of each area's demand (by
    ``area_bus_id``) supplied with nothing failed (one where not given).

    Returns one row for each line or transformer failed individually, indexed by its id, with ``area_bus_id`` (empty for
    one between areas), ``island``, ``in_service`` (false for an open one, which cuts off nothing),
    ``inferred_in_service`` (the analysis, not the network, set ``in_service``) and ``unmet_<level>_mw``; the demand of
    the nodes not joined to their substation, unmet with nothing failed (MW per level); and counts of the lines and
    transformers.
    """
    supplied_share = supplied_share or {level: pd.Series(dtype=float) for level in island_demand}
    substations = substations or {}
    source = branches["source"].fillna("").astype(str) if "source" in branches else pd.Series("", index=branches.index)
    connection = source.str.endswith("_anchor")
    substation_of = {bus: point for point, buses in substations.items() for bus in buses}
    substation0, substation1 = branches["bus0"].map(substation_of), branches["bus1"].map(substation_of)
    in_substation = substation0.notna() & substation0.eq(substation1)
    state = given_in_service(branches)
    nodes = node_weights.assign(bus_id=node_weights["bus_id"].astype(str)).set_index("bus_id")
    area = nodes["area_bus_id"].astype(str)
    plant_bus = plants["bus"].astype(str)
    node_values = pd.DataFrame(
        {
            "service_weight": nodes["service_weight"].astype(float),
            "plant_capacity_mw": plants["p_nom"]
            .astype(float)
            .groupby(plant_bus)
            .sum()
            .reindex(nodes.index, fill_value=0.0),
            "has_grid_forming_plant": plants["carrier"]
            .isin(grid_forming_carriers)
            .groupby(plant_bus)
            .any()
            .reindex(nodes.index, fill_value=False),
        }
    )
    area0, area1 = branches["bus0"].map(area), branches["bus1"].map(area)
    branch_area = area0.where(area0.eq(area1), "").fillna("")

    cut_parts, not_joined = [], {level: 0.0 for level in island_demand}
    for supply_point, members in nodes.groupby(area):
        area_branches = branches[branch_area.eq(supply_point) & ~state.eq(False) & ~in_substation]
        substation = substations.get(supply_point, {supply_point})
        cut, weight_not_joined = _area_failures(area_branches, supply_point, substation, node_values.loc[members.index])
        island = str(members["island"].iloc[0])
        for level, demand in island_demand.items():
            supplied = float(supplied_share[level].get(supply_point, 1.0))
            not_joined[level] += weight_not_joined * float(demand[island]) * supplied
        cut_parts.append(cut)
    cut = pd.concat(cut_parts) if cut_parts else pd.DataFrame(columns=list(CUT_COLUMNS))

    table = pd.DataFrame(index=branches.index[~connection & ~in_substation])
    table["area_bus_id"] = branch_area.reindex(table.index)
    table["island"] = branches["bus0"].map(nodes["island"]).reindex(table.index)
    cut = cut.reindex(table.index)
    table["in_service"] = cut["service_weight"].notna()
    given = state.reindex(table.index)
    table["inferred_in_service"] = ~(given.notna() & given.eq(table["in_service"]))
    kept = cut["plant_capacity_mw"].fillna(0.0).where(cut["has_grid_forming_plant"].eq(True), 0.0)
    for level, demand in island_demand.items():
        supplied = table["area_bus_id"].map(supplied_share[level]).fillna(1.0)
        cut_off = cut["service_weight"].fillna(0.0) * table["island"].map(demand).fillna(0.0) * supplied
        table[f"unmet_{level}_mw"] = (cut_off - kept).clip(lower=0.0)
    counts = {
        "in_service": int(table["in_service"].sum()),
        "between_areas": int(table["area_bus_id"].eq("").sum()),
        "connections_to_roads": int(connection.sum()),
        "within_substations": int(in_substation.sum()),
    }
    return table, not_joined, counts
