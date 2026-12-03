"""Helpers for the energy notebooks (``notebooks/energy/**``), imported as ``h``.

They find, load and map the pipeline's files; they never build or download anything, and neither the
``energy`` package nor the workflow uses them. Production maps come from the separate viewer
(nismod/irv-standalone), so notebook plotting code belongs here, not in ``src/energy/``.

Paths, read on import from ``data_root`` in ``config/config.yaml`` (default: this repository's ``data/``)
and ``energy.region`` and ``energy.model_data`` in ``config/energy/energy.yaml``. ``<pack>`` below is
``<data>/processed/energy/<model_data>``.

- ``DATA_ROOT``, ``MODEL_DATA``, ``REGION``, ``REGION_SLUG``
- ``PROVIDED_DIR``    <pack>/provided             cleaned CEB tables
- ``OSM_CACHE_DIR``   <data>/incoming/Infrastructure/Energy/OpenStreetMap/<region>  roads, power features, outline
- ``NIGHTLIGHT_DIR``  <pack>/nightlight/<region>  radiance composite and lit pixels
- ``NETWORKS_DIR``    <pack>/networks/<network>   PyPSA network, metadata, GeoParquet layers, generators.csv,
  lines.csv, validation.json

Inputs (``00_inputs.ipynb``):

- ``load_provided()``, ``load_osm_cache()``: the cleaned CEB tables and OSM layers that exist.
- ``osm_paths()``, ``nightlight_paths()``, ``nightlight_monthly_tiles()``: where the input files are.
- ``load_nightlight_targets()``: the lit pixels as points.
- ``found(path, how)``: True if ``path`` exists, else prints the command ``how`` (``FETCH_OSM`` etc.).

Built networks (``01_networks.ipynb``):

- ``available_networks()``, ``list_networks()``: the built networks.
- ``load_layers(name)``: ``(nodes, edges)`` GeoDataFrames; ``power_nodes(nodes)`` drops the road nodes.
- ``load_validation(name)``, ``load_pypsa(name)``, ``summarise(name)``.
- ``explore_network(name)``: interactive Plotly map; ``plot_network(name)``, ``quick_map(**layers)``: static maps.
- ``MAURITIUS_BBOX``, ``RODRIGUES_BBOX``: boxes for the ``clip=`` argument.

Criticality (``02_criticality.ipynb``):

- ``CRITICALITY_NETWORK``: the network whose results the notebook reads, inferred-provided-<region>.
- ``CRITICALITY_DIR``: its results, <data>/results/energy/<date>-results/criticality/<network>.
- ``load_criticality()``: ``(summary, by_area)``, ``criticality.csv`` and ``criticality_by_area.csv``: one row per
  component in ``summary``, the components of the power flow (substations, transmission lines and transformers, and
  plants) by power flow and the distribution lines and transformers by connectivity (``method``).
- ``demand_levels()``: each island's peak and average demand, with its source.
- ``area_demand()``: each substation area's share of its island's demand, and its demand in MW.
- ``unmet_by_cause(summary, by_area)``: the unmet demand when each component of the power flow fails, per day and
  at peak, and at peak by cause (the failed substation's area, other areas without supply, areas partly supplied).
- ``unmet_by_area(summary, by_area)``: every substation area with unmet demand for each failure of a component of the
  power flow, with names.
- ``failures_by_island(summary)``: each island's peak demand and plant capacity, and the number of components
  failed and of failures leaving demand unmet, by type.
- ``plot_transmission_criticality(summary, quantity)``: transmission lines and transformers, substations and plants,
  coloured by the unmet demand when each fails, in one of ``QUANTITIES``.
- ``plot_failure(asset_id)``: the distribution network left without supply when one component of the power flow
  fails.
- ``plot_line_ratings()``: the transmission line ratings the analysis used, by design voltage and number of
  circuits.
- ``distribution_line_counts(summary)``: each island's distribution lines and how many leave demand unmet.
- ``largest_distribution_failures(summary, by_area)``: the distribution lines and transformers whose failure leaves
  the most demand unmet.
- ``plot_distribution_criticality(summary, quantity)``: the distribution lines and transformers, coloured by the unmet
  demand when each fails, in one of ``QUANTITIES``.
"""

from __future__ import annotations

import functools
import json
import math
import shlex
from pathlib import Path

import geopandas as gpd
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import shapely
import yaml
from matplotlib import patheffects
from matplotlib.cm import ScalarMappable
from matplotlib.colors import LinearSegmentedColormap, LogNorm, Normalize
from matplotlib.lines import Line2D

from energy import osm as energy_osm
from energy import paths as energy_paths
from energy.nightlights import tile_name

# --- Settings -----------------------------------------------------------------

REPO_ROOT = energy_paths.repo_root()
CONFIG_PATH = REPO_ROOT / "config" / "energy" / "energy.yaml"


def _load_energy_config() -> dict:
    """Return the ``energy:`` section of config/energy/energy.yaml (``{}`` when the file is missing)."""
    if not CONFIG_PATH.is_file():
        return {}
    loaded = yaml.safe_load(CONFIG_PATH.read_text()) or {}
    return loaded.get("energy") or {}


ENERGY_CONFIG = _load_energy_config()


def _setting(*keys: str, default=None):
    """Read a nested setting from the energy config, e.g. ``_setting("osm", "network_type")``."""
    value = ENERGY_CONFIG
    for key in keys:
        if not isinstance(value, dict):
            return default
        value = value.get(key)
    return default if value is None else value


REGION = str(_setting("region", default="mauritius-rodrigues")).strip()
REGION_SLUG = energy_osm.region_slug(REGION)
NETWORK_TYPE = str(_setting("osm", "network_type", default="drive")).strip()

DATA_ROOT = energy_paths.data_root()
MODEL_DATA = energy_paths.model_data()
PROVIDED_DIR = energy_paths.processed_energy_dir(DATA_ROOT) / "provided"
OSM_CACHE_DIR = DATA_ROOT / energy_osm.osm_cache_dir_relative(REGION)
NIGHTLIGHT_DIR = energy_paths.processed_energy_dir(DATA_ROOT) / "nightlight" / REGION_SLUG
NIGHTLIGHT_MONTHLY_DIR = DATA_ROOT / str(
    _setting(
        "nightlight",
        "source",
        "monthly_dir",
        default="incoming/Infrastructure/Energy/Nighttime Lights/viirs-2024-monthly",
    )
)
NETWORKS_DIR = energy_paths.network_output_dir(DATA_ROOT)

# Rough lon/lat boxes for zooming to one island (Mauritius and Rodrigues are about 560 km apart).
MAURITIUS_BBOX = (57.3, -20.6, 57.9, -19.9)
RODRIGUES_BBOX = (63.3, -19.8, 63.5, -19.6)

# --- Terminal commands that create the files (printed by ``found()``) ---------


def repo_relative(path: Path) -> str:
    """Return ``path`` relative to the repository where possible, as Snakemake is run from there."""
    path = Path(path)
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def build_command(*paths: Path) -> str:
    """Return ``snakemake -c1 <path> ...``, which makes the files at ``paths``."""
    return "snakemake -c1 " + " ".join(shlex.quote(repo_relative(path)) for path in paths)


