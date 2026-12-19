"""Tests for transport.provided: road and metro inputs from the provided data."""

import geopandas
import pandas as pd
import pytest
from shapely.geometry import LineString, Point

from transport.provided import classify, metro_from_provided, roads_from_provided, split_at_shared_vertices

CRS = "EPSG:32740"


def test_classify_folds_links_drops_paths_and_finds_motorways():
    highway = pd.Series(["trunk", "trunk_link", "trunk", "living_street", "footway", "primary_link"])
    ref = pd.Series(["M1", "M2", "A1", None, None, None])
    expected = ["motorway", "motorway", "trunk", "residential", "-", "primary"]
    assert classify(highway, ref).fillna("-").tolist() == expected


def test_split_at_shared_vertices_cuts_junctions_not_crossings():
    main = LineString([(0, 0), (10, 0), (20, 0)])
    side = LineString([(10, 0), (10, 10)])  # ends on main's middle vertex: a junction
    bridge = LineString([(15, -5), (15, 5)])  # crosses main with no shared vertex
    pieces = split_at_shared_vertices([main, side, bridge], decimals=2)
    assert [i for i, _ in pieces] == [0, 0, 1, 2]
    assert pieces[0][1].coords[-1] == (10.0, 0.0)


def _roads():
    lines = [
        LineString([(0, 0), (100, 0)]),
        LineString([(100, 0), (200, 0)]),
        LineString([(100, 0), (200, 0)]),  # duplicate of the line above, lower class
        LineString([(200, 0), (200, 100)]),
        LineString([(0, 0), (0, 100)]),  # footway: dropped
        LineString([(500, 500), (600, 500)]),  # disconnected: dropped
    ]
    return geopandas.GeoDataFrame(
        {
            "highway": ["trunk", "primary", "residential", "secondary", "footway", "service"],
            "ref": ["M1", None, None, None, None, None],
            "oneway": ["yes", None, None, "-1", None, None],
            "lanes": [2, 0, 0, 1, 0, 0],
            "bridge": ["no", "yes", None, None, None, None],
            "maxspeed": ["110", "60", None, None, None, None],
            "name": [None, None, None, None, None, None],
        },
        geometry=lines,
        crs=CRS,
    )


def test_roads_from_provided():
    edges, summary = roads_from_provided(_roads())
    assert summary["duplicate_lines_dropped"] == 1
    assert summary["not_drivable_km_by_highway"] == {"footway": 0.1}
    assert summary["components"]["edges_dropped"] == 1
    assert edges["road_class"].tolist() == ["motorway", "primary", "secondary"]
    assert edges["oneway"].tolist() == [True, False, True]
    assert edges["bridge"].tolist() == [False, True, False]
    assert edges["lanes"].isna().tolist() == [False, True, False]
    # Edges meet at shared nodes; the reversed one-way runs from (200, 100) to (200, 0).
    a, b, c = edges.itertuples()
    assert a.to_node == b.from_node and b.to_node == c.to_node
    assert edges.crs.to_epsg() == 4326


def _metro():
    sections = geopandas.GeoDataFrame(
        geometry=[LineString([(0, 0), (1000, 0)]), LineString([(2000, 0), (1000, 0)])], crs=CRS
    )  # the second section is drawn backwards
    points = geopandas.GeoDataFrame(
        {"Name": ["A stn", "B stn", "C stn", "Depot"]},
        geometry=[Point(0, 20), Point(1000, -30), Point(2000, 10), Point(500, 500)],
        crs=CRS,
    )
    order = pd.DataFrame(
        {
            "line_id": ["main"] * 3,
            "seq": [1, 2, 3],
            "station_id": ["a", "b", "c"],
            "name": ["A", "B", "C"],
            "source_name": ["A stn", "B stn", "C stn"],
            "segments_to_next": ["0", "1", None],
            "run_time_min_to_next": [2.0, None, None],
        }
    )
    return sections, points, order


def test_metro_from_provided_joins_sections_in_line_order():
    stations, lines, line_stations = metro_from_provided(*_metro(), crs=CRS)
    assert stations["station_id"].tolist() == ["a", "b", "c"]
    line = lines.to_crs(CRS).geometry.iloc[0]
    assert line.length == pytest.approx(2000.0)
    assert line.coords[0] == pytest.approx((0.0, 0.0), abs=1e-6)
    assert line.coords[-1] == pytest.approx((2000.0, 0.0), abs=1e-6)
    assert line_stations.columns.tolist() == ["line_id", "station_id", "seq", "run_time_min_to_next"]


def test_metro_from_provided_rejects_bad_order_and_names():
    sections, points, order = _metro()
    with pytest.raises(ValueError, match="not in order"):
        metro_from_provided(sections, points, order.assign(seq=[1, 3, 2]), crs=CRS)
    with pytest.raises(ValueError, match="not found"):
        metro_from_provided(sections, points, order.assign(source_name=["A stn", "X", "C stn"]), crs=CRS)
    with pytest.raises(ValueError, match="from the track"):
        far = order.assign(source_name=["A stn", "Depot", "C stn"])
        metro_from_provided(sections, points, far, crs=CRS)
