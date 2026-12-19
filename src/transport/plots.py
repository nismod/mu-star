"""Figures for the land transport networks.

`system_diagram` draws an island's modelled road network by class, the buses
per hour on each road, and its metro lines and stations, in the style of the
water system diagram (light tokens of the dataviz reference palette).
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import pandas as pd

INK, INK_SECONDARY, GRID, AXIS, SURFACE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"
SLOTS = ["#257de0", "#f47230", "#00b894"]
plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.size": 9,
        "axes.titlecolor": INK,
        "legend.frameon": False,
        "legend.labelcolor": INK_SECONDARY,
        "figure.facecolor": SURFACE,
        "savefig.dpi": 150,
    }
)

# Road classes from minor to major (drawn in this order, so major roads are on
# top): one grey ramp, darker and wider with importance.
ROAD_STYLE = {
    "service": ("#dcdcdc", 0.25),
    "residential": ("#dcdcdc", 0.25),
    "unclassified": ("#dcdcdc", 0.35),
    "tertiary": (AXIS, 0.5),
    "secondary": ("#999999", 0.7),
    "primary": (INK_SECONDARY, 1.0),
    "trunk": ("#3d3d3d", 1.3),
    "motorway": (INK, 2.0),
}
ROAD_LEGEND = {
    "Motorway": "motorway",
    "Trunk": "trunk",
    "Primary": "primary",
    "Secondary": "secondary",
    "Tertiary": "tertiary",
    "Minor (unclassified, residential, service)": "residential",
}
METRO_LINES = {"main": ("Metro: main line", SLOTS[0]), "branch": ("Metro: Reduit line", SLOTS[1])}
# Buses per hour on a road edge (both directions, all routes): one aqua ramp,
# light to dark (validated as an ordinal ramp on the light surface).
BUS_BINS = [
    (0.0, 10.0, "#3fbf9f", 0.9, "Buses per hour: under 10"),
    (10.0, 40.0, "#00957a", 1.4, "Buses per hour: 10-40"),
    (40.0, float("inf"), "#005e4b", 2.0, "Buses per hour: 40 or more"),
]

# Station labels in the metro panel, in points from the marker: left of the
# line by default, right where a neighbour or the branch would collide.
LABEL_OFFSETS = {
    "port-louis-victoria": (7, 0, "left"),
    "coromandel": (7, 0, "left"),
    "rose-hill-central": (-7, 0, "right"),
    "ebene": (0, 8, "center"),
    "reduit": (7, 0, "left"),
    "phoenix-mall": (7, 0, "left"),
    "trianon": (7, 0, "left"),
    "curepipe-central": (7, 0, "left"),
}
DEFAULT_OFFSET = (-7, 0, "right")


def _count(n: int, noun: str) -> str:
    return f"{n:,} {noun}" + ("" if n == 1 else "s")


def bus_frequency_by_edge(bus_segments) -> pd.Series:
    """Buses per hour on each road edge: 60 / headway summed over the segments using it (both directions)."""
    if not len(bus_segments):
        return pd.Series(dtype=float)
    per_segment = pd.DataFrame(
        {"edge_id": bus_segments["road_edge_ids"].map(list), "buses": 60.0 / bus_segments["headway_min"]}
    )
    return per_segment.explode("edge_id").dropna().groupby("edge_id")["buses"].sum()


def _draw(ax, edges, segments, stations, scale=1.0):
    """Roads by class, buses per hour, metro lines and station markers; widths times `scale`."""
    for road_class, (color, width) in ROAD_STYLE.items():
        part = edges[edges["road_class"] == road_class]
        if len(part):
            part.plot(ax=ax, color=color, linewidth=width * scale, zorder=1)
    if "buses" in edges:
        for low, high, color, width, _ in BUS_BINS:
            part = edges[(edges["buses"] > low) & (edges["buses"] <= high)]
            if len(part):
                part.plot(ax=ax, color=color, linewidth=width * scale, zorder=2)
    halo = [pe.Stroke(linewidth=5.0, foreground=SURFACE), pe.Normal()]
    for line_id, part in segments.groupby("line_id") if len(segments) else []:
        _, color = METRO_LINES.get(line_id, (f"Metro: {line_id}", SLOTS[2]))
        part.plot(ax=ax, color=color, linewidth=3.0, zorder=3, path_effects=halo)
    if len(stations):
        ax.scatter(
            stations.geometry.x, stations.geometry.y, s=26, color=SURFACE, edgecolors=INK, linewidths=1.2, zorder=4
        )
    ax.set_axis_off()
    ax.set_aspect("equal")


def system_diagram(edges, stations, segments, island: str, output, bus_segments=None, bus_stops=None) -> None:
    """Map of the island's road network by class, buses per hour, and its metro lines and stations.

    edges: road edges with road_class (networks/road/edges.geoparquet).
    stations: metro station calls with station_id, line_id and name
    (networks/metro/stations.geoparquet; may be empty). segments: metro
    segments with line_id (networks/metro/segments.geoparquet; may be empty).
    bus_segments, bus_stops: networks/bus/segments.geoparquet and
    stops.geoparquet (optional, may be empty). With a metro, a second panel
    shows its corridor, with station names and bus stops.
    """
    has_bus = bus_segments is not None and len(bus_segments) > 0
    if has_bus:
        edges = edges.assign(buses=edges["edge_id"].map(bus_frequency_by_edge(bus_segments)))
    segments = segments[segments["direction"] == 0] if len(segments) else segments
    stations = stations.drop_duplicates("station_id") if len(stations) else stations
    has_metro = len(segments) > 0
    if has_metro:
        fig, (ax, zoom) = plt.subplots(
            1, 2, figsize=(14, 10), layout="constrained", gridspec_kw={"width_ratios": [1.45, 1]}
        )
    else:
        x0, y0, x1, y1 = edges.total_bounds
        width = 11.0
        fig, ax = plt.subplots(figsize=(width, width * (y1 - y0) / (x1 - x0) + 1.2), layout="constrained")
    _draw(ax, edges, segments, stations)

    if has_metro:
        x0, y0, x1, y1 = segments.total_bounds
        pad = 1500.0
        x0, y0, x1, y1 = x0 - pad, y0 - pad / 2, x1 + pad, y1 + pad / 2
        near = edges.cx[x0:x1, y0:y1]
        _draw(zoom, near, segments, stations, scale=1.6)
        if has_bus and bus_stops is not None and len(bus_stops):
            zoom.scatter(bus_stops.geometry.x, bus_stops.geometry.y, s=5, color=INK_SECONDARY, linewidths=0, zorder=2.5)
        zoom.set_xlim(x0, x1)
        zoom.set_ylim(y0, y1)
        ax.add_patch(
            plt.Rectangle((x0, y0), x1 - x0, y1 - y0, fill=False, edgecolor=INK_SECONDARY, linewidth=0.8, zorder=5)
        )
        zoom.set_title("Metro corridor", loc="left", color=INK, fontsize=9)
        for row in stations.itertuples():
            dx, dy, ha = LABEL_OFFSETS.get(row.station_id, DEFAULT_OFFSET)
            zoom.annotate(
                getattr(row, "name", None) or row.station_id,
                (row.geometry.x, row.geometry.y),
                xytext=(dx, dy),
                textcoords="offset points",
                ha=ha,
                va="center",
                fontsize=7.5,
                color=INK,
                zorder=5,
                path_effects=[pe.withStroke(linewidth=2.5, foreground=SURFACE)],
            )

    present = set(edges["road_class"])
    for text, road_class in ROAD_LEGEND.items():
        if road_class in present:
            color, width = ROAD_STYLE[road_class]
            ax.plot([], [], color=color, linewidth=max(width, 0.8), label=text)
    for _, _, color, width, text in BUS_BINS if has_bus else []:
        ax.plot([], [], color=color, linewidth=width, label=text)
    if has_bus and has_metro and bus_stops is not None and len(bus_stops):
        ax.scatter([], [], s=5, color=INK_SECONDARY, linewidths=0, label="Bus stop (corridor panel)")
    for line_id in sorted(set(segments["line_id"])) if has_metro else []:
        label, color = METRO_LINES.get(line_id, (f"Metro: {line_id}", SLOTS[2]))
        ax.plot([], [], color=color, linewidth=3.0, label=label)
    if has_metro:
        ax.scatter([], [], s=26, color=SURFACE, edgecolors=INK, linewidths=1.2, label="Metro station")
    ax.legend(loc="upper left", fontsize=8)

    km = edges.geometry.length.sum() / 1000.0
    metro = ""
    if has_bus:
        metro += ", " + _count(bus_segments["route_id"].nunique(), "bus route")
        if bus_stops is not None:
            metro += f" ({_count(len(bus_stops), 'stop')})"
    if has_metro:
        metro += (
            f", {_count(segments['line_id'].nunique(), 'metro line')} "
            f"({segments['length_km'].sum():.0f} km), {_count(stations['station_id'].nunique(), 'station')}"
        )
    fig.suptitle(
        f"Land transport network, {island.title()}: {km:,.0f} km of road in {len(edges):,} edges{metro}\n"
        "Roads by class (darker and wider: more important)"
        + ("; roads used by buses in green, darker with more buses per hour" if has_bus else "")
        + ". Built networks, as used by the model.",
        x=0.01,
        ha="left",
        color=INK,
        fontsize=9,
    )
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output)
    plt.close(fig)