# The three networks' files: Snakemake makes them when asked for them by path.
NETWORK_NAMES = ("provided-mauritius", f"inferred-osm-{REGION_SLUG}", f"inferred-provided-{REGION_SLUG}")
NETWORK_FILES = tuple(NETWORKS_DIR / name / f"{name}.nc" for name in NETWORK_NAMES)
BUILD_NETWORKS = build_command(*NETWORK_FILES)


def found(path: Path, how: str) -> bool:
    """Return True if ``path`` exists; otherwise print one line saying what to run and return False."""
    path = Path(path)
    if path.exists():
        return True
    print(f"not found: {path} -- run: {how}")
    return False


# --- Inputs: the cleaned CEB data ---------------------------------------------

PROVIDED_FILES = (
    "substations.parquet",
    "snapped_substations.parquet",
    "transmission_routes.parquet",
    "generation_points.parquet",
    "generation_areas.parquet",
    "generation_sites.csv",
    "generators.csv",
    "monthly_peak_demand_mw.csv",
    "annual_sector_demand_gwh.csv",
    "substation_snap_distances.csv",
)
PREPARE_PROVIDED = build_command(PROVIDED_DIR / "generators.csv")


def _read_table(path: Path) -> pd.DataFrame | gpd.GeoDataFrame:
    """Read a CSV as a DataFrame or a (Geo)Parquet file as a GeoDataFrame."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path)
    return gpd.read_parquet(path)


def load_provided() -> dict[str, pd.DataFrame]:
    """Return the ``PROVIDED_FILES`` that exist in ``PROVIDED_DIR``, keyed by file name without extension.

    Parquet files load as GeoDataFrames and CSVs as DataFrames. The ``prepare_energy_assets`` rule
    writes them; ``PREPARE_PROVIDED`` is the command that runs it.
    """
    tables = {}
    for name in PROVIDED_FILES:
        path = PROVIDED_DIR / name
        if path.is_file():
            tables[path.stem] = _read_table(path)
    return tables


# --- Inputs: the OpenStreetMap cache ------------------------------------------


def osm_paths() -> dict[str, Path]:
    """Return the ``roads``, ``power`` and ``aoi`` paths that the ``fetch_energy_osm`` rule downloads.

    As in the workflow, a path set in ``energy.osm.roads`` or ``energy.osm.aoi`` replaces the download.
    """
    roads_override = _setting("osm", "roads")
    aoi_override = _setting("osm", "aoi")
    return {
        "roads": DATA_ROOT / (roads_override or energy_osm.roads_cache_relative(REGION, NETWORK_TYPE)),
        "power": DATA_ROOT / energy_osm.power_cache_relative(REGION),
        "aoi": DATA_ROOT / (aoi_override or energy_osm.aoi_cache_relative(REGION)),
    }


def load_osm_cache() -> dict[str, gpd.GeoDataFrame]:
    """Return dict(roads, power, aoi) GeoDataFrames for the files of ``osm_paths()`` that exist."""
    return {key: energy_osm.read_vector(path) for key, path in osm_paths().items() if path.is_file()}


# Asking for the roads file downloads all three OpenStreetMap layers.
FETCH_OSM = build_command(DATA_ROOT / energy_osm.roads_cache_relative(REGION, NETWORK_TYPE))


# --- Inputs: the night lights -------------------------------------------------


def nightlight_monthly_tiles() -> list[Path]:
    """Return the monthly VIIRS tiles the workflow expects (cached or not), one per configured object id."""
    object_ids = _setting("nightlight", "source", "object_ids", default=list(range(120, 132)))
    return [NIGHTLIGHT_MONTHLY_DIR / tile_name(index, int(oid)) for index, oid in enumerate(object_ids, start=1)]


# Asking for the first tile downloads all twelve.
FETCH_NIGHTLIGHTS = build_command(nightlight_monthly_tiles()[0])


def nightlight_paths() -> dict[str, Path]:
    """Return the paths of the radiance ``composite``, the lit pixels (``targets``) and their ``metadata``.

    ``composite`` is the raster set in ``energy.nightlight.nightlights``, else the one built from the monthly tiles.
    """
    override = _setting("nightlight", "nightlights")
    return {
        "composite": DATA_ROOT / override if override else NIGHTLIGHT_DIR / "viirs-composite.tif",
        "targets": NIGHTLIGHT_DIR / "targets.geoparquet",
        "metadata": NIGHTLIGHT_DIR / "metadata.json",
    }


BUILD_NIGHTLIGHT_COMPOSITE = build_command(nightlight_paths()["composite"])
BUILD_NIGHTLIGHT_TARGETS = build_command(nightlight_paths()["targets"])


def load_nightlight_targets() -> gpd.GeoDataFrame:
    """Return the lit pixels ("targets") inside the area of interest, one point each."""
    path = nightlight_paths()["targets"]
    if not path.is_file():
        raise FileNotFoundError(f"{path} does not exist; run: {BUILD_NIGHTLIGHT_TARGETS}")
    return gpd.read_parquet(path)


# --- Built networks -----------------------------------------------------------


def _geoparquet_dir(name: str) -> Path:
    return NETWORKS_DIR / name / "geoparquet"


def available_networks() -> list[str]:
    """Return the names of the built networks, e.g. ``["provided-mauritius", "inferred-osm-mauritius-rodrigues"]``.

    A network is built when its ``geoparquet/`` folder holds the spatial manifest and the node and edge layers.
    """
    names = []
    for manifest in sorted(NETWORKS_DIR.glob("*/geoparquet/*-spatial-manifest.json")):
        name = manifest.name.removesuffix("-spatial-manifest.json")
        layers = manifest.parent
        if (layers / f"{name}-nodes.geoparquet").is_file() and (layers / f"{name}-edges.geoparquet").is_file():
            names.append(name)
    return names


def load_manifest(name: str) -> dict:
    """Return a network's spatial manifest: layer checksums, counts, bounding boxes and the electrical-values note."""
    return json.loads((_geoparquet_dir(name) / f"{name}-spatial-manifest.json").read_text())


def load_layers(name: str) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Return ``(nodes, edges)`` GeoDataFrames of a built network (EPSG:4326)."""
    layers = _geoparquet_dir(name)
    nodes = gpd.read_parquet(layers / f"{name}-nodes.geoparquet")
    edges = gpd.read_parquet(layers / f"{name}-edges.geoparquet")
    return nodes, edges


def load_validation(name: str) -> dict:
    """Return a network's validation report (``NETWORKS_DIR/<name>/validation.json``), or ``{}`` if absent."""
    path = NETWORKS_DIR / name / "validation.json"
    return json.loads(path.read_text()) if path.exists() else {}


def load_pypsa(name: str):
    """Return a network's PyPSA object (``pypsa`` is imported here so the other helpers do not need it)."""
    import pypsa

    return pypsa.Network(str(NETWORKS_DIR / name / f"{name}.nc"))


def summarise(name: str) -> dict:
    """Return a network's node and edge counts, line length (km), CRS, column names and manifest notes."""
    nodes, edges = load_layers(name)
    manifest = load_manifest(name)
    return {
        "network": name,
        "methodology": manifest.get("methodology"),
        "nodes": len(nodes),
        "edges": len(edges),
        "line_length_km": round(float(edges["length_km"].sum()), 1),
        "crs": edges.crs.to_string() if edges.crs is not None else None,
        "node_kinds": nodes["kind"].value_counts(dropna=False).to_dict(),
        "edge_sources": edges["source"].value_counts(dropna=False).to_dict(),
        "node_columns": list(nodes.columns),
        "edge_columns": list(edges.columns),
        "electrical_values_note": manifest.get("electrical_values_note"),
    }


