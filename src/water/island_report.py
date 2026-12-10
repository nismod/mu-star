"""Figures and a Markdown summary of the island water supply model results.

Writes a system diagram and, for the baseline run, the monthly variables at each
location: reservoir storage against observed levels, treatment plant and transfer
flows against capacity, supply to each zone by source, and basin outlet flows
against environmental flow targets; then the outage ranking.
"""

import argparse
import calendar
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from pyproj import Transformer

from water.diagnostics import AXIS, GRID, INK, INK_SECONDARY, SLOTS, SURFACE, _axes, _markdown_table, plt

MILLION = 1e6


def _name(item, default=""):
    return item.get("name") or item.get("label") or default


# Label placement in the system diagram, in points from the marker, where the default collides.
# Keyed by asset name or zone label.
LABEL_OFFSETS = {
    "Bagatelle": (-8, -18, "right"),
    "Midlands": (10, -16, "left"),
    "Mare aux Vacoas": (10, -14, "left"),
    "Mare Longue": (-8, -14, "right"),
    "La Ferme": (-8, 6, "right"),
    "La Nicoliere": (-8, -16, "right"),
    "Lower Plaines Wilhems": (-8, 8, "right"),
    "Upper Plaines Wilhems": (-8, -16, "right"),
    "La Flora WTP": (-8, -14, "right"),
    "Riviere du Poste WTP": (8, 4, "left"),
}


def _title(fig, text):
    fig.suptitle(text, x=0.01, ha="left", color=INK)


def _grid(count, columns, width=3.2, height=2.1):
    rows = int(np.ceil(count / columns))
    fig, axes = plt.subplots(
        rows, columns, figsize=(width * columns, height * rows + 0.6), sharex=True, layout="constrained"
    )
    axes = np.atleast_1d(axes).ravel()
    for ax in axes[count:]:
        ax.set_visible(False)
    return fig, axes[:count]


def _dates(ax):
    ax.xaxis.set_major_locator(plt.matplotlib.dates.YearLocator())
    ax.xaxis.set_major_formatter(plt.matplotlib.dates.DateFormatter("%Y"))


