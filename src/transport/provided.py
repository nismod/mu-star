"""Road and metro model inputs from the provided data (snapshot `Transport 20261216`).

Turns the delivered road lines and metro sections into the input schemas of
transport-data items 11 and 15-17 (`docs/src/transport-data.md`), the same
schemas the OpenStreetMap fallback writes (`transport.open_osm`).

Roads: classify (OSM highway values, with M-numbered trunk roads as
motorways), drop non-drivable ways and duplicate lines, split lines where they share a vertex
(junctions; bridges and tunnels that only cross are not split), number the
nodes, and keep the largest connected component.

Metro: a station order per line (curated in the snapshot), station points
matched by name, and each line's geometry joined from its track sections.
"""

from __future__ import annotations

import itertools
import re

import geopandas
import numpy as np
import pandas as pd
from shapely.geometry import LineString

from transport.open_osm import HIGHWAY_TO_CLASS, ROAD_CLASSES, largest_component

# --- roads --------------------------------------------------------------------

ONEWAY_FORWARD = {"yes", "true", "1"}
ONEWAY_REVERSE = {"-1", "reverse"}
BRIDGE_VALUES = {"yes", "true", "1", "viadu", "viaduct"}
MOTORWAY_REF = re.compile(r"^M\d")


def classify(highway: pd.Series, ref: pd.Series) -> pd.Series:
    """Schema road class from the OSM highway value; None where the way is not drivable.

    Mauritius motorways (M1, M2, M3) are tagged trunk in OSM: trunk roads
    with an M reference are classed as motorway.
    """
    cls = highway.map(HIGHWAY_TO_CLASS)
    motorway = highway.isin(["trunk", "trunk_link"]) & ref.fillna("").str.match(MOTORWAY_REF)
    return cls.mask(motorway, "motorway")


def split_at_shared_vertices(lines: list[LineString], decimals: int) -> list[tuple[int, LineString]]:
    """Cut each line at interior vertices that it shares with any line (itself included).

    Coordinates are compared after rounding to `decimals`. Returns
    (index of the input line, piece) pairs, pieces in order along each line.
    """

    def key(xy):
        return (round(xy[0], decimals), round(xy[1], decimals))

    counts: dict = {}
    for line in lines:
        for xy in line.coords:
            k = key(xy)
            counts[k] = counts.get(k, 0) + 1
    pieces = []
    for i, line in enumerate(lines):
        coords = list(line.coords)
        start = 0
        for j in range(1, len(coords) - 1):
            if counts[key(coords[j])] > 1:
                pieces.append((i, LineString(coords[start : j + 1])))
                start = j
        pieces.append((i, LineString(coords[start:])))
    return pieces


def number_nodes(edges: geopandas.GeoDataFrame, decimals: int) -> geopandas.GeoDataFrame:
    """Add from_node and to_node: ids of the rounded end coordinates, numbered in coordinate order."""
    starts = [tuple(np.round(g.coords[0][:2], decimals)) for g in edges.geometry]
    ends = [tuple(np.round(g.coords[-1][:2], decimals)) for g in edges.geometry]
    ids = {xy: f"n{i}" for i, xy in enumerate(sorted(set(starts) | set(ends)))}
    return edges.assign(from_node=[ids[xy] for xy in starts], to_node=[ids[xy] for xy in ends])


def roads_from_provided(raw: geopandas.GeoDataFrame) -> tuple[geopandas.GeoDataFrame, dict]:
    """Road edges in the item 11 schema (EPSG:4326), and a summary of what was dropped.

    raw: OSM-derived road lines with highway, ref, name, oneway, lanes,
    bridge, maxspeed and (optionally) aadt columns.
    """
    decimals = 7 if raw.crs.is_geographic else 2  # about 1 cm
    raw = raw.reset_index(drop=True).explode(index_parts=False)
    raw["source_row"] = raw.index
    raw = raw.reset_index(drop=True)
    for column in ("highway", "ref", "name", "oneway", "bridge"):
        if column not in raw:
            raw[column] = None
    raw["road_class"] = classify(raw["highway"], raw["ref"])
    drivable = raw["road_class"].notna()
    lengths_km = (raw.to_crs(raw.estimate_utm_crs()) if raw.crs.is_geographic else raw).length / 1000.0
    not_drivable = lengths_km[~drivable].groupby(raw.loc[~drivable, "highway"].fillna("(none)")).sum()
    raw = raw[drivable]
    # Overlapping source ways give the same line twice: keep the more important class.
    rank = raw["road_class"].map({c: i for i, c in enumerate(ROAD_CLASSES)})
    raw = raw.assign(_rank=rank).sort_values(["_rank", "source_row"], kind="stable")
    duplicate = raw.geometry.normalize().to_wkb().duplicated()
    raw = raw[~duplicate].drop(columns="_rank").sort_values("source_row").reset_index(drop=True)

    oneway = raw["oneway"].fillna("").astype(str).str.lower()
    reverse = oneway.isin(ONEWAY_REVERSE)
    raw["oneway"] = oneway.isin(ONEWAY_FORWARD) | reverse
    raw.loc[reverse, "geometry"] = raw.loc[reverse, "geometry"].reverse()
    raw["bridge"] = raw["bridge"].fillna("").astype(str).str.lower().isin(BRIDGE_VALUES)
    raw["lanes"] = pd.to_numeric(raw.get("lanes"), errors="coerce").replace(0, np.nan).astype("Int64")
    # Kept for reference only: about 60% of values are 60 km/h on every class,
    # footways included, so they look like a fill. Speeds come from class defaults.
    raw["maxspeed_kph"] = pd.to_numeric(raw.get("maxspeed"), errors="coerce")
    if "aadt" not in raw:
        raw["aadt"] = np.nan

    pieces = split_at_shared_vertices(list(raw.geometry), decimals)
    rows = [i for i, _ in pieces]
    edges = geopandas.GeoDataFrame(
        raw.drop(columns="geometry").iloc[rows].reset_index(drop=True),
        geometry=[g for _, g in pieces],
        crs=raw.crs,
    )
    edges["edge_id"] = edges["source_row"].astype(str) + "_" + edges.groupby("source_row").cumcount().astype(str)
    edges = number_nodes(edges, decimals)
    loops = edges["from_node"] == edges["to_node"]
    edges = edges[~loops]
    edges, dropped = largest_component(edges)
    columns = [
        "edge_id",
        "from_node",
        "to_node",
        "road_class",
        "oneway",
        "name",
        "ref",
        "lanes",
        "bridge",
        "maxspeed_kph",
        "aadt",
        "highway",
        "source_row",
        "geometry",
    ]
    summary = {
        "not_drivable_km_by_highway": {k: round(float(v), 1) for k, v in not_drivable.items()},
        "duplicate_lines_dropped": int(duplicate.sum()),
        "lines_drivable": len(raw),
        "edges_after_split": len(pieces),
        "self_loops_dropped": int(loops.sum()),
        "components": dropped,
    }
    return edges[columns].to_crs(4326), summary


