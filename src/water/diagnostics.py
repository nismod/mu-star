"""Diagnostic plots and review reports for the water inflow inputs.

``swio`` checks SWIO runoff and rainfall against independent observations.
``gauge-review`` summarises delineated gauge drainage areas for review. Both
read processed data and results, and write figures and a Markdown report.
"""

import argparse
import calendar
import itertools
from pathlib import Path

import geopandas as gpd
import matplotlib
import numpy as np
import pandas as pd
import xarray as xr

from water.swio import area_means, monthly_volumes

matplotlib.use("Agg")
import matplotlib.pyplot as plt

# Light-mode tokens from the dataviz reference palette; slots 1-3 pass all-pairs CVD checks.
INK, INK_SECONDARY, GRID, AXIS, SURFACE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"
SLOTS = ["#257de0", "#f47230", "#00b894"]
SEQUENTIAL = {"within 20%": "#b6d5f8", "20-40%": "#519ced", "over 40%": "#1757ac"}
MONTH_LETTERS = [m[0] for m in calendar.month_abbr[1:]]
plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.size": 9,
        "axes.edgecolor": AXIS,
        "axes.labelcolor": INK_SECONDARY,
        "axes.titlecolor": INK,
        "axes.titlesize": 10,
        "xtick.color": INK_SECONDARY,
        "ytick.color": INK_SECONDARY,
        "legend.frameon": False,
        "legend.labelcolor": INK_SECONDARY,
        "figure.facecolor": SURFACE,
        "savefig.dpi": 150,
    }
)


def _axes(ax, ylabel=None):
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ["top", "right"]:
        ax.spines[side].set_visible(False)
    if ylabel:
        ax.set_ylabel(ylabel)


def _monthly_cycle(ax, series, labels, ylabel):
    """Plot calendar-month cycles with direct labels at the line ends, spaced so they do not collide."""
    ends = []
    for (name, values), color in zip(series.items(), SLOTS):
        ax.plot(range(12), values, color=color, linewidth=1.5, marker="o", markersize=3.5, label=labels[name])
        ends.append([values.iloc[-1], values.iloc[-1], labels[name].split(" (")[0]])
    low, high = ax.get_ylim()
    gap = (high - low) * 0.07
    ends.sort()
    for previous, current in itertools.pairwise(ends):
        current[1] = max(current[1], previous[1] + gap)
    for value, position, text in ends:
        ax.annotate(
            text,
            (11, value),
            xytext=(16, position),
            textcoords=("offset points", "data"),
            va="center",
            fontsize=7.5,
            color=INK_SECONDARY,
            arrowprops={"arrowstyle": "-", "color": AXIS, "linewidth": 0.6, "shrinkA": 0, "shrinkB": 3},
        )
    ax.set_xticks(range(12), MONTH_LETTERS)
    ax.set_xlim(-0.4, 13.2)
    _axes(ax, ylabel)


def _share_of_annual(values):
    cycle = values.groupby(values.index.month).mean().reindex(range(1, 13))
    return cycle / cycle.sum() * 100


def _markdown_table(frame):
    header = "| " + " | ".join(frame.columns) + " |"
    rule = "|" + "|".join("---" for _ in frame.columns) + "|"
    rows = [
        "| " + " | ".join("" if pd.isna(v) else str(v) for v in row) + " |" for row in frame.itertuples(index=False)
    ]
    return "\n".join([header, rule, *rows])


def crosswalk(hdb_gauges, grdc_stations, max_distance_m=2000, area_tolerance=0.01):
    """Match GRDC stations to HDB gauges by location and reported catchment area."""
    pairs = []
    for _, station in grdc_stations.iterrows():
        distance = hdb_gauges.distance(station.geometry)
        same_area = np.isclose(
            hdb_gauges.reported_catchment_area_km2, station.reported_catchment_area_km2, rtol=area_tolerance
        )
        candidates = hdb_gauges.loc[same_area & distance.le(max_distance_m).to_numpy()]
        if len(candidates):
            best = distance.loc[candidates.index].idxmin()
            pairs.append(
                {
                    "grdc_station_id": station.station_id,
                    "station_id": hdb_gauges.at[best, "station_id"],
                    "coordinate_offset_m": round(float(distance.loc[best])),
                }
            )
    return pd.DataFrame(pairs, columns=["grdc_station_id", "station_id", "coordinate_offset_m"])


