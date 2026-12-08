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


def _hydrological_year(index):
    """Mauritian hydrological year, November to October, labelled by the year it ends."""
    return index.year + (index.month >= 11)


def _anomalies(table):
    """Subtract each column's own calendar-month mean, leaving the year-to-year departures."""
    return table - table.groupby(table.index.month).transform("mean")


def _full_years(table):
    """Rows in hydrological years with all 12 months present."""
    years = _hydrological_year(table.index)
    return table.loc[table.iloc[:, 0].groupby(years).transform("size").to_numpy() == 12]


def _timeseries(axes, tables, labels, ylabel, titles):
    """Monthly lines for each table, with gaps left where a month is missing."""
    for ax, (name, table) in zip(axes, tables.items()):
        months = pd.date_range(table.index.min(), table.index.max(), freq="MS")
        for (column, values), color in zip(table.reindex(months).items(), SLOTS):
            ax.plot(values.index, values, color=color, linewidth=1, label=labels[column])
        ax.set_title(titles[name], loc="left")
        _axes(ax, ylabel)
    axes[0].legend(loc="lower right", bbox_to_anchor=(1, 1.02), ncols=len(labels), fontsize=8)


def interannual(output, station_rain, station_names, gauge_flows, gauge_areas):
    """Plot SWIO against observed monthly series and test whether a few years drive the seasonal mismatch.

    ``station_rain`` maps station to a frame of monthly ``swio`` and ``observed``
    rainfall over each full record; ``gauge_flows`` maps gauge to monthly ``swio``
    and ``observed`` volumes over their overlap. Returns Markdown lines.
    """
    rain_labels = {"swio": "SWIO", "observed": "Observed (GHCN)"}
    overlap = {name: table.dropna() for name, table in station_rain.items()}
    start = min(table.index.min() for table in overlap.values())
    fig, axes = plt.subplots(len(overlap), 1, figsize=(10, 2.6 * len(overlap)), sharex=True, layout="constrained")
    _timeseries(
        np.atleast_1d(axes),
        {name: station_rain[name].loc[start:] for name in overlap},
        rain_labels,
        "Rainfall (mm per month)",
        station_names,
    )
    fig.suptitle("Rainfall: monthly totals at GHCN stations, SWIO within 2 km", x=0.01, ha="left", color=INK)
    fig.savefig(output / "swio-rainfall-timeseries.png")
    plt.close(fig)

    flow_labels = {"swio": "SWIO runoff", "observed": "Observed flow (HDB)"}
    depths = {g: table / (gauge_areas[g] * 1e3) for g, table in gauge_flows.items()}
    shown = list(depths)[:4]
    fig, axes = plt.subplots(len(shown), 1, figsize=(10, 2.2 * len(shown)), sharex=True, layout="constrained")
    _timeseries(
        np.atleast_1d(axes),
        {g: depths[g] for g in shown},
        flow_labels,
        "Depth (mm per month)",
        {g: f"{g} ({gauge_areas[g]:.1f} km²)" for g in shown},
    )
    fig.suptitle("Streamflow: monthly depth over gauge drainage areas", x=0.01, ha="left", color=INK)
    fig.savefig(output / "swio-streamflow-timeseries.png")
    plt.close(fig)

    # Rainfall spread across years: median and interquartile range for each calendar month, full records.
    fig, axes = plt.subplots(
        1, len(station_rain), figsize=(4.5 * len(station_rain), 3.2), sharey=True, layout="constrained"
    )
    station_rows = []
    for ax, (name, table) in zip(np.atleast_1d(axes), station_rain.items()):
        medians = {}
        for (column, values), color in zip(table.items(), SLOTS):
            values = values.dropna()
            by_month = values.groupby(values.index.month)
            quartiles = by_month.quantile([0.25, 0.5, 0.75]).unstack()
            ax.fill_between(range(12), quartiles[0.25], quartiles[0.75], color=color, alpha=0.18, linewidth=0)
            ax.plot(
                range(12),
                quartiles[0.5],
                color=color,
                linewidth=1.5,
                marker="o",
                markersize=3.5,
                label=f"{rain_labels[column]}, {values.index.year.min()} to {values.index.year.max()}",
            )
            medians[column] = quartiles[0.5]
        ax.set_xticks(range(12), MONTH_LETTERS)
        ax.set_title(station_names[name], loc="left")
        _axes(ax, "Rainfall (mm per month)")
        ax.legend(loc="upper center", fontsize=7.5)
        both = overlap[name]
        anomalies = _anomalies(both)
        station_rows.append(
            {
                "Station": station_names[name],
                "Wettest month, SWIO median": calendar.month_abbr[medians["swio"].idxmax()],
                "Wettest month, observed median": calendar.month_abbr[medians["observed"].idxmax()],
                "Correlation of median cycles": round(medians["swio"].corr(medians["observed"]), 2),
                "Months overlapping": len(both),
                "Correlation of monthly anomalies": round(anomalies.swio.corr(anomalies.observed), 2),
            }
        )
    fig.suptitle("Rainfall: median and interquartile range across years, full records", x=0.01, ha="left", color=INK)
    fig.savefig(output / "swio-rainfall-spread.png")
    plt.close(fig)

    # Streamflow year by year: does each year's seasonal cycle disagree, or only the average?
    gauge_rows, yearly = [], {}
    for gauge, table in gauge_flows.items():
        full = _full_years(table)
        years = _hydrological_year(full.index)
        if years.nunique() < 3:
            continue
        cycle_correlation = full.groupby(years).apply(lambda year: year.swio.corr(year.observed))
        peaks = full.groupby(years).agg(lambda values: values.idxmax().month)
        totals = full.groupby(years).sum()
        anomalies = _anomalies(table)
        yearly[gauge] = cycle_correlation
        gauge_rows.append(
            {
                "Gauge": gauge,
                "Full years": len(totals),
                "Years SWIO peaks Jan to Apr": int(peaks.swio.between(1, 4).sum()),
                "Years observed peaks Jan to Apr": int(peaks.observed.between(1, 4).sum()),
                "Median yearly cycle correlation": round(cycle_correlation.median(), 2),
                "Years with positive cycle correlation": int((cycle_correlation > 0).sum()),
                "Correlation of monthly anomalies": round(anomalies.swio.corr(anomalies.observed), 2),
                "Correlation of annual totals": round(totals.swio.corr(totals.observed), 2),
            }
        )
    gauge_table = pd.DataFrame(gauge_rows)
    order = gauge_table.sort_values("Median yearly cycle correlation").Gauge.tolist()
    fig, ax = plt.subplots(figsize=(6.5, 0.3 * len(order) + 1.2), layout="constrained")
    ax.axvline(0, color=AXIS, linewidth=1)
    for row, gauge in enumerate(order):
        values = yearly[gauge]
        ax.scatter(
            values,
            np.full(len(values), row),
            s=16,
            color=SLOTS[0],
            alpha=0.6,
            edgecolors=SURFACE,
            linewidths=0.5,
            label="One hydrological year" if row == 0 else None,
        )
        ax.scatter(
            [values.median()], [row], s=40, marker="|", color=INK, linewidths=2, label="Median" if row == 0 else None
        )
    ax.set_yticks(range(len(order)), order)
    ax.set_xlim(-1, 1)
    ax.set_xlabel("Correlation of SWIO runoff with observed flow, 12 months of one year")
    ax.grid(axis="x", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ["top", "right"]:
        ax.spines[side].set_visible(False)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncols=2, fontsize=7.5)
    fig.suptitle("Streamflow: seasonal agreement year by year (HDB gauges)", x=0.01, ha="left", color=INK)
    fig.savefig(output / "swio-streamflow-year-by-year.png")
    plt.close(fig)

    return [
        "## Interannual variability",
        "",
        "Does the seasonal mismatch come from a few unusual years in a short overlap? Rainfall uses each "
        "full record: SWIO 1991 to 2024 and GHCN since the 1950s or 1960s. Medians and interquartile ranges "
        "are less affected by single extreme months than means. Anomalies subtract each series' own "
        "calendar-month mean over the overlap, so their correlation measures year-to-year agreement alone.",
        "",
        _markdown_table(pd.DataFrame(station_rows)),
        "",
        "![Rainfall time series](swio-rainfall-timeseries.png)",
        "",
        "![Rainfall spread across years](swio-rainfall-spread.png)",
        "",
        "Streamflow uses HDB records only, November 1999 to October 2010, in full hydrological years "
        "(November to October). Each year's 12-month cycle is correlated separately.",
        "",
        _markdown_table(gauge_table),
        "",
        "![Streamflow time series](swio-streamflow-timeseries.png)",
        "",
        "![Streamflow year by year](swio-streamflow-year-by-year.png)",
        "",
    ]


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
    station_rows, temperature_cycles, rain_cycles, station_rain = [], {}, {}, {}
    for station_id, station in stations.iterrows():
        obs = observed.loc[station_id]
        station_rain[station_id] = pd.concat(
            [swio_rain[station_id], obs.precipitation_mm.dropna()], axis=1, keys=["swio", "observed"]
        )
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
    gauge_rows, gauge_cycles, hdb_tables = [], {}, {}
    for station_id in usable.index:
        hdb_flows = hdb.loc[hdb.station_id.eq(station_id)].set_index("date").volume_m3
        hdb_table = pd.concat([gauge_runoff[station_id], hdb_flows], axis=1, keys=["swio", "observed"]).dropna()
        if len(hdb_table) >= 36:
            hdb_tables[station_id] = hdb_table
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
    # Pilot gauges first in the time series, then the longest HDB records.
    ordered = [g for g in gauge_ids if g in hdb_tables]
    ordered += sorted(set(hdb_tables) - set(ordered), key=lambda g: (-len(hdb_tables[g]), g))
    lines += interannual(
        output,
        station_rain,
        stations.station_name.to_dict(),
        {g: hdb_tables[g] for g in ordered},
        usable.delineated_catchment_area_km2.to_dict(),
    )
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