def system_diagram(network, basins, output):
    """Map of basins, reservoirs, plants and zones, with the links between them."""
    to_map = Transformer.from_crs(4326, basins.crs, always_xy=True)

    def xy(position):
        return to_map.transform(*position)

    centroids = {b: (p.x, p.y) for b, p in basins.representative_point().items()}
    fig, ax = plt.subplots(figsize=(9, 10), layout="constrained")
    basins.plot(ax=ax, color="#f4f4f4", edgecolor=AXIS, linewidth=0.6)
    for basin, (x, y) in centroids.items():
        ax.annotate(basin, (x, y), ha="center", va="center", fontsize=8, color=INK_SECONDARY)

    def link(start, end, **style):
        ax.annotate("", end, xytext=start, arrowprops={"arrowstyle": "-|>", "shrinkA": 6, "shrinkB": 7, **style})

    reservoirs, plants, zones = network["reservoirs"], network["plants"], network["zones"]
    for zone, basins_used in network["unlisted_intakes"].items():
        for basin in basins_used:
            link(centroids[basin], xy(zones[zone]["position"]), color=AXIS, linewidth=0.7, linestyle=(0, (2, 2)))
    for name, plant in plants.items():
        for intake in plant["intakes"]:
            start = xy(reservoirs[intake]["position"]) if intake in reservoirs else centroids[intake[-1]]
            link(start, xy(plant["position"]), color=INK_SECONDARY, linewidth=1.2)
        for zone in plant["zones"]:
            link(xy(plant["position"]), xy(zones[zone]["position"]), color=INK_SECONDARY, linewidth=1.2)
    for settings in network.get("non_potable_demands", {}).values():
        if settings["kind"] == "reservoir":
            start = xy(reservoirs[settings["sources"][0]]["position"])
            link(start, xy(zones[settings["zone"]]["position"]), color=INK, linewidth=1.0, linestyle=(0, (5, 2, 1, 2)))
    for name, transfer in network["transfers"].items():
        start, end = xy(reservoirs[transfer["from"]]["position"]), xy(reservoirs[transfer["to"]]["position"])
        link(start, end, color=INK, linewidth=2.2, connectionstyle="arc3,rad=-0.25")
        # Midpoint of the arc3 curve (rad -0.25), so the label sits beside the line.
        dx, dy = end[0] - start[0], end[1] - start[1]
        ax.annotate(
            transfer["name"],
            ((start[0] + end[0]) / 2 - 0.125 * dy, (start[1] + end[1]) / 2 + 0.125 * dx),
            xytext=(-8, 0),
            textcoords="offset points",
            ha="right",
            fontsize=7.5,
            color=INK,
        )

    def points(items, color, marker, size, label, text_offset):
        xs, ys = zip(*(xy(item["position"]) for item in items.values()))
        ax.scatter(
            xs, ys, s=size, color=color, marker=marker, edgecolors=SURFACE, linewidths=1.2, zorder=3, label=label
        )
        for (name, item), x, y in zip(items.items(), xs, ys):
            text = item.get("diagram_label") or _name(item, name)
            dx, dy, ha = LABEL_OFFSETS.get(_name(item, name), (*text_offset, "left"))
            ax.annotate(
                text, (x, y), xytext=(dx, dy), textcoords="offset points", ha=ha, fontsize=7.5, color=INK, zorder=4
            )

    sizes = {n: 30 + r["max_volume_m3"] / MILLION * 6 for n, r in reservoirs.items()}
    xs, ys = zip(*(xy(r["position"]) for r in reservoirs.values()))
    ax.scatter(
        xs,
        ys,
        s=list(sizes.values()),
        color=SLOTS[0],
        edgecolors=SURFACE,
        linewidths=1.2,
        zorder=3,
        label="Reservoir (size: capacity)",
    )
    for (name, dam), x, y in zip(reservoirs.items(), xs, ys):
        dx, dy, ha = LABEL_OFFSETS.get(dam["name"], (-8, 6, "right"))
        ax.annotate(
            f"{dam['name']}\n{dam['max_volume_m3'] / MILLION:.1f} Mm³",
            (x, y),
            xytext=(dx, dy),
            textcoords="offset points",
            ha=ha,
            fontsize=7.5,
            color=INK,
            zorder=4,
        )
    for item in plants.values():
        item["diagram_label"] = f"{_name(item).removesuffix(' WTP')} WTP\n{item['max_flow_m3d'] / 1000:.0f}k m³/day"
    points(plants, SLOTS[1], "s", 55, "Treatment plant (capacity)", (7, -12))
    points(zones, SLOTS[2], "D", 70, "Supply zone", (8, 4))
    for style, text in [
        ({"color": INK_SECONDARY, "linewidth": 1.2}, "Intake or supply"),
        ({"color": AXIS, "linewidth": 0.7, "linestyle": (0, (2, 2))}, "Unlisted intakes from basin rivers"),
        ({"color": INK, "linewidth": 2.2}, "Transfer"),
        ({"color": INK, "linewidth": 1.0, "linestyle": (0, (5, 2, 1, 2))}, "Non-potable supply from a reservoir"),
    ]:
        ax.plot([], [], label=text, **style)
    ax.legend(loc="lower left", fontsize=8)
    ax.set_axis_off()
    ax.set_title(
        f"Island water supply model: {len(network['basins'])} basins (letters), {len(reservoirs)} reservoirs, "
        f"{len(plants)} plants, {len(zones)} zones\nEvery zone also takes non-potable water from its basins' rivers",
        loc="left",
        color=INK,
        fontsize=9,
    )
    fig.savefig(output / "system-diagram.png")
    plt.close(fig)


