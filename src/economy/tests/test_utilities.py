"""Join of road nodes to utility catchments, and the output and jobs plots, on toy data."""

import geopandas as gpd
import h3
import pandas as pd
import pytest
from shapely import Point

from economy.plots import concentration_curve, plot_output_and_jobs
from economy.utilities import build_road_geometry, build_road_graph, graph_voronoi, nearest_node

# A line of five nodes, 1 km apart: a - b - c - d - e (trunk, trunk, other, other).
NODES = pd.DataFrame({"id": list("abcde"), "lon": [57.0, 57.1, 57.2, 57.3, 57.4], "lat": [-20.0] * 5})
EDGES = pd.DataFrame(
    {
        "from": list("abcd"),
        "to": list("bcde"),
        "length": [1.0, 1.0, 1.0, 1.0],
        "highway": ["trunk", "trunk", "primary", "primary"],
    }
)


def test_voronoi_assigns_each_node_to_nearest_seed():
    graph = build_road_graph(NODES, EDGES)
    index = dict(zip(graph.vs["id"], range(graph.vcount())))
    graph_voronoi(graph, [index["a"], index["e"]], name="seed")
    owners = dict(zip(graph.vs["id"], graph.vs["seed"]))
    assert owners["a"] == owners["b"] == "a"
    assert owners["d"] == owners["e"] == "e"


def test_voronoi_without_seeds_leaves_nodes_unassigned():
    graph = build_road_graph(NODES, EDGES)
    graph_voronoi(graph, [], name="seed")
    assert set(graph.vs["seed"]) == {None}


def test_road_graph_keeps_largest_component():
    nodes = pd.concat([NODES, pd.DataFrame({"id": ["x", "y"], "lon": [58.0, 58.1], "lat": [-20.0] * 2})])
    edges = pd.concat([EDGES, pd.DataFrame({"from": ["x"], "to": ["y"], "length": [1.0], "highway": ["trunk"]})])
    assert sorted(build_road_graph(nodes, edges).vs["id"]) == list("abcde")


def test_road_geometry_skips_edges_with_missing_nodes():
    edges = pd.DataFrame({"from": ["a", "a"], "to": ["b", "zzz"], "highway": ["trunk", "trunk"]})
    geometry = build_road_geometry(NODES, edges).geometry
    assert geometry.iloc[0].length > 0
    assert geometry.iloc[1] is None


def test_nearest_node_adds_node_id():
    graph_nodes = gpd.GeoDataFrame(NODES, geometry=gpd.points_from_xy(NODES.lon, NODES.lat), crs="epsg:4326")
    assets = gpd.GeoDataFrame({"name": ["plant"]}, geometry=[Point(57.21, -20.0)], crs="epsg:4326")
    assert nearest_node(assets, graph_nodes)["id"].tolist() == ["c"]


def test_concentration_curve_is_cumulative_share_largest_first():
    curve = concentration_curve(pd.Series([1, 3, 6]))
    assert curve["share"].tolist() == pytest.approx([0.6, 0.9, 1.0])


def test_plot_output_and_jobs_writes_figures(tmp_path):
    cells = sorted({h3.latlng_to_cell(-20.2 + 0.01 * i, 57.5 + 0.01 * i, 9) for i in range(6)})
    activity = pd.DataFrame(
        {"h3_index": cells, "output_C": range(1, len(cells) + 1), "output_std_C": 0.1, "output_D": [0, 5] * 3}
    )
    jobs = pd.DataFrame({"h3_index": [h3.cell_to_parent(c, 8) for c in cells], "jobs": range(1, len(cells) + 1)})
    jobs = jobs.groupby("h3_index", as_index=False).sum()
    summary = pd.DataFrame(
        {
            "section": ["C", "D"],
            "employment": [10.0, 5.0],
            "jobs_allocated": [10.0, 5.0],
            "modelled_output": [21.0, 15.0],
        }
    )
    activity.to_parquet(tmp_path / "activity.parquet")
    jobs.to_parquet(tmp_path / "jobs.parquet")
    summary.to_csv(tmp_path / "summary.csv", index=False)

    written = plot_output_and_jobs(
        tmp_path / "activity.parquet", tmp_path / "jobs.parquet", tmp_path / "summary.csv", tmp_path / "figs", dpi=30
    )
    assert len(written) == 4 and all(p.stat().st_size > 0 for p in written)