def list_networks() -> pd.DataFrame:
    """Return a table of the built networks: name, whether inferred, counts, line length (km), validation status."""
    rows = []
    for name in available_networks():
        manifest = load_manifest(name)
        totals = manifest.get("totals", {})
        rows.append(
            {
                "network": name,
                "inferred": manifest.get("inferred"),
                "nodes": totals.get("nodes"),
                "edges": totals.get("edges"),
                "line_length_km": round(float(totals.get("line_length_km", float("nan"))), 1),
                "validation": load_validation(name).get("status", "-"),
            }
        )
    return pd.DataFrame(rows, columns=["network", "inferred", "nodes", "edges", "line_length_km", "validation"])


def power_nodes(nodes: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Return the nodes not marked ``is_inferred``, or all nodes if there are none.

    In an inferred network this drops the road nodes and transformer buses, leaving substations and generators.
    """
    if "is_inferred" in nodes.columns:
        keep = ~nodes["is_inferred"].fillna(False).astype(bool)
        if keep.any():
            return nodes.loc[keep]
    return nodes


# --- Maps ---------------------------------------------------------------------

# tab10 palette (matches the viewer's line colours).
_TAB10 = (
    "#1f77b4",
    "#ff7f0e",
    "#2ca02c",
    "#d62728",
    "#9467bd",
    "#8c564b",
    "#e377c2",
    "#7f7f7f",
    "#bcbd22",
    "#17becf",
)


def _clip(frame: gpd.GeoDataFrame, clip) -> gpd.GeoDataFrame:
    """Crop a layer to a ``(minx, miny, maxx, maxy)`` box (``None`` leaves it unchanged)."""
    if clip is None:
        return frame
    minx, miny, maxx, maxy = clip
    return frame.cx[minx:maxx, miny:maxy]


def quick_map(*, clip=None, ax=None, title=None, figsize=(9, 9), **layers):
    """Draw GeoDataFrames on one static map, e.g. ``quick_map(roads=roads, power=power, aoi=aoi)``.

    Each keyword is a legend label and a GeoDataFrame or ``(GeoDataFrame, style)``, where ``style`` holds
    matplotlib keyword arguments. ``None`` layers are skipped. Polygons are drawn as outlines, points on
    top. ``clip`` is a ``(minx, miny, maxx, maxy)`` box such as ``MAURITIUS_BBOX``.
    """
    if ax is None:
        _, ax = plt.subplots(figsize=figsize)
    drawn = 0
    for index, (label, layer) in enumerate(layers.items()):
        frame, style = layer if isinstance(layer, tuple) else (layer, {})
        if frame is None:
            continue
        frame = _clip(frame, clip)
        if frame.empty:
            continue
        colour = _TAB10[index % len(_TAB10)]
        geometry_type = str(frame.geometry.geom_type.iloc[0])
        if geometry_type.endswith("Polygon"):
            # Outlines only: the boundary is a line layer, which also gives a legend entry.
            frame = frame.set_geometry(frame.geometry.boundary)
            options = {"color": colour, "linewidth": 1.0, "zorder": 1}
        elif geometry_type.endswith("LineString"):
            options = {"color": colour, "linewidth": 0.6, "zorder": 2}
        else:
            options = {"color": colour, "markersize": 24, "edgecolor": "white", "linewidth": 0.3, "zorder": 5}
        options.update(style)
        frame.plot(ax=ax, label=label, **options)
        drawn += 1
    ax.set_axis_off()
    if drawn:
        ax.legend(loc="upper left")
    if title:
        ax.set_title(title)
    return ax


def plot_network(
    name,
    *,
    nodes="power",
    node_color_by="kind",
    edge_color_by="source",
    node_size=None,
    ax=None,
    title=None,
    figsize=(9, 11),
    clip=None,
):
    """Draw a static map of one network's edges and nodes.

    ``nodes``: ``"power"`` (see :func:`power_nodes`), ``"all"`` or ``"none"``. ``clip``: a
    ``(minx, miny, maxx, maxy)`` box to zoom to, such as ``MAURITIUS_BBOX``.
    """
    node_layer, edge_layer = load_layers(name)
    edge_layer = _clip(edge_layer, clip)
    node_layer = _clip(node_layer, clip)
    if ax is None:
        _, ax = plt.subplots(figsize=figsize)

    # Fewer than 500 edges with several edge_color_by values: colour by it. Otherwise thin grey.
    few_edges = (
        edge_color_by in edge_layer.columns
        and len(edge_layer) < 500
        and edge_layer[edge_color_by].nunique(dropna=True) > 1
    )
    if few_edges:
        edge_layer.plot(ax=ax, column=edge_color_by, legend=True, categorical=True, linewidth=0.8)
    else:
        edge_layer.plot(ax=ax, color="0.75", linewidth=0.4)

    selection = {"power": power_nodes(node_layer), "all": node_layer}.get(nodes)
    if selection is not None and len(selection):
        size = node_size if node_size is not None else (36 if len(selection) < 500 else 6)
        # With grey edges, colour the nodes by kind so the legend shows them.
        if not few_edges and node_color_by in selection.columns and selection[node_color_by].nunique(dropna=True) > 1:
            selection.plot(ax=ax, column=node_color_by, categorical=True, legend=True, markersize=size, zorder=5)
        else:
            selection.plot(ax=ax, color="crimson", markersize=size, edgecolor="white", linewidth=0.3, zorder=5)

    shown = 0 if selection is None else len(selection)
    ax.set_axis_off()
    ax.set_title(title or f"{name}\n{len(edge_layer)} edges · {shown} nodes shown ({nodes})")
    return ax


def _line_coords(gdf: gpd.GeoDataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(lon, lat)`` arrays of every line part in ``gdf``, with a NaN after each part.

    Plotly breaks the line at a NaN, so one trace can draw a whole layer. Missing and empty
    geometries are skipped.
    """
    parts = shapely.get_parts(gdf.geometry.to_numpy())
    parts = parts[~shapely.is_empty(parts)]
    counts = shapely.get_num_coordinates(parts)
    coords = shapely.get_coordinates(parts)
    stacked = np.full((len(coords) + len(parts), 2), np.nan)
    is_coordinate = np.ones(len(stacked), dtype=bool)
    is_coordinate[np.cumsum(counts + 1) - 1] = False  # the NaN row after each part
    stacked[is_coordinate] = coords
    return stacked[:, 0], stacked[:, 1]


def explore_network(name, *, roads=True, clip=None, map_style="open-street-map"):
    """Return an interactive Plotly map of one network on an OpenStreetMap basemap (no API key needed).

    One trace per edge ``source`` in the viewer's tab10 colours, with the OSM roads drawn first, underneath.
    Substation and generator buses are marked, with their attributes on hover. ``roads=False`` hides the
    OSM roads; ``clip`` is a ``(minx, miny, maxx, maxy)`` box.
    """
    import plotly.graph_objects as go

    node_layer, edge_layer = load_layers(name)
    edge_layer = _clip(edge_layer, clip)
    node_layer = _clip(node_layer, clip)

    fig = go.Figure()
    if "source" in edge_layer.columns:
        categories = sorted(str(s) for s in edge_layer["source"].dropna().unique())
        colour = {c: _TAB10[i % len(_TAB10)] for i, c in enumerate(categories)}
        for src in sorted(categories, key=lambda c: c != "osm"):  # draw osm first
            if src == "osm" and not roads:
                continue
            grp = edge_layer[edge_layer["source"].astype(str).eq(src)]
            lons, lats = _line_coords(grp)
            width = 1.5 if src == "osm" else 2.5
            fig.add_trace(
                go.Scattermap(
                    lon=lons,
                    lat=lats,
                    mode="lines",
                    name=src,
                    line={"width": width, "color": colour[src]},
                    hoverinfo="skip",
                )
            )
    elif len(edge_layer):
        lons, lats = _line_coords(edge_layer)
        fig.add_trace(
            go.Scattermap(lon=lons, lat=lats, mode="lines", name="edges", line={"width": 2}, hoverinfo="skip")
        )

    # Mark only substation and generator buses, as the viewer does.
    node_styles = {"substation": ("#111827", 8), "generator": ("#7c3aed", 11)}
    if "kind" in node_layer.columns:
        kinds = node_layer["kind"].astype("string")
        cols = [
            c for c in ("bus_id", "name", "kind", "source", "v_nom_kv", "model_v_nom_kv") if c in node_layer.columns
        ]
        for kind_val, (colour_hex, size) in node_styles.items():
            grp = node_layer[kinds.eq(kind_val)]
            if grp.empty:
                continue
            hover = (
                grp[cols].apply(lambda r: "<br>".join(f"{c}: {r[c]}" for c in cols if pd.notna(r[c])), axis=1)
                if cols
                else None
            )
            fig.add_trace(
                go.Scattermap(
                    lon=grp.geometry.x,
                    lat=grp.geometry.y,
                    mode="markers",
                    name=f"{kind_val} bus",
                    marker={"size": size, "color": colour_hex},
                    text=hover,
                    hoverinfo="text" if cols else "skip",
                )
            )

    bounds = (edge_layer if len(edge_layer) else node_layer).total_bounds
    center = {"lon": float((bounds[0] + bounds[2]) / 2), "lat": float((bounds[1] + bounds[3]) / 2)}
    span = max(bounds[2] - bounds[0], bounds[3] - bounds[1], 1e-3)
    zoom = min(max(math.log2(360 / span) - 1, 3), 12)
    fig.update_layout(
        map={"style": map_style, "center": center, "zoom": zoom},
        margin={"l": 0, "r": 0, "t": 30, "b": 0},
        legend={"yanchor": "top", "y": 0.99, "xanchor": "left", "x": 0.01},
        title=name,
        height=650,
    )
    return fig


# --- Criticality ------------------------------------------------------------------

# The network whose criticality results the notebook reads.
CRITICALITY_NETWORK = f"inferred-provided-{REGION_SLUG}"
CRITICALITY_DIR = energy_paths.results_energy_dir(DATA_ROOT) / "criticality" / CRITICALITY_NETWORK
RUN_CRITICALITY = build_command(CRITICALITY_DIR / "criticality.csv")
DEMAND_DIR = energy_paths.processed_energy_dir(DATA_ROOT) / "demand" / CRITICALITY_NETWORK

# Colours: a blue scale for amounts, greys for context and for assets whose failure leaves no demand unmet,
# red for the failed asset.
_SCALE = LinearSegmentedColormap.from_list("unmet", ["#86b6ef", "#3987e5", "#1c5cab", "#0d366b"])
_CONTEXT, _NO_UNMET, _TEXT, _FAILED = "#dddbd5", "#a3a29c", "#52514e", "#d03b3b"
_DESIGN_VOLTAGE_COLOURS = ("#2a78d6", "#eb6834", "#1baf7a")
_HALO = [patheffects.withStroke(linewidth=3, foreground="white")]  # keeps labels readable over lines


def load_criticality() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return ``(summary, by_area)``: ``criticality.csv``, one row per component, and ``criticality_by_area.csv``.

    ``method`` in ``summary`` is ``power_flow`` for substations, transmission lines and transformers, and plants, and
    ``connectivity`` for distribution lines and transformers.
    """
    summary = pd.read_csv(CRITICALITY_DIR / "criticality.csv", dtype={"asset_id": str, "name": str})
    summary["line_ids"] = summary["line_ids"].fillna("")
    return summary, pd.read_csv(CRITICALITY_DIR / "criticality_by_area.csv", dtype={"asset_id": str})


def power_flow_components(summary: pd.DataFrame, by_area: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return the rows of ``summary`` and ``by_area`` for the components of the power flow: substations,
    transmission lines and transformers, and plants."""
    components = summary[summary["method"].eq("power_flow")]
    return components, by_area[by_area["asset_id"].isin(components["asset_id"])]


@functools.lru_cache(maxsize=1)
def _criticality_layers() -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    return load_layers(CRITICALITY_NETWORK)


@functools.lru_cache(maxsize=1)
def _node_areas() -> pd.Series:
    """Return the substation area (``area_bus_id``) of every node, by ``bus_id``."""
    return pd.read_csv(DEMAND_DIR / "service_weights_nodes.csv").set_index("bus_id")["area_bus_id"]


def _route_of_line(summary: pd.DataFrame) -> dict[str, str]:
    """Return the transmission line (route) of each line segment of the power flow, by line_id."""
    routes = summary[summary["asset_type"].eq("transmission_line")]
    return {
        segment: route
        for route, segments in zip(routes["asset_id"], routes["line_ids"])
        for segment in segments.split()
    }


def _draw(frame: gpd.GeoDataFrame, ax, **style) -> None:
    """Plot ``frame`` on ``ax`` unless it is empty (geopandas cannot plot an empty layer)."""
    if len(frame):
        frame.plot(ax=ax, **style)


def _island_bounds(islands, margin: float = 0.01) -> tuple[float, float, float, float]:
    """Return a ``(minx, miny, maxx, maxy)`` box around all the network nodes on ``islands``."""
    nodes, _ = _criticality_layers()
    minx, miny, maxx, maxy = nodes[nodes["region"].isin(list(islands))].total_bounds
    return (minx - margin, miny - margin, maxx + margin, maxy + margin)


def _transmission_lines(edges: gpd.GeoDataFrame, summary: pd.DataFrame) -> gpd.GeoDataFrame:
    """Return the edges that are line segments of the power flow in ``summary``."""
    return edges[edges["line_id"].isin(_route_of_line(summary))]


def _transformers(edges: gpd.GeoDataFrame, summary: pd.DataFrame, asset_type: str) -> gpd.GeoDataFrame:
    """Return the transformers of ``asset_type`` in ``summary`` at their ``bus0``, with their ``asset_id``."""
    ids = summary.loc[summary["asset_type"].eq(asset_type), "asset_id"]
    transformers = edges[edges["component_type"].eq("Transformer") & edges["asset_id"].isin(ids)]
    return transformers.set_geometry(shapely.get_point(transformers.geometry.to_numpy(), 0))


def _dot(colour: str, label: str, size: float = 8, marker: str = "o") -> Line2D:
    return Line2D(
        [],
        [],
        marker=marker,
        linestyle="",
        markersize=size,
        markerfacecolor=colour,
        markeredgecolor="white",
        label=label,
    )


@functools.lru_cache(maxsize=1)
def _plants() -> gpd.GeoDataFrame:
    """Return the plants of the criticality network at their own sites.

    From ``generators.csv`` of the network; plants without a location are not in the network and are left out.
    """
    table = pd.read_csv(NETWORKS_DIR / CRITICALITY_NETWORK / "generators.csv").dropna(subset=["bus_id"])
    table = table.rename(columns={"generator_id": "asset_id", "region": "island", "output_capacity_mw": "capacity_mw"})
    points = gpd.points_from_xy(table["lon"], table["lat"], crs="EPSG:4326")
    return gpd.GeoDataFrame(table[["asset_id", "name", "carrier", "island", "capacity_mw"]], geometry=points)


# The two quantities of the criticality tables, with the words used for them in titles and colour bars.
QUANTITIES = {
    "unmet_mwh_per_day": ("per day of outage", "MWh per day"),
    "unmet_peak_mw": ("at peak demand", "MW"),
}


@functools.lru_cache(maxsize=1)
def _area_demand_mw() -> pd.DataFrame:
    """Return each substation area's name, island, share of its island's demand, and demand at peak and average (MW).

    Indexed by ``bus_id``: ``service_weights_substations.csv`` times ``demand_levels.csv``, both in ``DEMAND_DIR``.
    """
    from energy.criticality import demand_by_supply_point  # imports PyPSA, so only when needed

    weights = pd.read_csv(DEMAND_DIR / "service_weights_substations.csv")
    levels = demand_levels()
    table = weights.set_index("bus_id")[["name", "island", "service_weight"]].rename(
        columns={"service_weight": "share_of_island_demand"}
    )
    table["peak_demand_mw"] = demand_by_supply_point(weights, levels, "peak")
    table["average_demand_mw"] = demand_by_supply_point(weights, levels, "average")
    return table


def demand_levels() -> pd.DataFrame:
    """Return each island's peak and average demand (MW) and its source: ``demand_levels.csv`` in ``DEMAND_DIR``."""
    return pd.read_csv(DEMAND_DIR / "demand_levels.csv")


def area_demand() -> pd.DataFrame:
    """Return each substation area's share of its island's demand and its demand at peak and average (MW)."""
    table = _area_demand_mw().rename(columns={"name": "area_name"}).reset_index(drop=True)
    return table.sort_values(["island", "peak_demand_mw"], ascending=[True, False]).reset_index(drop=True)


def failures_by_island(summary: pd.DataFrame) -> pd.DataFrame:
    """Return, for each island, its peak demand and plant capacity (MW), and the number of components of the power
    flow failed, by type, and of those failures that leave demand unmet.

    ``largest_plant_capacity_mw``: the capacity of the island's largest plant. When ``plant_capacity_mw`` minus
    ``largest_plant_capacity_mw`` exceeds ``peak_demand_mw``, no single plant failure on the island leaves demand
    unmet for lack of generation.
    """
    plants = _plants()
    peak = demand_levels().query("level == 'peak'").set_index("island")["demand_mw"]
    table = pd.DataFrame(
        {
            "peak_demand_mw": peak,
            "plant_capacity_mw": plants.groupby("island")["capacity_mw"].sum(),
            "largest_plant_capacity_mw": plants.groupby("island")["capacity_mw"].max(),
        }
    )
    components = summary[summary["method"].eq("power_flow")]
    unmet = components["unmet_peak_mw"].gt(0) | components["unmet_mwh_per_day"].gt(0)
    failed = components.groupby(["island", "asset_type"]).size()
    leaving = components[unmet].groupby(["island", "asset_type"]).size()
    for asset_type in components["asset_type"].drop_duplicates():
        table[f"{asset_type}s_failed"] = [int(failed.get((island, asset_type), 0)) for island in table.index]
        table[f"{asset_type}s_leaving_demand_unmet"] = [
            int(leaving.get((island, asset_type), 0)) for island in table.index
        ]
    return table.rename_axis("island").reset_index()


# Where the unmet demand of one failure falls, by substation area.
AREA_STATUS = ("failed substation's area", "without supply", "partly supplied")


def unmet_by_area(summary: pd.DataFrame, by_area: pd.DataFrame) -> pd.DataFrame:
    """Return ``criticality_by_area.csv`` with names: one row per failure of a component of the power flow and
    substation area with unmet demand.

    ``asset_name`` and ``area_name`` name the failed component and the area. ``area_status``, one of
    ``AREA_STATUS``: the failed substation's own area; another area left without supply at peak; or another area
    that keeps some supply. ``unmet_share_of_peak``: the share of the area's peak demand that is unmet. Rows follow
    the order of :func:`unmet_by_cause`.
    """
    summary, by_area = power_flow_components(summary, by_area)
    assets = summary.set_index("asset_id")
    area_peak = _area_demand_mw()["peak_demand_mw"]
    table = by_area.copy()
    is_substation = table["asset_id"].map(assets["asset_type"]).eq("substation")
    own = is_substation & table["area_bus_id"].eq("bus::" + table["asset_id"])
    share = table["unmet_peak_mw"] / table["area_bus_id"].map(area_peak)
    table["area_status"] = np.select([own, share.ge(0.999)], AREA_STATUS[:2], AREA_STATUS[2])
    table["unmet_share_of_peak"] = share
    table["asset_name"] = table["asset_id"].map(assets["name"])
    table["asset_mwh_per_day"] = table["asset_id"].map(assets["unmet_mwh_per_day"])
    table["asset_peak_mw"] = table["asset_id"].map(assets["unmet_peak_mw"])
    table = table.sort_values(
        ["asset_mwh_per_day", "asset_peak_mw", "asset_id", "unmet_peak_mw"], ascending=[False, False, True, False]
    )
    columns = ["asset_id", "asset_name", "area_name", "area_bus_id", "area_status", "unmet_share_of_peak"]
    return table[[*columns, "unmet_mwh_per_day", "unmet_peak_mw"]].reset_index(drop=True)


def unmet_by_cause(summary: pd.DataFrame, by_area: pd.DataFrame) -> pd.DataFrame:
    """Return, for each component of the power flow whose failure leaves demand unmet, its two unmet quantities and
    where the unmet demand at peak falls, by the ``area_status`` of :func:`unmet_by_area`.

    ``failed_substation_area_peak_mw``: a failed substation's own area. ``areas_without_supply`` and
    ``areas_without_supply_peak_mw``: the other areas that lose all their supply. ``areas_partly_supplied_peak_mw``:
    unmet demand in areas that keep some supply, because the plants left cannot cover them or lines reach their
    ratings. ``unmet_peak_due_to_ratings_mw``: the part of ``unmet_peak_mw`` due to the ratings of lines and
    transformers.
    """
    summary, by_area = power_flow_components(summary, by_area)
    areas = unmet_by_area(summary, by_area)
    rows = []
    for asset_id, asset in summary.set_index("asset_id").iterrows():
        unmet = float(asset["unmet_peak_mw"])
        if unmet <= 0 and asset["unmet_mwh_per_day"] <= 0:
            continue
        failure_areas = areas[areas["asset_id"].eq(asset_id)]
        at_peak = failure_areas.groupby("area_status")["unmet_peak_mw"].sum()
        parts = {status: float(at_peak.get(status, 0.0)) for status in AREA_STATUS}
        without = failure_areas.loc[failure_areas["area_status"].eq(AREA_STATUS[1]), "area_name"]
        rows.append(
            {
                "asset_id": asset_id,
                "asset_name": asset["name"],
                "asset_type": asset["asset_type"],
                "unmet_mwh_per_day": float(asset["unmet_mwh_per_day"]),
                "unmet_peak_mw": unmet,
                "failed_substation_area_peak_mw": parts[AREA_STATUS[0]],
                "areas_without_supply": ", ".join(without),
                "areas_without_supply_peak_mw": parts[AREA_STATUS[1]],
                "areas_partly_supplied_peak_mw": parts[AREA_STATUS[2]],
                "unmet_peak_due_to_ratings_mw": float(asset["unmet_peak_due_to_ratings_mw"]),
            }
        )
    table = pd.DataFrame(rows).sort_values(["unmet_mwh_per_day", "unmet_peak_mw"], ascending=False)
    return table.reset_index(drop=True)


def plot_transmission_criticality(
    summary: pd.DataFrame, quantity: str = "unmet_mwh_per_day", *, clip=None, ax=None, figsize=(9, 11)
):
    """Map the transmission lines and transformers, substations and plants, coloured by the unmet demand when each
    fails.

    ``quantity``: ``"unmet_mwh_per_day"`` or ``"unmet_peak_mw"`` (``QUANTITIES``). Plants are drawn at their own
    sites. ``clip``: a ``(minx, miny, maxx, maxy)`` box in degrees; the default is the islands with transmission
    lines.
    """
    what, unit = QUANTITIES[quantity]
    nodes, edges = _criticality_layers()
    unmet = summary.set_index("asset_id")[quantity]
    transmission = _transmission_lines(edges, summary).copy()
    transmission["unmet"] = transmission["line_id"].map(_route_of_line(summary)).map(unmet).fillna(0.0)
    substations = nodes[nodes["kind"].eq("substation")].copy()
    substation_id = substations["bus_id"].str.removeprefix("bus::")  # the asset_id of the criticality tables
    substations["unmet"] = substation_id.map(unmet).fillna(0.0)
    substations["name"] = substation_id.map(summary.set_index("asset_id")["name"]).fillna(substation_id)
    plants = _plants().copy()
    plants["unmet"] = plants["asset_id"].map(unmet).fillna(0.0)
    transformers = _transformers(edges, summary, "transmission_transformer")
    transformers["unmet"] = transformers["asset_id"].map(unmet).fillna(0.0)
    clip = clip or _island_bounds(set(transmission["region"]))
    roads, transmission, substations, plants, transformers = (
        _clip(frame, clip)
        for frame in (edges[edges["source"].eq("osm")], transmission, substations, plants, transformers)
    )
    plants = plants.sort_values("unmet")  # a plant with unmet demand is drawn over one at the same site without
    largest = [frame["unmet"].max() for frame in (transmission, substations, plants, transformers) if len(frame)]
    norm = Normalize(0, max([*largest, 1.0]))
    if ax is None:
        _, ax = plt.subplots(figsize=figsize)
    _draw(roads, ax, color=_CONTEXT, linewidth=0.2, zorder=1)
    line_leaves_unmet = transmission["unmet"].round(1) > 0
    substation_leaves_unmet = substations["unmet"].round(1) > 0
    plant_leaves_unmet = plants["unmet"].round(1) > 0
    transformer_leaves_unmet = transformers["unmet"].round(1) > 0
    _draw(transmission[~line_leaves_unmet], ax, color=_NO_UNMET, linewidth=1.2, zorder=2)
    if line_leaves_unmet.any():
        colours = _SCALE(norm(transmission.loc[line_leaves_unmet, "unmet"].to_numpy()))
        _draw(transmission[line_leaves_unmet], ax, color=colours, linewidth=3, zorder=3)
    plant_colours = [
        _SCALE(norm(value)) if leaves else _NO_UNMET for value, leaves in zip(plants["unmet"], plant_leaves_unmet)
    ]
    ax.scatter(
        plants.geometry.x,
        plants.geometry.y,
        s=36,
        marker="s",
        c=plant_colours,
        edgecolor="white",
        linewidth=1,
        zorder=4,
    )
    colours = [
        _SCALE(norm(value)) if leaves else _NO_UNMET
        for value, leaves in zip(substations["unmet"], substation_leaves_unmet)
    ]
    ax.scatter(
        substations.geometry.x, substations.geometry.y, s=70, c=colours, edgecolor="white", linewidth=1.5, zorder=4
    )
    transformer_colours = [
        _SCALE(norm(value)) if leaves else _NO_UNMET
        for value, leaves in zip(transformers["unmet"], transformer_leaves_unmet)
    ]
    ax.scatter(
        transformers.geometry.x,
        transformers.geometry.y,
        s=40,
        marker="D",
        c=transformer_colours,
        edgecolor="white",
        linewidth=1,
        zorder=4,
    )
    for name, point in zip(substations["name"], substations.geometry):
        ax.annotate(
            name,
            (point.x, point.y),
            xytext=(6, 4),
            textcoords="offset points",
            fontsize=8,
            color=_TEXT,
            path_effects=_HALO,
            zorder=5,
        )
    plt.colorbar(
        ScalarMappable(norm, _SCALE), ax=ax, shrink=0.4, label=f"Unmet demand when the component fails ({unit})"
    )
    leaves, leaves_none = "failure leaves demand unmet", "failure leaves no demand unmet"
    entries = [
        (line_leaves_unmet.any(), Line2D([], [], color=_SCALE(0.6), linewidth=3, label=f"transmission line, {leaves}")),
        (
            (~line_leaves_unmet).any(),
            Line2D([], [], color=_NO_UNMET, linewidth=1.2, label=f"transmission line, {leaves_none}"),
        ),
        (substation_leaves_unmet.any(), _dot(_SCALE(0.6), f"substation, {leaves}")),
        ((~substation_leaves_unmet).any(), _dot(_NO_UNMET, f"substation, {leaves_none}")),
        (plant_leaves_unmet.any(), _dot(_SCALE(0.6), f"plant, {leaves}", size=7, marker="s")),
        ((~plant_leaves_unmet).any(), _dot(_NO_UNMET, f"plant, {leaves_none}", size=7, marker="s")),
        (transformer_leaves_unmet.any(), _dot(_SCALE(0.6), f"transformer, {leaves}", size=6, marker="D")),
        ((~transformer_leaves_unmet).any(), _dot(_NO_UNMET, f"transformer, {leaves_none}", size=6, marker="D")),
        (len(roads) > 0, Line2D([], [], color=_CONTEXT, linewidth=1, label="estimated distribution network")),
    ]
    ax.legend(handles=[entry for drawn, entry in entries if drawn], loc="upper left", frameon=False, fontsize=8)
    ax.set_axis_off()
    ax.set_title(f"Unmet demand when each component fails: {what}", loc="left")
    return ax


def distribution_line_counts(summary: pd.DataFrame, threshold_mw: float = 1.0) -> pd.DataFrame:
    """Return, for each island, its distribution lines, those in service in radial operation, the number whose
    failure leaves at least ``threshold_mw`` unmet at peak, and the largest unmet demand at peak (MW)."""
    lines = summary[summary["asset_type"].eq("distribution_line")].groupby("island")
    return pd.DataFrame(
        {
            "distribution_lines": lines.size(),
            "in_service": lines["in_service"].sum(),
            f"lines_leaving_{threshold_mw:g}_mw_unmet": lines["unmet_peak_mw"].agg(
                lambda unmet: int((unmet >= threshold_mw).sum())
            ),
            "largest_unmet_peak_mw": lines["unmet_peak_mw"].max(),
        }
    ).reset_index()


def largest_distribution_failures(
    summary: pd.DataFrame, by_area: pd.DataFrame, count: int = 10, quantity: str = "unmet_peak_mw"
) -> pd.DataFrame:
    """Return the ``count`` distribution lines and transformers whose failure leaves the most demand unmet in
    ``quantity`` (one of ``QUANTITIES``), with the substation area each is in."""
    failures = summary[summary["method"].eq("connectivity")].nlargest(count, quantity)
    area_of_asset = by_area.drop_duplicates("asset_id").set_index("asset_id")["area_name"]
    failures = failures.assign(area_name=failures["asset_id"].map(area_of_asset))
    columns = ["asset_id", "asset_type", "area_name", "island", "unmet_peak_mw", "unmet_mwh_per_day"]
    return failures[columns].reset_index(drop=True)


def plot_distribution_criticality(
    summary: pd.DataFrame, quantity: str = "unmet_peak_mw", *, clip=None, ax=None, figsize=(9, 11)
):
    """Map the distribution lines and transformers, coloured on a log scale by the unmet demand when each fails.

    ``quantity``: one of ``QUANTITIES``. Lines and transformers in service whose failure leaves less than a hundredth
    of the largest value unmet are grey, and open lines, which radial operation leaves out of service, are dotted.
    ``clip``: a ``(minx, miny, maxx, maxy)`` box in degrees; the default is the island with the most distribution
    lines.
    """
    what, unit = QUANTITIES[quantity]
    nodes, edges = _criticality_layers()
    lines = summary[summary["asset_type"].eq("distribution_line")].set_index("asset_id")
    clip = clip or _island_bounds([lines["island"].value_counts().index[0]])
    roads = edges[edges["line_id"].isin(lines.index)].copy()
    roads["unmet"] = roads["line_id"].map(lines[quantity]).fillna(0.0)
    roads["open"] = ~roads["line_id"].map(lines["in_service"]).fillna(False).astype(bool)
    roads = _clip(roads, clip).sort_values("unmet")  # the largest values are drawn on top
    transformers = _transformers(edges, summary, "distribution_transformer")
    transformers["unmet"] = transformers["asset_id"].map(summary.set_index("asset_id")[quantity]).fillna(0.0)
    transformers = _clip(transformers, clip).sort_values("unmet")
    top = max([float(frame["unmet"].max()) for frame in (roads, transformers) if len(frame)] + [1e-3])
    norm = LogNorm(top / 100, top)
    leaves_unmet = roads["unmet"] >= top / 100
    transformer_leaves_unmet = transformers["unmet"] >= top / 100
    transmission = _clip(_transmission_lines(edges, summary), clip)
    substations = _clip(nodes[nodes["kind"].eq("substation")], clip)
    if ax is None:
        _, ax = plt.subplots(figsize=figsize)
    _draw(roads[roads["open"]], ax, color=_NO_UNMET, linewidth=0.4, linestyle=(0, (1, 2)), zorder=1)
    _draw(roads[~leaves_unmet & ~roads["open"]], ax, color=_CONTEXT, linewidth=0.3, zorder=1)
    if leaves_unmet.any():
        colours = _SCALE(norm(roads.loc[leaves_unmet, "unmet"].to_numpy()))
        _draw(roads[leaves_unmet], ax, color=colours, linewidth=0.9, zorder=2)
    _draw(transmission, ax, color=_NO_UNMET, linewidth=1.0, zorder=3)
    ax.scatter(
        substations.geometry.x, substations.geometry.y, s=25, color=_NO_UNMET, edgecolor="white", linewidth=1, zorder=4
    )
    transformer_colours = [
        _SCALE(norm(value)) if leaves else _CONTEXT
        for value, leaves in zip(transformers["unmet"], transformer_leaves_unmet)
    ]
    ax.scatter(
        transformers.geometry.x,
        transformers.geometry.y,
        s=30,
        marker="D",
        c=transformer_colours,
        edgecolor="white",
        linewidth=0.8,
        zorder=4,
    )
    plt.colorbar(
        ScalarMappable(norm, _SCALE),
        ax=ax,
        shrink=0.4,
        label=f"Unmet demand when the component fails ({unit}, log scale)",
    )
    small = f"failure leaves under {top / 100:.2g} {unit} unmet"
    entries = [
        (
            leaves_unmet.any(),
            Line2D([], [], color=_SCALE(0.6), linewidth=1.5, label="distribution line, failure leaves demand unmet"),
        ),
        (
            (~leaves_unmet & ~roads["open"]).any(),
            Line2D([], [], color=_CONTEXT, linewidth=1, label=f"distribution line, {small}"),
        ),
        (
            roads["open"].any(),
            Line2D([], [], color=_NO_UNMET, linewidth=1, linestyle=(0, (1, 2)), label="distribution line, open"),
        ),
        (
            transformer_leaves_unmet.any(),
            _dot(_SCALE(0.6), "distribution transformer, failure leaves demand unmet", size=6, marker="D"),
        ),
        (
            (~transformer_leaves_unmet).any(),
            _dot(_CONTEXT, f"distribution transformer, {small}", size=6, marker="D"),
        ),
        (len(transmission) > 0, Line2D([], [], color=_NO_UNMET, linewidth=1, label="transmission line")),
        (len(substations) > 0, _dot(_NO_UNMET, "substation", size=6)),
    ]
    ax.legend(handles=[entry for drawn, entry in entries if drawn], loc="lower left", frameon=False, fontsize=8)
    ax.set_axis_off()
    ax.set_title(f"Unmet demand when each component of the distribution network fails: {what}", loc="left")
    return ax


def plot_failure(
    asset_id: str,
    *,
    summary: pd.DataFrame | None = None,
    by_area: pd.DataFrame | None = None,
    clip=None,
    ax=None,
    figsize=(9, 11),
):
    """Map the distribution lines left without supply when ``asset_id``, a component of the power flow (substation,
    transmission line or transformer, or plant), fails.

    Each line is coloured by the share of its substation area's peak demand that is unmet; a line between two
    areas takes the smaller share of its two ends. A box gives the unmet demand and, at peak, its causes (see
    :func:`unmet_by_cause`). ``clip``: a ``(minx, miny, maxx, maxy)`` box in degrees; the default is the
    component's island.
    """
    if summary is None or by_area is None:
        summary, by_area = load_criticality()
    asset = summary.set_index("asset_id").loc[asset_id]
    asset_type = asset["asset_type"].replace("_", " ")
    if asset["method"] != "power_flow":
        raise ValueError(f"{asset_id} is a {asset_type}: plot_failure maps the components of the power flow")
    nodes, edges = _criticality_layers()
    failure_areas = by_area[by_area["asset_id"].eq(asset_id)]
    area_peak = failure_areas["area_bus_id"].map(_area_demand_mw()["peak_demand_mw"])
    share = (failure_areas["unmet_peak_mw"] / area_peak).clip(upper=1.0)
    share.index = failure_areas["area_bus_id"]
    areas = _node_areas()
    transmission = _transmission_lines(edges, summary)
    lines = edges[edges["component_type"].eq("Line")].drop(index=transmission.index)
    ends = [lines[end].map(areas).map(share).fillna(0.0) for end in ("bus0", "bus1")]
    lines["share"] = np.minimum(*ends)
    clip = clip or _island_bounds([asset["island"]])
    lines = _clip(lines, clip)
    substations = _clip(nodes[nodes["kind"].eq("substation")], clip)

    if ax is None:
        _, ax = plt.subplots(figsize=figsize)
    unserved = lines["share"] > 0
    _draw(lines[~unserved], ax, color=_CONTEXT, linewidth=0.3, zorder=1)
    _draw(lines[unserved], ax, color=_SCALE(lines.loc[unserved, "share"].to_numpy()), linewidth=0.7, zorder=2)
    _draw(_clip(transmission, clip), ax, color=_NO_UNMET, linewidth=1.0, zorder=3)
    ax.scatter(
        substations.geometry.x, substations.geometry.y, s=25, color=_NO_UNMET, edgecolor="white", linewidth=1, zorder=4
    )
    if asset["asset_type"] == "transmission_line":
        failed = transmission[transmission["line_id"].isin(asset["line_ids"].split())]
        _draw(failed, ax, color=_FAILED, linewidth=3, zorder=5)
        where = failed.geometry.union_all().representative_point()
        failed_key = Line2D([], [], color=_FAILED, linewidth=3, label="failed transmission line")
    else:
        if asset["asset_type"] == "substation":
            bus_id = f"bus::{asset_id}"
        elif asset["asset_type"] == "transmission_transformer":
            bus_id = edges.set_index("asset_id").at[asset_id, "bus0"]
        else:
            bus_id = f"asset::{asset_id}"
        where = nodes.set_index("bus_id").geometry[bus_id]
        ax.scatter([where.x], [where.y], s=110, color=_FAILED, edgecolor="white", linewidth=1.5, zorder=5)
        failed_key = _dot(_FAILED, f"failed {asset_type}", size=10)
    ax.annotate(
        asset["name"], (where.x, where.y), xytext=(8, -12), textcoords="offset points", color=_TEXT, path_effects=_HALO
    )
    if unserved.any():
        plt.colorbar(
            ScalarMappable(Normalize(0, 1), _SCALE), ax=ax, shrink=0.4, label="Share of the area's peak demand unmet"
        )
    key = [failed_key, Line2D([], [], color=_CONTEXT, linewidth=1, label="distribution line, supplied")]
    if len(_clip(transmission, clip)):
        key.append(Line2D([], [], color=_NO_UNMET, linewidth=1, label="transmission line"))
    if len(substations):
        key.append(_dot(_NO_UNMET, "substation", size=6))
    ax.legend(handles=key, loc="lower left", frameon=False, fontsize=8)
    ax.text(
        0.01,
        0.99,
        _unmet_breakdown(asset_id, asset, summary, by_area),
        transform=ax.transAxes,
        va="top",
        bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.85},  # readable over the network
        zorder=5,
    )
    ax.set_axis_off()
    ax.set_title(
        f"Distribution network without supply when one component fails:\n{asset['name']} ({asset_type})", loc="left"
    )
    return ax