def reservoir_storage(network, baseline, observed, output):
    names = list(network["reservoirs"])
    fig, axes = _grid(len(names), 3)
    reserve = network["reservoir_reserve_fraction"] * 100
    rows = []
    for ax, name in zip(axes, names):
        dam = network["reservoirs"][name]
        capacity = dam["max_volume_m3"]
        modelled = baseline[f"storage_{name}_m3"] / capacity * 100
        seen = observed[name].loc[modelled.index] / capacity * 100
        ax.axhline(reserve, color=AXIS, linewidth=1, linestyle=(0, (3, 2)))
        ax.plot(seen.index, seen, color=SLOTS[1], linewidth=1.5, label="Observed monthly mean")
        ax.plot(modelled.index, modelled, color=SLOTS[0], linewidth=1.5, label="Modelled, month end")
        ax.set_ylim(0, 105)
        ax.set_title(f"{dam['name']} ({capacity / MILLION:.1f} Mm³, basin {dam['basin']})", loc="left")
        _axes(ax, "Storage (% of capacity)" if ax in axes[::3] else None)
        _dates(ax)
        rows.append(
            {
                "Reservoir": dam["name"],
                "Basin": dam["basin"],
                "Local catchment, DEM (km²)": round(dam["local_area_km2"], 1),
                "Local catchment, WRU (km²)": dam["published_local_area_km2"],
                "Effective catchment (km²)": round(dam["effective_area_km2"], 1),
                "Modelled mean (%)": round(modelled.mean()),
                "Observed mean (%)": round(seen.mean()),
                "Modelled minimum (%)": round(modelled.min()),
                "Observed minimum (%)": round(seen.min()),
                "Monthly correlation": round(modelled.corr(seen), 2),
            }
        )
    axes[0].annotate(
        "Reserve",
        (axes[0].get_xlim()[0], reserve),
        xytext=(2, 3),
        textcoords="offset points",
        fontsize=7.5,
        color=INK_SECONDARY,
    )
    axes[0].legend(loc="lower left", fontsize=7.5)
    _title(fig, "Reservoir storage, baseline")
    fig.savefig(output / "reservoir-storage.png")
    plt.close(fig)
    return pd.DataFrame(rows)


def plant_flows(network, baseline, output):
    links = {f"plant_{n}_m3": (_name(p, n), p["max_flow_m3d"]) for n, p in network["plants"].items()}
    links |= {
        f"transfer_{n}_m3": (f"{t['name']} (transfer)", t["max_flow_m3d"]) for n, t in network["transfers"].items()
    }
    fig, axes = _grid(len(links), 4, width=3.0)
    days = baseline.index.days_in_month
    rows = []
    for ax, (column, (label, capacity)) in zip(axes, links.items()):
        rate = baseline[column] / days / 1000
        ax.axhline(capacity / 1000, color=AXIS, linewidth=1, linestyle=(0, (3, 2)))
        ax.plot(rate.index, rate, color=SLOTS[0], linewidth=1.5)
        ax.set_ylim(0, capacity / 1000 * 1.1)
        ax.set_title(label, loc="left")
        _axes(ax, "Thousand m³/day" if ax in axes[::4] else None)
        _dates(ax)
        rows.append(
            {
                "Plant or transfer": label,
                "Capacity (thousand m³/day)": round(capacity / 1000),
                "Mean flow (thousand m³/day)": round(rate.mean(), 1),
                "Mean use of capacity (%)": round(rate.mean() / capacity * 1e5),
                "Months at capacity": int((rate >= capacity / 1000 * 0.999).sum()),
            }
        )
    axes[0].annotate(
        "Capacity",
        (axes[0].get_xlim()[0], axes[0].get_ylim()[1] / 1.1),
        xytext=(2, 3),
        textcoords="offset points",
        fontsize=7.5,
        color=INK_SECONDARY,
    )
    _title(fig, "Treatment plant and transfer flows, baseline")
    fig.savefig(output / "plant-flows.png")
    plt.close(fig)
    return pd.DataFrame(rows)