def swio_report(paths, gauge_ids, output):
    output.mkdir(parents=True, exist_ok=True)
    climate = xr.open_dataset(paths["swio_climate"])
    runoff = xr.open_dataset(paths["swio_runoff"])
    crs = climate.spatial_ref.attrs["crs_wkt"]
    basins = gpd.read_parquet(paths["basins"])
    island = gpd.GeoDataFrame({"area": ["island"]}, geometry=[basins.union_all()], crs=basins.crs).set_index("area")

    # Stations on the island, each compared with SWIO over a 2 km radius.
    stations = gpd.read_parquet(paths["ghcn_stations"]).to_crs(basins.crs)
    stations = stations.loc[stations.within(island.geometry.iloc[0].buffer(1000))].set_index("station_id")
    circles = stations.assign(geometry=stations.buffer(2000))
    observed = pd.read_parquet(paths["ghcn_monthly"]).set_index(["station_id", "date"])
    swio_rain = area_means(climate.precipitation_mm, crs, circles)
    swio_temperature = area_means(climate.air_temperature_2m_c, crs, circles)
    station_rows, temperature_cycles, rain_cycles = [], {}, {}
    for station_id, station in stations.iterrows():
        obs = observed.loc[station_id]
        temperature = (obs.mean_daily_max_temperature_c + obs.mean_daily_min_temperature_c) / 2
        rain = pd.concat([swio_rain[station_id], obs.precipitation_mm], axis=1, keys=["swio", "observed"]).dropna()
        temp = pd.concat([swio_temperature[station_id], temperature], axis=1, keys=["swio", "observed"]).dropna()
        temp_cycle = temp.groupby(temp.index.month).mean()
        temperature_cycles[station.station_name] = temp_cycle - temp_cycle.mean()
        rain_cycles[station.station_name] = rain.apply(_share_of_annual)
        station_rows.append(
            {
                "Station": station.station_name,
                "Months compared": len(rain),
                "Annual rain, SWIO (mm)": round(rain.swio.mean() * 12),
                "Annual rain, observed (mm)": round(rain.observed.mean() * 12),
                "Wettest month, SWIO": calendar.month_abbr[rain_cycles[station.station_name].swio.idxmax()],
                "Wettest month, observed": calendar.month_abbr[rain_cycles[station.station_name].observed.idxmax()],
                "Monthly rain correlation": round(rain.swio.corr(rain.observed), 2),
                "Warmest month, SWIO": calendar.month_abbr[temp_cycle.swio.idxmax()],
                "Warmest month, observed": calendar.month_abbr[temp_cycle.observed.idxmax()],
                "Monthly temperature correlation": round(temp.swio.corr(temp.observed), 2),
            }
        )
    station_table = pd.DataFrame(station_rows)

    labels = {"swio": "SWIO", "observed": "Observed (GHCN)"}
    fig, axes = plt.subplots(1, len(stations), figsize=(4 * len(stations), 3.2), sharey=True, layout="constrained")
    for ax, (name, cycle) in zip(np.atleast_1d(axes), temperature_cycles.items()):
        _monthly_cycle(ax, cycle, labels, "Difference from annual mean (°C)")
        ax.set_title(name, loc="left")
    np.atleast_1d(axes)[0].legend(loc="lower left", fontsize=8)
    fig.suptitle("Temperature: seasonal cycle at GHCN stations, SWIO within 2 km", x=0.01, ha="left", color=INK)
    fig.savefig(output / "swio-temperature-seasonality.png")
    plt.close(fig)

    fig, axes = plt.subplots(1, len(stations), figsize=(4 * len(stations), 3.2), sharey=True, layout="constrained")
    for ax, (name, cycle) in zip(np.atleast_1d(axes), rain_cycles.items()):
        _monthly_cycle(ax, cycle, labels, "Share of annual rainfall (%)")
        ax.set_title(name, loc="left")
    np.atleast_1d(axes)[0].legend(loc="upper center", fontsize=8)
    fig.suptitle("Rainfall: seasonal cycle at GHCN stations, SWIO within 2 km", x=0.01, ha="left", color=INK)
    fig.savefig(output / "swio-rainfall-seasonality.png")
    plt.close(fig)

    # Gauged catchments: SWIO rainfall and runoff against observed flow.
    catchments = gpd.read_parquet(paths["gauge_catchments"]).set_index("station_id")
    hdb = pd.read_parquet(paths["hdb_flows"]).dropna(subset=["volume_m3"])
    grdc = pd.read_parquet(paths["grdc_flows"])
    pairs = crosswalk(gpd.read_parquet(paths["hdb_gauges"]), gpd.read_parquet(paths["grdc_stations"]))
    grdc_for = dict(zip(pairs.station_id, pairs.grdc_station_id))
    usable = catchments.loc[catchments.area_ratio.between(0.8, 1.25)].to_crs(basins.crs)
    gauge_rain = area_means(climate.precipitation_mm, crs, usable)
    gauge_runoff = monthly_volumes(runoff, usable)
    gauge_rows, gauge_cycles = [], {}
    for station_id in usable.index:
        if station_id in grdc_for:
            flows, source = grdc.loc[grdc.grdc_station_id.eq(grdc_for[station_id])].set_index("date").volume_m3, "GRDC"
        else:
            flows, source = hdb.loc[hdb.station_id.eq(station_id)].set_index("date").volume_m3, "HDB"
        table = pd.concat(
            [gauge_rain[station_id], gauge_runoff[station_id], flows],
            axis=1,
            keys=["swio_rain", "swio_runoff", "observed"],
        ).dropna()
        if len(table) < 36:
            continue
        cycles = table.apply(_share_of_annual)
        gauge_cycles[station_id] = (cycles, source)
        gauge_rows.append(
            {
                "Gauge": station_id,
                "Flow record": source,
                "Months": len(table),
                "Wettest month, SWIO rain": calendar.month_abbr[cycles.swio_rain.idxmax()],
                "Highest flow, SWIO runoff": calendar.month_abbr[cycles.swio_runoff.idxmax()],
                "Highest flow, observed": calendar.month_abbr[cycles.observed.idxmax()],
                "Lowest flow, SWIO runoff": calendar.month_abbr[cycles.swio_runoff.idxmin()],
                "Lowest flow, observed": calendar.month_abbr[cycles.observed.idxmin()],
                "Monthly flow correlation": round(table.swio_runoff.corr(table.observed), 2),
                "Seasonal cycle correlation": round(cycles.swio_runoff.corr(cycles.observed), 2),
            }
        )
    gauge_table = pd.DataFrame(gauge_rows)

    shown = [g for g in gauge_ids if g in gauge_cycles]
    labels = {"swio_rain": "SWIO rainfall", "swio_runoff": "SWIO runoff", "observed": "Observed flow"}
    fig, axes = plt.subplots(1, len(shown), figsize=(4 * len(shown), 3.2), sharey=True, layout="constrained")
    for ax, station_id in zip(np.atleast_1d(axes), shown):
        cycles, source = gauge_cycles[station_id]
        _monthly_cycle(ax, cycles, labels, "Share of annual total (%)")
        ax.set_title(
            f"{station_id} ({source}, {usable.at[station_id, 'delineated_catchment_area_km2']:.1f} km²)", loc="left"
        )
    np.atleast_1d(axes)[0].legend(loc="upper center", fontsize=8)
    fig.suptitle("Streamflow: seasonal cycle over gauge drainage areas", x=0.01, ha="left", color=INK)
    fig.savefig(output / "swio-streamflow-seasonality.png")
    plt.close(fig)

    # Internal consistency over the island: our conversions against SWIO's own totals.
    island_rain = area_means(climate.precipitation_mm, crs, island).island
    island_sampled = area_means(climate.precipitation_from_step_samples_mm, crs, island).island
    island_runoff = area_means(runoff.surface_runoff_mm + runoff.subsurface_runoff_mm, crs, island).island
    sampled = pd.concat([island_rain, island_sampled], axis=1, keys=["accumulated", "sampled"]).dropna()
    response = pd.concat([island_rain, island_runoff], axis=1, keys=["rain", "runoff"]).dropna()
    fig, axes = plt.subplots(1, 2, figsize=(8, 3.6), layout="constrained")
    ax = axes[0]
    ax.scatter(sampled.accumulated, sampled.sampled, s=10, color=SLOTS[0], edgecolors=SURFACE, linewidths=0.5)
    top = sampled.max().max() * 1.05
    ax.plot([0, top], [0, top], color=AXIS, linewidth=1)
    ax.annotate(
        "1:1", (top * 0.9, top * 0.9), xytext=(6, -12), textcoords="offset points", color=INK_SECONDARY, fontsize=8
    )
    ax.set_xlabel("From accumulated totals (mm per month)")
    _axes(ax, "From 6-second samples, scaled by 600 (mm per month)")
    ax.set_title("Sampling: single-step samples scale to the totals", loc="left")
    ax = axes[1]
    ax.scatter(response.rain, response.runoff, s=10, color=SLOTS[1], edgecolors=SURFACE, linewidths=0.5)
    ax.set_xlabel("SWIO rainfall (mm per month)")
    _axes(ax, "SWIO runoff (mm per month)")
    ax.set_title("Response: SWIO runoff follows SWIO rainfall", loc="left")
    fig.suptitle("Island means, one point per month", x=0.01, ha="left", color=INK_SECONDARY, fontsize=9)
    fig.savefig(output / "swio-internal-consistency.png")
    plt.close(fig)

    ratio = sampled.sampled.sum() / sampled.accumulated.sum()
    lines = [
        "# SWIO diagnostics",
        "",
        "Generated by `snakemake -c1 data/results/water/diagnostics/swio`. Regenerate rather than edit.",
        "",
        "## Internal consistency",
        "",
        f"- Monthly island rainfall scaled from 6-second samples (RAINNCV scaled by 600) is {ratio:.2f} times the "
        f"exact totals from accumulated RAINNC, with monthly correlation "
        f"{sampled.sampled.corr(sampled.accumulated):.3f} over {len(sampled)} months. The same single-step "
        "sampling assumption converts SFROFF and UDROFF to runoff.",
        f"- Island runoff correlates with island rainfall at {response.rain.corr(response.runoff):.2f} "
        f"month to month. Mean annual rainfall is {response.rain.mean() * 12:.0f} mm and runoff "
        f"{response.runoff.mean() * 12:.0f} mm.",
        "",
        "![Internal consistency](swio-internal-consistency.png)",
        "",
        "## Against station records (NOAA GHCN, SWIO within 2 km)",
        "",
        _markdown_table(station_table),
        "",
        "![Temperature seasonality](swio-temperature-seasonality.png)",
        "",
        "![Rainfall seasonality](swio-rainfall-seasonality.png)",
        "",
        "## Against gauged flows",
        "",
        "Gauges whose delineated drainage area is within 0.8 to 1.25 times the reported area, with at least "
        "36 months of record. GRDC records are used where a GRDC station matches the gauge.",
        "",
        _markdown_table(gauge_table),
        "",
        "![Streamflow seasonality](swio-streamflow-seasonality.png)",
        "",
    ]
    (output / "swio-diagnostics.md").write_text("\n".join(lines))


