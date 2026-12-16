"""Plots of modelled economic output and the jobs allocated from it.

Reads only the economy interface tables (see workflow/0-preprocess/economy.smk):
``economic-activity.parquet`` (output per model cell) and
``<zoning>/jobs.parquet`` with ``jobs-by-section.csv``. No network access or
private packages needed.
"""

from pathlib import Path

import geopandas as gpd
import h3
import matplotlib

matplotlib.use("Agg")
import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import shapely

OUTPUT_LABEL = "Gross output (USD)"
JOBS_LABEL = "Jobs"


def cells_to_geodataframe(table: pd.DataFrame) -> gpd.GeoDataFrame:
    """Add H3 cell polygons (EPSG:4326) to a table with an ``h3_index`` column."""
    polygons = [shapely.Polygon([(lng, lat) for lat, lng in h3.cell_to_boundary(cell)]) for cell in table["h3_index"]]
    return gpd.GeoDataFrame(table, geometry=polygons, crs="EPSG:4326")


def _lognorm(values: pd.Series) -> mcolors.LogNorm:
    positive = values[values > 0]
    return mcolors.LogNorm(vmin=positive.min(), vmax=positive.max())


def _map_panel(ax, cells: gpd.GeoDataFrame, column: str, title: str, label: str, limits=None) -> None:
    """Cells coloured on a log scale; cells with nothing are drawn pale grey."""
    empty = cells[cells[column] <= 0]
    if len(empty):
        empty.plot(ax=ax, color="0.93", linewidth=0)
    shown = cells[cells[column] > 0]
    norm = _lognorm(shown[column])
    shown.plot(ax=ax, column=column, cmap="viridis_r", norm=norm, linewidth=0)
    colorbar = plt.colorbar(plt.cm.ScalarMappable(norm=norm, cmap="viridis_r"), ax=ax, fraction=0.04, pad=0.02)
    colorbar.set_label(label)
    ax.set_title(title)
    ax.set_axis_off()
    if limits is not None:
        ax.set_xlim(limits[0::2])
        ax.set_ylim(limits[1::2])
    ax.set_aspect(1 / np.cos(np.radians(np.mean(ax.get_ylim()))))


def plot_output_and_jobs_maps(activity: pd.DataFrame, jobs: pd.DataFrame, path, dpi: int, limits=None) -> None:
    """Total output (model cells) beside total jobs (zoning cells)."""
    sections = [c for c in activity.columns if c.startswith("output_") and not c.startswith("output_std_")]
    output = activity.assign(output=activity[sections].sum(axis=1))[["h3_index", "output"]]
    fig, axs = plt.subplots(ncols=2, figsize=(14, 6))
    _map_panel(axs[0], cells_to_geodataframe(output), "output", "Modelled output per cell", OUTPUT_LABEL, limits)
    _map_panel(axs[1], cells_to_geodataframe(jobs[["h3_index", "jobs"]]), "jobs", "Jobs per cell", JOBS_LABEL, limits)
    fig.savefig(path, dpi=dpi, bbox_inches="tight")
    plt.close(fig)


def plot_output_by_section_maps(activity: pd.DataFrame, path, dpi: int, limits=None) -> None:
    """One small map of output per modelled section, each on its own colour scale."""
    sections = sorted(
        c.removeprefix("output_")
        for c in activity.columns
        if c.startswith("output_") and not c.startswith("output_std_")
    )
    cells = cells_to_geodataframe(activity)
    ncols = 5
    nrows = -(-len(sections) // ncols)
    fig, axs = plt.subplots(nrows=nrows, ncols=ncols, figsize=(4 * ncols, 3.6 * nrows), squeeze=False)
    for ax, section in zip(axs.flat, sections):
        _map_panel(ax, cells, f"output_{section}", f"Section {section}", "USD", limits)
    for ax in list(axs.flat)[len(sections) :]:
        ax.set_axis_off()
    fig.savefig(path, dpi=dpi, bbox_inches="tight")
    plt.close(fig)


def plot_section_totals(summary: pd.DataFrame, path, dpi: int) -> None:
    """Modelled output and allocated jobs by section (bars), employment as markers."""
    summary = summary.set_index("section")
    fig, axs = plt.subplots(ncols=2, figsize=(12, 4), sharex=True)
    (summary["modelled_output"].fillna(0) / 1e9).plot.bar(ax=axs[0], color="tab:blue")
    axs[0].set(title="Modelled output", ylabel="USD billion", xlabel="ISIC section")
    summary["jobs_allocated"].plot.bar(ax=axs[1], color="tab:orange", label="Allocated jobs")
    axs[1].plot(range(len(summary)), summary["employment"], "k_", markersize=14, label="Census employment")
    axs[1].set(title="Jobs", ylabel="Persons", xlabel="ISIC section")
    axs[1].legend()
    fig.savefig(path, dpi=dpi, bbox_inches="tight")
    plt.close(fig)


def concentration_curve(values: pd.Series) -> pd.DataFrame:
    """Cumulative share of the total held by the largest cells, largest first."""
    ranked = values.sort_values(ascending=False).to_numpy()
    return pd.DataFrame({"cells": np.arange(1, len(ranked) + 1), "share": np.cumsum(ranked) / ranked.sum()})


def plot_concentration(activity: pd.DataFrame, jobs: pd.DataFrame, path, dpi: int) -> None:
    """Share of output and of jobs held by the largest cells (steep = concentrated)."""
    sections = [c for c in activity.columns if c.startswith("output_") and not c.startswith("output_std_")]
    series = {
        f"Output, model cells (n={len(activity)})": activity[sections].sum(axis=1),
        f"Jobs, zoning cells (n={len(jobs)})": jobs["jobs"],
    }
    fig, ax = plt.subplots(figsize=(6, 4.5))
    for label, values in series.items():
        curve = concentration_curve(values)
        ax.plot(curve["cells"], curve["share"], label=label)
    ax.set(xscale="log", xlabel="Largest cells (count)", ylabel="Cumulative share of total", ylim=(0, 1.02))
    ax.grid(alpha=0.3)
    ax.legend()
    fig.savefig(path, dpi=dpi, bbox_inches="tight")
    plt.close(fig)


def plot_output_and_jobs(
    activity_path, jobs_path, summary_path, output_directory, dpi: int = 300, limits=None
) -> list[Path]:
    """Write all output and jobs figures into ``output_directory``; returns their paths."""
    output_directory = Path(output_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    activity = pd.read_parquet(activity_path)
    jobs = pd.read_parquet(jobs_path)
    summary = pd.read_csv(summary_path)

    paths = {
        "output_and_jobs_maps": lambda p: plot_output_and_jobs_maps(activity, jobs, p, dpi, limits),
        "output_by_section_maps": lambda p: plot_output_by_section_maps(activity, p, dpi, limits),
        "section_totals": lambda p: plot_section_totals(summary, p, dpi),
        "concentration": lambda p: plot_concentration(activity, jobs, p, dpi),
    }
    written = []
    for name, draw in paths.items():
        path = output_directory / f"{name}.png"
        draw(path)
        written.append(path)
    return written