# --- metro --------------------------------------------------------------------


def _join_sections(sections: list[LineString]) -> LineString:
    """One LineString through the sections in order, each turned to start near the previous end."""
    coords: list = []
    for section in sections:
        c = list(section.coords)
        if coords:
            end = np.array(coords[-1][:2])
            if np.hypot(*(np.array(c[-1][:2]) - end)) < np.hypot(*(np.array(c[0][:2]) - end)):
                c.reverse()
        elif len(sections) > 1:
            following = sections[1]
            ends = [np.array(p[:2]) for p in (following.coords[0], following.coords[-1])]
            if min(np.hypot(*(np.array(c[0][:2]) - e)) for e in ends) < min(
                np.hypot(*(np.array(c[-1][:2]) - e)) for e in ends
            ):
                c.reverse()
        coords.extend(c)
    return LineString([p[:2] for p in coords])


def metro_from_provided(
    sections: geopandas.GeoDataFrame,
    points: geopandas.GeoDataFrame,
    order: pd.DataFrame,
    crs,
    max_offset_m: float = 100.0,
) -> tuple[geopandas.GeoDataFrame, geopandas.GeoDataFrame, pd.DataFrame]:
    """Stations, lines and station order in the item 15-17 schemas (EPSG:4326).

    sections: track sections, referred to by row order. points: station
    points with a Name column. order: line-stations.csv of the snapshot
    (line_id, seq, station_id, name, source_name, segments_to_next,
    run_time_min_to_next). crs: metric CRS for the checks.
    """
    sections = sections.to_crs(crs).reset_index(drop=True)
    points = points.to_crs(crs)
    order = order.sort_values(["line_id", "seq"]).reset_index(drop=True)

    names = points.drop_duplicates("Name").set_index("Name").geometry
    missing = sorted(set(order["source_name"]) - set(names.index))
    if missing:
        raise ValueError(f"Stations not found in the station points: {missing}")
    stations = (
        order.drop_duplicates("station_id")[["station_id", "name", "source_name"]]
        .assign(geometry=lambda d: d["source_name"].map(names))
        .drop(columns="source_name")
    )
    stations = geopandas.GeoDataFrame(stations, geometry="geometry", crs=crs)

    lines = []
    problems = []
    for line_id, calls in order.groupby("line_id"):
        rows = [int(r) for value in calls["segments_to_next"].dropna() for r in str(value).split()]
        unknown = [r for r in rows if r >= len(sections)]
        if unknown:
            raise ValueError(f"Line {line_id}: no track sections {unknown}")
        geometry = _join_sections(list(sections.geometry.iloc[rows]))
        lines.append({"line_id": line_id, "geometry": geometry})
        located = geopandas.GeoSeries(calls["station_id"].map(stations.set_index("station_id").geometry), crs=crs)
        offsets = located.distance(geometry)
        far = calls.loc[offsets > max_offset_m, "station_id"].tolist()
        if far:
            problems.append(f"line {line_id}: stations over {max_offset_m:.0f} m from the track: {far}")
        chainage = [geometry.project(p) for p in located]
        if any(b <= a for a, b in itertools.pairwise(chainage)):
            problems.append(f"line {line_id}: stations are not in order along the track")
    if problems:
        raise ValueError("; ".join(problems))
    lines = geopandas.GeoDataFrame(lines, geometry="geometry", crs=crs)
    line_stations = order[["line_id", "station_id", "seq", "run_time_min_to_next"]]
    return stations.to_crs(4326), lines.to_crs(4326), line_stations