def zone_supply(network, baseline, output):
    zones = network["zones"]
    fig, axes = _grid(len(zones), 3, height=2.3)
    rows = []
    for ax, (zone, settings) in zip(axes, zones.items()):
        named = baseline[[c for c in baseline if c.startswith("supply_") and c.endswith(f"_{zone}_m3")]].sum(axis=1)
        sources = (
            pd.DataFrame(
                {
                    "Boreholes": baseline[f"borehole_{zone}_m3"],
                    "Named treatment plants": named,
                    "Unlisted surface intakes": baseline[f"unlisted_{zone}_m3"],
                }
            )
            / MILLION
        )
        demand = baseline[f"demand_{zone}_m3"] / MILLION
        ax.stackplot(
            sources.index, sources.T.to_numpy(), colors=SLOTS, labels=sources.columns, edgecolor=SURFACE, linewidth=0.5
        )
        ax.plot(demand.index, demand, color=INK, linewidth=1.2, label="Demand (Digest production)")
        ax.set_title(settings["label"], loc="left")
        _axes(ax, "Mm³ per month" if ax in axes[::3] else None)
        _dates(ax)
        unserved = baseline[f"unserved_{zone}_m3"]
        rows.append(
            {
                "Zone": settings["label"],
                "Demand (Mm³/yr)": round(demand.mean() * 12, 1),
                "Boreholes (%)": round(sources["Boreholes"].sum() / demand.sum() * 100),
                "Named plants (%)": round(sources["Named treatment plants"].sum() / demand.sum() * 100),
                "Unlisted intakes (%)": round(sources["Unlisted surface intakes"].sum() / demand.sum() * 100),
                "Unserved (%)": round(unserved.sum() / baseline[f"demand_{zone}_m3"].sum() * 100, 1),
                "Months with unserved demand": int((unserved > 1).sum()),
            }
        )
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=4, fontsize=8)
    _title(fig, "Supply to each zone by source, baseline (gap below the demand line is unserved)")
    fig.savefig(output / "zone-supply.png")
    plt.close(fig)
    return pd.DataFrame(rows)


def river_outlets(network, baseline, output):
    basins = list(network["basins"])
    fig, axes = _grid(len(basins), 5, width=2.6, height=1.7)
    rows = []
    for ax, basin in zip(axes, basins):
        runoff = baseline[f"runoff_{basin}_m3"] / MILLION
        outflow = baseline[f"outflow_{basin}_m3"] / MILLION
        target = baseline[f"vmf_target_{basin}_m3"] / MILLION
        ax.plot(runoff.index, runoff, color=AXIS, linewidth=1, label="Natural runoff")
        ax.plot(outflow.index, outflow, color=SLOTS[0], linewidth=1.2, label="Outflow to sea")
        ax.plot(target.index, target, color=SLOTS[1], linewidth=1.2, label="Environmental flow target")
        ax.set_title(f"Basin {basin}", loc="left", fontsize=9)
        _axes(ax, "Mm³/month" if ax in axes[::5] else None)
        _dates(ax)
        ax.tick_params(labelsize=7)
        shortfall = (target - outflow).clip(lower=0)
        rows.append(
            {
                "Basin": basin,
                "Runoff (Mm³/yr)": round(runoff.mean() * 12, 1),
                "Abstracted or stored (%)": round((1 - outflow.sum() / runoff.sum()) * 100, 1),
                "Months below target": int((shortfall > 1e-6).sum()),
            }
        )
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=3, fontsize=8)
    _title(fig, "Basin outlet flows, baseline")
    fig.savefig(output / "river-outlets.png")
    plt.close(fig)
    return pd.DataFrame(rows)