def _ratio_class(ratio):
    deviation = abs(np.log(ratio))
    if deviation <= np.log(1.2):
        return "within 20%"
    return "20-40%" if deviation <= np.log(1.4) else "over 40%"


def gauge_review(paths, output):
    output.mkdir(parents=True, exist_ok=True)
    basins = gpd.read_parquet(paths["basins"])
    hdb = gpd.read_parquet(paths["hdb_catchments"])
    grdc = gpd.read_parquet(paths["grdc_catchments"])
    gauges = gpd.read_parquet(paths["hdb_gauges"]).to_crs(basins.crs).set_index("station_id")
    stations = gpd.read_parquet(paths["grdc_stations"]).to_crs(basins.crs)
    pairs = crosswalk(gauges.reset_index(), stations)
    grdc = grdc.merge(pairs, left_on="station_id", right_on="grdc_station_id", suffixes=("_grdc", ""))

    review = hdb.drop(columns="geometry").merge(
        grdc[["station_id", "grdc_station_id", "coordinate_offset_m", "area_ratio", "snap_distance_m"]].rename(
            columns={"area_ratio": "grdc_area_ratio", "snap_distance_m": "grdc_snap_distance_m"}
        ),
        on="station_id",
        how="left",
    )
    review["class"] = review.area_ratio.map(_ratio_class)

    # Gauges close together but not nested may sit on parallel channels in the DEM.
    located = gauges.loc[review.station_id]
    nested = set(zip(review.station_id, review.downstream_station_id))
    neighbours = {}
    for station_id, point in located.geometry.items():
        near = located.distance(point).loc[lambda d: (d > 0) & (d <= 500)].index
        for other in near:
            if (station_id, other) not in nested and (other, station_id) not in nested:
                neighbours.setdefault(station_id, []).append(other)

    def issues(row):
        found = []
        if row["class"] != "within 20%":
            found.append(f"delineated area {row.area_ratio:.2f} times reported")
        if row.snap_distance_m >= 200:
            found.append(f"snapped {row.snap_distance_m:.0f} m")
        if row.station_id in neighbours:
            found.append(f"not nested with nearby {', '.join(neighbours[row.station_id])}")
        if pd.notna(row.grdc_area_ratio) and abs(np.log(row.grdc_area_ratio)) < abs(np.log(row.area_ratio)) - 0.05:
            found.append(f"GRDC location fits better ({row.grdc_area_ratio:.2f} times reported)")
        return "; ".join(found)

    review["issues"] = review.apply(issues, axis=1)

    fig, ax = plt.subplots(figsize=(7, 7.5), layout="constrained")
    basins.boundary.plot(ax=ax, color=AXIS, linewidth=0.5)
    order = review.set_index("station_id").delineated_catchment_area_km2.sort_values(ascending=False).index
    drawn = hdb.set_index("station_id").loc[order]
    for label, color in SEQUENTIAL.items():
        subset = drawn.loc[review.set_index("station_id").loc[order, "class"].eq(label)]
        if len(subset):
            subset.plot(ax=ax, color=color, edgecolor=SURFACE, linewidth=0.6, label=label)
    located.plot(ax=ax, color=INK, markersize=6)
    placed = []
    for station_id, point in located.geometry.items():
        if review.set_index("station_id").at[station_id, "issues"]:
            # Put the label of a gauge close to one already labelled below its point instead.
            crowded = any(point.distance(other) < 1500 for other in placed)
            ax.annotate(
                station_id,
                (point.x, point.y),
                xytext=(4, -10) if crowded else (4, 3),
                textcoords="offset points",
                fontsize=7,
                color=INK,
            )
            placed.append(point)
    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in SEQUENTIAL.values()]
    ax.legend(handles, [f"Area {k} of reported" for k in SEQUENTIAL], loc="lower left", fontsize=8)
    ax.set_axis_off()
    ax.set_title("Delineated gauge drainage areas (labelled gauges need review)", loc="left")
    fig.savefig(output / "gauge-review-map.png")
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(6, 5), layout="constrained")
    span = np.array([0.04, 250])
    ax.fill_between(span, span / 1.2, span * 1.2, color=GRID, linewidth=0)
    ax.plot(span, span, color=AXIS, linewidth=1)
    ax.scatter(
        review.reported_catchment_area_km2,
        review.delineated_catchment_area_km2,
        s=24,
        color=SLOTS[0],
        edgecolors=SURFACE,
        linewidths=0.8,
        label="HDB coordinates",
        zorder=3,
    )
    with_grdc = review.dropna(subset=["grdc_area_ratio"])
    ax.scatter(
        with_grdc.reported_catchment_area_km2,
        with_grdc.reported_catchment_area_km2 * with_grdc.grdc_area_ratio,
        s=24,
        marker="D",
        color=SLOTS[1],
        edgecolors=SURFACE,
        linewidths=0.8,
        label="GRDC coordinates",
        zorder=3,
    )
    for row in review.loc[review["class"].ne("within 20%")].itertuples():
        ax.annotate(
            row.station_id,
            (row.reported_catchment_area_km2, row.delineated_catchment_area_km2),
            xytext=(5, -3),
            textcoords="offset points",
            fontsize=7.5,
            color=INK,
        )
    ax.set(xscale="log", yscale="log", xlim=span, ylim=span)
    ax.set_xlabel("Reported catchment area (km²)")
    _axes(ax, "Delineated from the DEM (km²)")
    ax.legend(loc="upper left", fontsize=8)
    ax.annotate("±20%", (150, 150 * 1.2), xytext=(0, 4), textcoords="offset points", fontsize=7.5, color=INK_SECONDARY)
    ax.set_title("Reported and delineated gauge areas", loc="left")
    fig.savefig(output / "gauge-review-areas.png")
    plt.close(fig)

    columns = {
        "station_id": "Gauge",
        "reported_catchment_area_km2": "Reported (km²)",
        "delineated_catchment_area_km2": "Delineated (km²)",
        "area_ratio": "Ratio",
        "snap_distance_m": "Snap (m)",
        "downstream_station_id": "Next gauge downstream",
        "grdc_station_id": "GRDC station",
        "coordinate_offset_m": "HDB to GRDC offset (m)",
        "grdc_area_ratio": "Ratio at GRDC location",
        "issues": "Issues",
    }
    table = review[list(columns)].rename(columns=columns).round(2)
    table["Reviewer decision"] = ""
    flagged = review.loc[review.issues.ne("")]
    counts = review["class"].value_counts()
    lines = [
        "# Gauge drainage area review",
        "",
        "Generated by `snakemake -c1 data/results/water/hydrology/gauge-review`. Regenerate rather than "
        "edit; copy the table elsewhere to record decisions.",
        "",
        f"{len(review)} HDB gauges with a reported area were delineated from the 1 m LiDAR DEM at 20 m. "
        f"{counts.get('within 20%', 0)} are within 20% of the reported area, {counts.get('20-40%', 0)} within "
        f"20 to 40%, and {counts.get('over 40%', 0)} differ by more than 40%. GRDC stations matched to HDB "
        "gauges were also delineated from GRDC's own coordinates, as an independent check of location.",
        "",
        "![Map of delineated areas](gauge-review-map.png)",
        "",
        "![Reported and delineated areas](gauge-review-areas.png)",
        "",
        "## Gauges to review",
        "",
        "For each, decide whether to keep the gauge for validation and donor selection, correct its "
        "coordinates, or exclude it. Likely causes are canals or transfers that change the contributing "
        "area, coordinates on the wrong channel, or DEM artefacts such as roads and culverts.",
        "",
        *[f"- **{row.station_id}**: {row.issues}." for row in flagged.itertuples()],
        "",
        "## All gauges",
        "",
        _markdown_table(table),
        "",
    ]
    (output / "gauge-review.md").write_text("\n".join(lines))
    review.to_csv(output / "gauge-review.csv", index=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    swio = commands.add_parser("swio", help="SWIO runoff and rainfall against observations")
    gauges = commands.add_parser("gauge-review", help="Delineated gauge drainage areas for review")
    for command, names in [
        (
            swio,
            [
                "swio_climate",
                "swio_runoff",
                "basins",
                "ghcn_monthly",
                "ghcn_stations",
                "gauge_catchments",
                "hdb_gauges",
                "hdb_flows",
                "grdc_stations",
                "grdc_flows",
            ],
        ),
        (gauges, ["basins", "hdb_catchments", "grdc_catchments", "hdb_gauges", "grdc_stations"]),
    ]:
        for name in names:
            command.add_argument(f"--{name.replace('_', '-')}", type=Path, required=True)
        command.add_argument("output", type=Path)
    swio.add_argument("--gauges", nargs="+", default=[], help="Gauges to plot")
    args = vars(parser.parse_args())
    command, output, gauge_ids = args.pop("command"), args.pop("output"), args.pop("gauges", None)
    if command == "swio":
        swio_report(args, gauge_ids, output)
    else:
        gauge_review(args, output)


if __name__ == "__main__":
    main()
