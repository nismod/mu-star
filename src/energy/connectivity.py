"""Unmet demand when one distribution line fails, from the connectivity of the network (N-1 criticality).

The distribution lines, those at or below ``max_radial_line_voltage_kv``, are in radial operation, the normal operation
of distribution networks. Each supply point feeds the nodes of its service area (``area_bus_id`` in
``service_weights_nodes.csv``) along the shortest paths through the area's lines; the area's other lines and the lines
between areas are open (``in_service`` is false), as are the lines the network marks as out of service (``in_service``
false), such as the utility's normally open points. A failed line cuts off the nodes downstream of it until it is
repaired: switching, which could restore supply to some of them through another path, is not modelled. A part cut off
keeps supply only from a plant of a ``grid_forming_carriers`` type (thermal, hydro) within it, up to the plant's
capacity. The lines that the build adds from a substation or plant to the nearest road (connections, with a ``source``
ending in ``_anchor``) fail with the substation or plant, not separately.

Without switching, a power flow would give the same unmet demand: in radial operation, a failure cuts off the nodes
downstream of the failed line and can only reduce the flows on the lines that remain in service.
``energy.criticality`` therefore uses this analysis for the distribution lines, and a linear optimal power flow for
the meshed network above them.
"""

from __future__ import annotations

import networkx as nx
import pandas as pd


def given_in_service(lines: pd.DataFrame) -> pd.Series:
    """Return each line's ``in_service`` where the network gives it (true, or false for a normally open line), and
    None where it does not."""
    if "in_service" not in lines:
        return pd.Series(None, index=lines.index, dtype=object)
    return lines["in_service"].astype(object).where(lines["in_service"].notna(), None)


# What a line in service cuts off when it fails: the nodes' share of their island's demand, the capacity of their
# plants (MW), and whether one of those plants can supply a part cut off (``grid_forming_carriers``).
CUT_COLUMNS = {"service_weight": float, "plant_capacity_mw": float, "has_grid_forming_plant": bool}


def _area_failures(
    area_lines: pd.DataFrame, supply_point: str, node_values: pd.DataFrame
) -> tuple[pd.DataFrame, float]:
    """Return, for one service area, what each line in service cuts off when it fails, and the service weight of the
    nodes that the area's lines do not join to ``supply_point``.

    The lines in service are those on the shortest paths from ``supply_point`` through ``area_lines``; of two lines
    between the same nodes, the shorter. ``node_values`` has the ``CUT_COLUMNS`` of each node of the area. Returns a
    frame indexed by the line_id of each line in service, with the ``CUT_COLUMNS`` of the nodes downstream of it.
    """
    graph = nx.Graph()
    graph.add_nodes_from([supply_point, *node_values.index])
    for line_id, bus0, bus1, length in zip(
        area_lines.index, area_lines["bus0"], area_lines["bus1"], area_lines["length"]
    ):
        if bus0 != bus1 and (not graph.has_edge(bus0, bus1) or length < graph[bus0][bus1]["weight"]):
            graph.add_edge(bus0, bus1, weight=float(length), line=line_id)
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
        rows[graph[parent][node]["line"]] = downstream[node]
    cut = pd.DataFrame.from_dict(rows, orient="index", columns=list(CUT_COLUMNS)).astype(CUT_COLUMNS)
    not_joined = float(node_values["service_weight"].drop(index=list(parent_of), errors="ignore").sum())
    return cut, not_joined


def distribution_failures(
    lines: pd.DataFrame,
    plants: pd.DataFrame,
    node_weights: pd.DataFrame,
    island_demand: dict[str, pd.Series],
    *,
    grid_forming_carriers: tuple[str, ...],
    supplied_share: dict[str, pd.Series] | None = None,
) -> tuple[pd.DataFrame, dict[str, float], dict[str, int]]:
    """Return the unmet demand (MW) when each distribution line fails, with the distribution lines in radial operation.

    ``lines`` are the network's distribution lines (``bus0``, ``bus1``, ``length``, ``source`` and, if the network gives
    it, ``in_service``) and ``plants`` its generators (``bus``, ``p_nom`` and ``carrier``). A line whose ``source`` ends
    in ``_anchor`` is a connection that the build adds from a substation or plant to the nearest road: it fails with the
    substation or plant, not alone. ``node_weights`` is ``service_weights_nodes.csv``; ``island_demand`` maps each level
    to each island's demand (MW); ``supplied_share`` maps each level to the share of each area's demand (by
    ``area_bus_id``) supplied with nothing failed (one where not given). Returns one row per distribution line other
    than a connection, indexed by line_id, with ``area_bus_id`` (empty for a line between areas), ``island``,
    ``in_service`` (false for an open line, which cuts off nothing), ``inferred_in_service`` (the analysis, not the
    network, set ``in_service``) and ``unmet_<level>_mw``; the demand of nodes not joined to their supply point, unmet
    with nothing failed (MW per level); and counts of lines.
    """
    supplied_share = supplied_share or {level: pd.Series(dtype=float) for level in island_demand}
    source = lines["source"].astype(str) if "source" in lines else pd.Series("", index=lines.index)
    connection = source.str.endswith("_anchor")
    state = given_in_service(lines)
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
    area0, area1 = lines["bus0"].map(area), lines["bus1"].map(area)
    line_area = area0.where(area0.eq(area1), "").fillna("")

    cut_parts, not_joined = [], {level: 0.0 for level in island_demand}
    for supply_point, members in nodes.groupby(area):
        area_lines = lines[line_area.eq(supply_point) & ~state.eq(False)]
        cut, weight_not_joined = _area_failures(area_lines, supply_point, node_values.loc[members.index])
        island = str(members["island"].iloc[0])
        for level, demand in island_demand.items():
            supplied = float(supplied_share[level].get(supply_point, 1.0))
            not_joined[level] += weight_not_joined * float(demand[island]) * supplied
        cut_parts.append(cut)
    cut = pd.concat(cut_parts) if cut_parts else pd.DataFrame(columns=list(CUT_COLUMNS))

    table = pd.DataFrame(index=lines.index[~connection])
    table["area_bus_id"] = line_area.reindex(table.index)
    table["island"] = lines["bus0"].map(nodes["island"]).reindex(table.index)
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
    }
    return table, not_joined, counts