def outage_ranking(network, outages, output):
    names = {n: _name(p, n) for n, p in network["plants"].items()}
    names |= {n: r["name"] for n, r in network["reservoirs"].items()}
    names |= {n: t["name"] for n, t in network["transfers"].items()}
    table = outages.loc[outages.scenario.ne("baseline")].copy()
    table["Asset"] = table.scenario.map(names)
    table = table.sort_values("outage_month_additional_unserved_m3")
    kinds = {"plants": "Treatment plant", "reservoirs": "Reservoir", "transfers": "Transfer"}
    colors = {"plants": SLOTS[1], "reservoirs": SLOTS[0], "transfers": SLOTS[2]}
    fig, ax = plt.subplots(figsize=(7, 0.32 * len(table) + 1.3), layout="constrained")
    values = table.outage_month_additional_unserved_m3 / MILLION
    ax.barh(table.Asset, values, color=table.asset_type.map(colors), height=0.6)
    for y, value in enumerate(values):
        ax.annotate(
            f"{value:.2f}",
            (value, y),
            xytext=(4, 0),
            textcoords="offset points",
            va="center",
            fontsize=7.5,
            color=INK_SECONDARY,
        )
    handles = [plt.matplotlib.patches.Patch(color=colors[kind], label=label) for kind, label in kinds.items()]
    ax.legend(handles=handles, loc="lower right", fontsize=8)
    ax.set_xlabel(f"Additional unserved demand in {pd.Timestamp(table.outage_month.iloc[0]):%B %Y} (Mm³)")
    ax.grid(axis="x", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ["top", "right"]:
        ax.spines[side].set_visible(False)
    ax.set_title("One-month outage of each asset", loc="left")
    fig.savefig(output / "outages.png")
    plt.close(fig)
    zones = {f"additional_unserved_{z}_m3": s["label"] for z, s in network["zones"].items()}
    columns = ["Asset", "outage_month_additional_unserved_m3", "additional_unserved_m3"]
    summary = table.iloc[::-1][[*columns, "additional_non_potable_unserved_m3", *zones]]
    summary = summary.rename(
        columns={
            "outage_month_additional_unserved_m3": "Outage month (Mm³)",
            "additional_unserved_m3": "Whole period (Mm³)",
            "additional_non_potable_unserved_m3": "Non-potable, whole period (Mm³)",
            **{k: f"{v} (Mm³)" for k, v in zones.items()},
        }
    )
    numeric = summary.columns[1:]
    summary[numeric] = (summary[numeric] / MILLION).round(2) + 0.0  # no "-0.0"
    return summary


def non_potable_supply(network, baseline, output):
    """Non-potable demand and supply by zone, from rivers and from reservoirs."""
    demands = network["non_potable_demands"]
    zones = network["zones"]
    fig, axes = _grid(len(zones), 3, height=2.3)
    rows = []
    for ax, (zone, settings) in zip(axes, zones.items()):
        keys = [k for k, d in demands.items() if d["zone"] == zone]
        supplied = {
            "From reservoirs": sum(
                (baseline[f"np_delivered_{k}_m3"] for k in keys if demands[k]["kind"] == "reservoir"),
                pd.Series(0.0, index=baseline.index),
            ),
            "From rivers": sum(
                (baseline[f"np_delivered_{k}_m3"] for k in keys if demands[k]["kind"] == "rivers"),
                pd.Series(0.0, index=baseline.index),
            ),
        }
        sources = pd.DataFrame(supplied) / MILLION
        demand = sum(baseline[f"np_demand_{k}_m3"] for k in keys) / MILLION
        ax.stackplot(
            sources.index,
            sources.T.to_numpy(),
            colors=SLOTS[:2],
            labels=sources.columns,
            edgecolor=SURFACE,
            linewidth=0.5,
        )
        ax.plot(demand.index, demand, color=INK, linewidth=1.2, label="Demand (Digest Table 33 share)")
        ax.set_title(settings["label"], loc="left")
        _axes(ax, "Mm³ per month" if ax in axes[::3] else None)
        _dates(ax)
        rows.append(
            {
                "Zone": settings["label"],
                "Demand (Mm³/yr)": round(demand.mean() * 12, 1),
                "From reservoirs (%)": round(sources["From reservoirs"].sum() / demand.sum() * 100),
                "From rivers (%)": round(sources["From rivers"].sum() / demand.sum() * 100),
                "Unserved (%)": round((1 - sources.sum().sum() / demand.sum()) * 100, 1),
            }
        )
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=3, fontsize=8)
    _title(fig, "Non-potable (agricultural and industrial) supply by zone, baseline")
    fig.savefig(output / "non-potable-supply.png")
    plt.close(fig)
    return pd.DataFrame(rows)