def _unmet_breakdown(asset_id, asset, summary, by_area) -> str:
    """Return the unmet demand when ``asset_id`` fails, and at peak its causes (see :func:`unmet_by_cause`)."""
    peak = float(asset["unmet_peak_mw"])
    lines = [
        f"Unmet demand per day of outage: {asset['unmet_mwh_per_day']:,.0f} MWh",
        f"Unmet demand at peak: {peak:.1f} MW",
    ]
    if peak <= 0:
        return "\n".join(lines)
    why = unmet_by_cause(summary, by_area).set_index("asset_id").loc[asset_id]
    if why["failed_substation_area_peak_mw"] > 0:
        lines.append(f"  failed substation's area: {why['failed_substation_area_peak_mw']:.1f} MW")
    if why["areas_without_supply_peak_mw"] > 0:
        lines.append(
            f"  areas without supply: {why['areas_without_supply_peak_mw']:.1f} MW ({why['areas_without_supply']})"
        )
    if why["areas_partly_supplied_peak_mw"] > 0:
        lines.append(f"  areas partly supplied: {why['areas_partly_supplied_peak_mw']:.1f} MW")
    return "\n".join(lines)


def plot_line_ratings(*, clip=None, ax=None, figsize=(9, 11)):
    """Map the transmission line ratings, by design voltage (colour) and number of circuits (width).

    From ``line_ratings.csv`` of ``build_energy_criticality``, the ratings the power flow used. The key gives the
    rating of each design voltage and number of circuits at the nominal voltage of the lines.
    ``clip``: a ``(minx, miny, maxx, maxy)`` box in degrees; the default is the islands with transmission lines.
    """
    ratings = pd.read_csv(CRITICALITY_DIR / "line_ratings.csv")
    _, edges = _criticality_layers()
    lines = edges.merge(ratings, on="line_id", how="inner")
    clip = clip or _island_bounds(set(lines["region"]))
    lines = _clip(lines, clip)
    if ax is None:
        _, ax = plt.subplots(figsize=figsize)
    voltages = sorted(lines["design_voltage_kv"].unique())
    if len(voltages) > len(_DESIGN_VOLTAGE_COLOURS):
        raise ValueError(f"{len(voltages)} design voltages; colours for {len(_DESIGN_VOLTAGE_COLOURS)} only")
    colour_of = dict(zip(voltages, _DESIGN_VOLTAGE_COLOURS))
    for (kv, count, rating), block in lines.groupby(["design_voltage_kv", "circuits", "rating_mva"], sort=True):
        circuit_word = "circuit" if count == 1 else "circuits"
        label = f"{kv:g} kV, {count:g} {circuit_word}: {rating:.0f} MVA, {block['length_km'].sum():.0f} km"
        _draw(block, ax, color=colour_of[kv], linewidth=1.2 * count, label=label, zorder=2)
    roads = _clip(edges[edges["source"].eq("osm")], clip)
    _draw(roads, ax, color=_CONTEXT, linewidth=0.2, zorder=1, label="estimated distribution network")
    nominal = "/".join(f"{kv:g}" for kv in sorted(lines["nominal_voltage_kv"].unique()))
    title = f"Design voltage, circuits: rating at {nominal} kV, length"
    ax.legend(loc="upper left", frameon=False, title=title, alignment="left")
    ax.set_axis_off()
    ax.set_title("Transmission line ratings by design voltage and number of circuits", loc="left")
    return ax
