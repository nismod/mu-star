"""Join economic output to utility catchments (no plotting).

Relates the modelled economic output to the assets that serve it: each road
node is assigned to its nearest main-road node, wastewater plant, water plant
and substation, by distance along the road network (a graph Voronoi), and each
model cell takes the catchment of its nearest road node. The tables written
here are read by ``economy.utilities_plots``; plotting lives there.

Tables written to ``output_directory`` (names in ``economy.UTILITIES_TABLES``):

- voronoi_nodes: one row per road node with its four catchment seeds
  (voronoi_seed, wwtp_seed, wtp_seed, substat_seed; node ids, "-1" if none).
- assets: water treatment plants, wastewater plants and substations (``kind``),
  each with the id of its nearest road node.
- main_road_nodes, main_roads: the main road network (``main_roads`` classes).
- activity_nodes: per model cell (h3_id) the output of each section
  (osm_<section>_var, plus total_var) and its four catchment seeds.
"""

import heapq
import logging
import re
from pathlib import Path

import geopandas as gpd
import igraph as ig
import numpy as np
import pandas as pd
from shapely import LineString

SEED_COLUMNS = ["voronoi_seed", "wwtp_seed", "wtp_seed", "substat_seed"]
OUTPUT_COLUMN_PATTERN = r"osm_[A-U]_var"
METRIC_CRS = "esri:54009"


def build_road_graph(nodes: pd.DataFrame, edges: pd.DataFrame) -> ig.Graph:
    """Largest connected component of the road network, simplified (lengths summed)."""
    node_index = dict(zip(nodes["id"], range(len(nodes))))
    edge_list = [
        (node_index[src], node_index[tgt])
        for src, tgt in edges[["from", "to"]].itertuples(index=False, name=None)
        if src in node_index and tgt in node_index
    ]
    graph = ig.Graph(n=len(nodes), edges=edge_list, directed=False)
    graph.vs["id"] = nodes["id"].astype(str).tolist()
    graph.vs["lon"] = nodes["lon"].tolist()
    graph.vs["lat"] = nodes["lat"].tolist()
    graph.es["length"] = edges["length"].tolist()
    graph.es["highway"] = edges["highway"].tolist()

    graph = graph.components(mode="weak").giant()
    graph.simplify(combine_edges={"highway": "concat", "length": "sum"})
    return graph


def build_road_geometry(nodes: pd.DataFrame, edges: pd.DataFrame, crs: str = "epsg:4326") -> gpd.GeoDataFrame:
    """Straight line per edge between its end nodes; edges with a missing node get no geometry."""
    coordinates = nodes[~nodes.duplicated()].set_index("id")

    def build_linestring(id_from, id_to):
        try:
            return LineString(
                [
                    coordinates.loc[id_from, ["lon", "lat"]].values.flatten(),
                    coordinates.loc[id_to, ["lon", "lat"]].values.flatten(),
                ]
            )
        except (KeyError, IndexError, TypeError):
            return None

    edges = edges.copy()
    edges["geometry"] = edges.apply(lambda row: build_linestring(row["from"], row["to"]), axis=1)
    return gpd.GeoDataFrame(edges, geometry="geometry", crs=crs)


def graph_voronoi(road_graph: ig.Graph, seed_vertex_idxs, name: str) -> ig.Graph:
    """Label each vertex (vs[name]) with the id of its nearest seed along the network."""
    weights = road_graph.es["length"]
    n = road_graph.vcount()
    dist = np.full(n, np.inf)
    owner = np.full(n, -1, dtype=int)

    queue = []
    for vidx in seed_vertex_idxs:
        dist[vidx] = 0.0
        owner[vidx] = vidx
        heapq.heappush(queue, (0.0, vidx, vidx))

    adjacency = [[] for _ in range(n)]
    for eid, edge in enumerate(road_graph.es):
        u, v = edge.tuple
        adjacency[u].append((v, weights[eid]))
        adjacency[v].append((u, weights[eid]))

    while queue:
        d, u, seed = heapq.heappop(queue)
        if d != dist[u]:
            continue
        for v, w in adjacency[u]:
            if d + w < dist[v]:
                dist[v] = d + w
                owner[v] = seed
                heapq.heappush(queue, (d + w, v, seed))

    road_graph.vs[name] = [str(road_graph.vs[idx]["id"]) if idx >= 0 else None for idx in owner]
    return road_graph