def digest_comparison(network, baseline, water_use, output):
    """Annual surface and groundwater use by source, model against Digest Table 33, for full years."""
    reservoirs = network["reservoirs"]
    from_reservoirs = [p for p, v in network["plants"].items() if all(i in reservoirs for i in v["intakes"])]
    from_rivers = [p for p in network["plants"] if p not in from_reservoirs]
    demands = network["non_potable_demands"]
    full = baseline.loc[baseline.iloc[:, 0].groupby(baseline.index.year).transform("size").eq(12).to_numpy()]
    by_year = full.groupby(full.index.year)

    def total(columns):
        return by_year[columns].sum().sum(axis=1) / MILLION

    model = pd.DataFrame(
        {
            ("Potable", "Reservoirs"): total([f"plant_{p}_m3" for p in from_reservoirs]),
            ("Potable", "River offtakes"): total(
                [f"plant_{p}_m3" for p in from_rivers] + [f"unlisted_{z}_m3" for z in network["zones"]]
            ),
            ("Potable", "Groundwater"): total([f"borehole_{z}_m3" for z in network["zones"]]),
            ("Non-potable", "Reservoirs"): total(
                [f"np_delivered_{k}_m3" for k, d in demands.items() if d["kind"] == "reservoir"]
            ),
            ("Non-potable", "River offtakes"): total(
                [f"np_delivered_{k}_m3" for k, d in demands.items() if d["kind"] == "rivers"]
            ),
        }
    )
    use = water_use.loc[water_use.year.isin(model.index)]
    labels = {"reservoirs": "Reservoirs", "river_offtakes": "River offtakes", "groundwater": "Groundwater"}
    groups = {"Potable": ["domestic_industrial_tourism"], "Non-potable": network["non_potable"]["uses"]}
    digest = pd.DataFrame(
        {
            (group, labels[source]): use.loc[use.use.isin(uses) & use.source.eq(source)]
            .groupby("year")
            .volume_mm3.sum()
            for group, uses in groups.items()
            for source in labels
            if (group, labels[source]) in model.columns
        }
    )[model.columns]
    fig, ax = plt.subplots(figsize=(8, 3.6), layout="constrained")
    positions = np.arange(len(model.columns))
    for offset, (label, table, color) in enumerate(
        [("Water Statistics Digest, Table 33", digest, SLOTS[1]), ("Model, baseline", model, SLOTS[0])]
    ):
        means = table.mean()
        ax.bar(positions + (offset - 0.5) * 0.38, means, width=0.36, color=color, label=label)
        for x, value in zip(positions + (offset - 0.5) * 0.38, means):
            ax.annotate(
                f"{value:.0f}",
                (x, value),
                xytext=(0, 2),
                textcoords="offset points",
                ha="center",
                fontsize=7.5,
                color=INK_SECONDARY,
            )
    ax.set_xticks(positions, [f"{group}\n{source}" for group, source in model.columns])
    _axes(ax, "Mm³ per year")
    ax.legend(loc="upper left", fontsize=8)
    years = f"{model.index.min()} to {model.index.max()}"
    ax.set_title(f"Annual surface and groundwater use by source, mean {years}", loc="left")
    fig.savefig(output / "digest-comparison.png")
    plt.close(fig)
    rows = []
    for group, source in model.columns:
        rows.append(
            {
                "Use": group,
                "Source": source,
                "Digest (Mm³/yr)": round(digest[(group, source)].mean()),
                "Model (Mm³/yr)": round(model[(group, source)].mean()),
                "Difference (%)": round((model[(group, source)].mean() / digest[(group, source)].mean() - 1) * 100),
            }
        )
    return pd.DataFrame(rows), years


def capacity_table(network, baseline):
    rows = [
        {
            "Plant": _name(p, n),
            "Capacity (thousand m³/day)": round(p["max_flow_m3d"] / 1000),
            "Proposed (thousand m³/day)": (
                round(p["proposed_capacity_m3_per_day"] / 1000) if p.get("proposed_capacity_m3_per_day") else ""
            ),
            "Capacity source": p.get("capacity_source") or "",
        }
        for n, p in network["plants"].items()
    ]
    unlisted = sum(baseline[f"unlisted_{z}_m3"] for z in network["zones"]) / baseline.index.days_in_month
    return pd.DataFrame(rows), unlisted.mean(), unlisted.max()


def transfer_validation(network, baseline, gauges, flows, output):
    """Modelled transfer flow against Hydrology Data Book canal gauges in each transfer's river basins.

    The records (about 1999 to 2010) do not overlap the model period, so the
    comparison is of mean annual volume and the mean seasonal cycle.
    """
    canals = set(gauges.loc[gauges.notes.eq("canal"), "station_id"])
    rows, series = [], []
    for name, transfer in network["transfers"].items():
        records = flows.loc[flows.station_id.isin(canals) & flows.basin_id.isin(transfer["river_intakes"])]
        modelled = baseline[f"transfer_{name}_m3"] / (baseline.index.days_in_month * 86400)
        modelled_cycle = modelled.groupby(modelled.index.month).mean()
        years = f"{modelled.index.year.min()}-{modelled.index.year.max()}"
        series.append((f"{transfer['name']}, model {years}", modelled_cycle))
        for station, record in records.groupby("station_id"):
            flow = record.set_index("date").mean_flow_m3_per_s
            cycle = flow.groupby(flow.index.month).mean()
            gauge = f"{station} {record.station_name.iloc[0]}"
            series.append((f"{gauge}, {flow.index.year.min()}-{flow.index.year.max()}", cycle))
            rows.append(
                {
                    "Transfer": transfer["name"],
                    "Gauge": gauge,
                    "Record": f"{flow.index.min():%b %Y} to {flow.index.max():%b %Y} ({len(flow)} months)",
                    "Observed (Mm³/yr)": round(flow.mean() * 365.25 * 86400 / MILLION, 1),
                    "Modelled (Mm³/yr)": round(modelled.mean() * 365.25 * 86400 / MILLION, 1),
                    "Seasonal cycle correlation": round(cycle.corr(modelled_cycle), 2),
                }
            )
    if not rows:
        return pd.DataFrame()
    fig, ax = plt.subplots(figsize=(7, 3.4), layout="constrained")
    for (label, cycle), color in zip(series, SLOTS):
        ax.plot(cycle.index, cycle, color=color, linewidth=2, marker="o", markersize=4, label=label)
    ax.set_xticks(range(1, 13), [calendar.month_abbr[m] for m in range(1, 13)])
    ax.set_ylim(bottom=0)
    _axes(ax, "Mean flow (m³/s)")
    ax.legend(loc="lower left", fontsize=8)
    ax.set_title("Transfer flow by calendar month: model against canal gauges", loc="left")
    fig.savefig(output / "transfer-validation.png")
    plt.close(fig)
    return pd.DataFrame(rows)