def nearest_node(assets: gpd.GeoDataFrame, nodes: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Assets (name, geometry) with the id of the nearest road node."""
    joined = gpd.sjoin_nearest(
        assets[["name", "geometry"]].to_crs(METRIC_CRS),
        nodes[["id", "geometry"]].to_crs(METRIC_CRS),
        how="left",
        distance_col="nearest_dist",
    )
    return joined.drop(columns="index_right").to_crs("epsg:4326")


def read_activity(output_path, connection) -> pd.DataFrame:
    """Output per model cell: osm_<section>_var summed over rows of the same h3_id, nulls as 0."""
    import ibis.selectors as s
    import scalenav.oop as snoo

    activity = (
        connection.read_parquet(output_path, union_by_name=True)
        .select(~s.cols("geometry"))
        .mutate(s.across(s.matches(OUTPUT_COLUMN_PATTERN), lambda col: col.fill_null(0)))
        .group_by("h3_id")
        .agg(s.across(s.matches(OUTPUT_COLUMN_PATTERN), lambda col: col.sum()))
        .pipe(snoo.add_centr)
    )
    return activity.execute().set_crs("EPSG:4326", allow_override=True).set_geometry("geom")


def econ_utilities(
    output_path,
    wtp_path,
    wwtp_path,
    nodes_path,
    edges_path,
    substations_path,
    main_roads,
    output_directory,
    tables,
    log_path,
):
    """Build the catchment tables described in the module docstring."""
    import scalenav.oop as snoo

    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=log_path, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    output_directory = Path(output_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    connection = snoo.connect()

    # Assets
    wtp_raw = gpd.read_file(wtp_path)
    wtp_raw.columns = [var.lower() for var in wtp_raw.columns]
    wwtp_raw = gpd.read_file(wwtp_path).rename(columns={"WWTP Name": "name", "ID": "id"})
    substations_raw = (
        connection.read_parquet(substations_path).cast({"geometry": "GEOMETRY"}).execute().set_crs("epsg:4326")
    )

    # Road graph
    nodes = pd.read_csv(nodes_path).astype({"id": str})
    edges = pd.read_csv(edges_path).astype({"from": str, "to": str})
    road_graph = build_road_graph(nodes, edges)
    graph_nodes = pd.DataFrame(
        {"id": road_graph.vs["id"], "lon": road_graph.vs["lon"], "lat": road_graph.vs["lat"]}
    ).astype({"id": str})
    graph_nodes_gdf = gpd.GeoDataFrame(
        graph_nodes,
        geometry=gpd.points_from_xy(graph_nodes["lon"], graph_nodes["lat"]),
        crs="epsg:4326",
    )
    graph_edges = pd.DataFrame(
        {
            "from": [road_graph.vs[src]["id"] for src, _ in road_graph.get_edgelist()],
            "to": [road_graph.vs[tgt]["id"] for _, tgt in road_graph.get_edgelist()],
            "highway": road_graph.es["highway"],
        }
    ).astype({"from": str, "to": str})

    # Main roads and the nodes on them
    main_roads_gdf = build_road_geometry(graph_nodes, graph_edges[graph_edges.highway.isin(main_roads)])
    main_vertices = sorted(
        {str(road_graph.vs[end]["id"]) for e in road_graph.es if e["highway"] in main_roads for end in e.tuple}
    )
    main_road_nodes = nodes.loc[nodes.id.isin(main_vertices)]
    main_road_nodes_gdf = gpd.GeoDataFrame(
        main_road_nodes[["id", "lon", "lat"]],
        geometry=gpd.points_from_xy(main_road_nodes["lon"], main_road_nodes["lat"]),
        crs="epsg:4326",
    )

    # Assets joined to their nearest road node
    wwtp = nearest_node(wwtp_raw, graph_nodes_gdf)
    wwtp = wwtp[~wwtp["name"].duplicated()]
    wtp = nearest_node(wtp_raw, graph_nodes_gdf)
    wtp = wtp[~wtp["name"].duplicated()]
    substations = nearest_node(substations_raw, graph_nodes_gdf)
    logging.info("Joined assets to nearest road nodes")

    # Catchments by distance along the network
    node_index = dict(zip(road_graph.vs["id"], range(road_graph.vcount())))
    seeds = {
        "voronoi_seed": main_vertices,
        "wwtp_seed": wwtp["id"],
        "wtp_seed": wtp["id"],
        "substat_seed": substations["id"],
    }
    for name, seed_ids in seeds.items():
        graph_voronoi(road_graph, [node_index[i] for i in seed_ids if i in node_index], name=name)
    logging.info("Found graph Voronoi catchments")

    voronoi_nodes = (
        gpd.GeoDataFrame(
            {
                "node_id": road_graph.vs["id"],
                "lon": road_graph.vs["lon"],
                "lat": road_graph.vs["lat"],
                **{name: road_graph.vs[name] for name in SEED_COLUMNS},
            },
            geometry=gpd.points_from_xy(road_graph.vs["lon"], road_graph.vs["lat"]),
            crs="EPSG:4326",
        )
        .fillna({name: -1 for name in SEED_COLUMNS})
        .astype({**{name: str for name in SEED_COLUMNS}, "node_id": str})
    )

    # Model cells to the catchments of their nearest road node
    activity = read_activity(output_path, connection)
    activity_nodes = gpd.sjoin_nearest(
        activity.to_crs(METRIC_CRS),
        voronoi_nodes[[*SEED_COLUMNS, "geometry"]].to_crs(METRIC_CRS),
        how="left",
        distance_col="nearest_dist",
    )
    activity_nodes = pd.DataFrame(activity_nodes).drop(columns=["geom", "index_right"], errors="ignore")
    output_columns = [c for c in activity_nodes.columns if re.fullmatch(OUTPUT_COLUMN_PATTERN, c)]
    activity_nodes["total_var"] = activity_nodes[output_columns].sum(axis=1)

    assets = pd.concat(
        [
            wtp.assign(kind="wtp"),
            wwtp.assign(kind="wwtp"),
            substations.assign(kind="substation"),
        ],
        ignore_index=True,
    )
    assets = gpd.GeoDataFrame(assets[["kind", "name", "id", "nearest_dist", "geometry"]], crs="epsg:4326")

    voronoi_nodes.to_parquet(output_directory / tables["voronoi_nodes"])
    assets.to_parquet(output_directory / tables["assets"])
    main_road_nodes_gdf.to_parquet(output_directory / tables["main_road_nodes"])
    main_roads_gdf.to_parquet(output_directory / tables["main_roads"])
    activity_nodes.to_parquet(output_directory / tables["activity_nodes"], index=False)