def report(inputs, outputs, basins_path, water_use_path, gauges_path, flows_path, output):
    output.mkdir(parents=True, exist_ok=True)
    network = json.loads((inputs / "network.json").read_text())
    baseline = pd.read_parquet(outputs / "baseline" / "monthly.parquet")
    observed = pd.read_parquet(inputs / "storage-observed.parquet")
    outages = pd.read_csv(outputs / "outages.csv")
    basins = gpd.read_parquet(basins_path).set_index("basin_id")

    system_diagram(network, basins, output)
    storage = reservoir_storage(network, baseline, observed, output)
    plants = plant_flows(network, baseline, output)
    zones = zone_supply(network, baseline, output)
    rivers = river_outlets(network, baseline, output)
    ranking = outage_ranking(network, outages, output)
    non_potable = non_potable_supply(network, baseline, output)
    comparison, comparison_years = digest_comparison(network, baseline, pd.read_parquet(water_use_path), output)
    capacities, unlisted_mean, unlisted_max = capacity_table(network, baseline)
    transfers = transfer_validation(
        network, baseline, gpd.read_parquet(gauges_path), pd.read_parquet(flows_path), output
    )
    unlisted_cap = sum(network.get("unlisted_capacity_m3d", {}).values())
    non_potable_demand = sum(baseline[f"np_demand_{k}_m3"].sum() for k in network["non_potable_demands"])
    period = f"{baseline.index[0]:%B %Y} to {baseline.index[-1]:%B %Y}"
    demand = sum(baseline[f"demand_{z}_m3"].sum() for z in network["zones"])
    lines = [
        "# Island water supply model",
        "",
        "Generated by `snakemake -c1 water_island`. Regenerate rather than edit. Modelling decisions for "
        "review are in `docs/src/water/island-model-decisions.md`.",
        "",
        f"Monthly allocation, {period}, with SWIO runoff as inflow. SWIO's seasonal cycle is reversed "
        "against observations, so results test the model rather than estimate when water is short.",
        f"In the baseline, {baseline.unserved_m3.sum() / demand * 100:.1f}% of demand is unserved, in "
        f"{int((baseline.unserved_m3 > 1).sum())} of {len(baseline)} months. Of non-potable demand, "
        f"{baseline.np_unserved_m3.sum() / non_potable_demand * 100:.0f}% is unserved.",
        "",
        "![System diagram](system-diagram.png)",
        "",
        "## Supply zones",
        "",
        _markdown_table(zones),
        "",
        "![Zone supply](zone-supply.png)",
        "",
        "## Reservoirs",
        "",
        _markdown_table(storage),
        "",
        "![Reservoir storage](reservoir-storage.png)",
        "",
        "## Treatment plants and transfers",
        "",
        _markdown_table(plants),
        "",
        "![Plant flows](plant-flows.png)",
        "",
        "Capacities used, with their sources. CWA reports 468,400 m³/day of installed treatment capacity in "
        "2020-21, including about 40 mobile pressure filtration plants on rivers. The unlisted surface intakes "
        f"(decisions D6 and D17) stand in for these, capped at {unlisted_cap / 1000:.0f} thousand m³/day: they "
        f"supply {unlisted_mean / 1000:.0f} thousand m³/day on average and {unlisted_max / 1000:.0f} thousand at most.",
        "",
        _markdown_table(capacities),
        "",
        "### Transfers against canal gauges",
        "",
        "Hydrology Data Book gauges noted as canals, in each transfer's river basins. The records end around "
        "2010, so only annual volume and the seasonal cycle are compared.",
        "",
        _markdown_table(transfers) if len(transfers) else "No canal gauge records.",
        "",
        *(["![Transfer validation](transfer-validation.png)", ""] if len(transfers) else []),
        "## Non-potable supply",
        "",
        _markdown_table(non_potable),
        "",
        "![Non-potable supply](non-potable-supply.png)",
        "",
        "## Comparison with the Water Statistics Digest",
        "",
        f"Annual volumes by source, mean of the full model years {comparison_years}. Potable groundwater is "
        "set from the Digest's recorded borehole production, so it matches by construction.",
        "",
        _markdown_table(comparison),
        "",
        "![Digest comparison](digest-comparison.png)",
        "",
        "## Basin outlets",
        "",
        _markdown_table(rivers),
        "",
        "![River outlets](river-outlets.png)",
        "",
        "## Outages",
        "",
        "Each asset is out of service for one month, the month of lowest runoff over the supplying basins. "
        "An isolated reservoir keeps its contents. Whole-period totals include later effects on storage.",
        "",
        _markdown_table(ranking),
        "",
        "![Outages](outages.png)",
        "",
    ]
    (output / "island-water.md").write_text("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("inputs", type=Path)
    parser.add_argument("outputs", type=Path)
    parser.add_argument("basins", type=Path)
    parser.add_argument("water_use", type=Path, help="Water use by source (Digest Table 33)")
    parser.add_argument("gauges", type=Path, help="Hydrology Data Book gauges")
    parser.add_argument("flows", type=Path, help="Hydrology Data Book monthly flows")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report(args.inputs, args.outputs, args.basins, args.water_use, args.gauges, args.flows, args.output)


if __name__ == "__main__":
    main()
