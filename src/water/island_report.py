"""Figures and a Markdown summary of the island water supply model results.

Writes a system diagram and, for the baseline run, the monthly variables at each
location: reservoir storage against observed levels, treatment plant and transfer
flows against capacity, supply to each zone by source, and basin outlet flows
against environmental flow targets; then the outage ranking.
"""

import argparse
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from pyproj import Transformer

from water.diagnostics import AXIS, GRID, INK, INK_SECONDARY, SLOTS, SURFACE, _axes, _markdown_table, plt

MILLION = 1e6
# Label placement in the system diagram, in points from the marker, where the default collides.
LABEL_OFFSETS = {
    "bagatelle_dam": (-8, -18, "right"),
    "midlands_dam": (10, -16, "left"),
    "mare_aux_vacoas": (10, -14, "left"),
    "mare_longue": (-8, -14, "right"),
    "la_nicoliere_reservoir": (-8, -16, "right"),
    "lower_maw": (-8, 8, "right"),
    "upper_maw": (-8, 8, "right"),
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
    for name, transfer in network["transfers"].items():
        start, end = xy(reservoirs[transfer["from"]]["position"]), xy(reservoirs[transfer["to"]]["position"])
        link(start, end, color=INK, linewidth=2.2, connectionstyle="arc3,rad=-0.25")
        ax.annotate(
            "La Nicoliere feeder canal",
            ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2),
            xytext=(8, 0),
            textcoords="offset points",
            ha="left",
            fontsize=7.5,
            color=INK,
        )

    def points(items, color, marker, size, label, text_offset):
        xs, ys = zip(*(xy(item["position"]) for item in items.values()))
        ax.scatter(
            xs, ys, s=size, color=color, marker=marker, edgecolors=SURFACE, linewidths=1.2, zorder=3, label=label
        )
        for (name, item), x, y in zip(items.items(), xs, ys):
            text = item.get("label") or item.get("register_name", name)
            dx, dy, ha = LABEL_OFFSETS.get(name, (*text_offset, "left"))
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
        dx, dy, ha = LABEL_OFFSETS.get(name, (-8, 6, "right"))
        ax.annotate(
            f"{dam['register_name']}\n{dam['max_volume_m3'] / MILLION:.1f} Mm³",
            (x, y),
            xytext=(dx, dy),
            textcoords="offset points",
            ha=ha,
            fontsize=7.5,
            color=INK,
            zorder=4,
        )
    for item in plants.values():
        item["label"] = f"{item['register_name'].removesuffix(' WTP')} WTP\n{item['max_flow_m3d'] / 1000:.0f}k m³/day"
    points(plants, SLOTS[1], "s", 55, "Treatment plant (capacity)", (7, -12))
    points(zones, SLOTS[2], "D", 70, "Supply zone", (8, 4))
    for style, text in [
        ({"color": INK_SECONDARY, "linewidth": 1.2}, "Intake or supply"),
        ({"color": AXIS, "linewidth": 0.7, "linestyle": (0, (2, 2))}, "Unlisted intakes from basin rivers"),
        ({"color": INK, "linewidth": 2.2}, "Transfer"),
    ]:
        ax.plot([], [], label=text, **style)
    ax.legend(loc="lower left", fontsize=8)
    ax.set_axis_off()
    ax.set_title(
        "Island water supply model: 25 basins (letters), 6 reservoirs, 7 plants, 6 zones", loc="left", color=INK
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
        ax.set_title(f"{dam['register_name']} ({capacity / MILLION:.1f} Mm³, basin {dam['basin']})", loc="left")
        _axes(ax, "Storage (% of capacity)" if ax in axes[::3] else None)
        _dates(ax)
        rows.append(
            {
                "Reservoir": dam["register_name"],
                "Basin": dam["basin"],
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
    links = {f"plant_{n}_m3": (p["register_name"], p["max_flow_m3d"]) for n, p in network["plants"].items()}
    links |= {
        f"transfer_{n}_m3": ("La Nicoliere feeder (transfer)", t["max_flow_m3d"])
        for n, t in network["transfers"].items()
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
    names = {n: p["register_name"] for n, p in network["plants"].items()}
    names |= {n: r["register_name"] for n, r in network["reservoirs"].items()}
    names |= {n: "La Nicoliere feeder" for n in network["transfers"]}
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
    summary = table.iloc[::-1][["Asset", "outage_month_additional_unserved_m3", "additional_unserved_m3", *zones]]
    summary = summary.rename(
        columns={
            "outage_month_additional_unserved_m3": "Outage month (Mm³)",
            "additional_unserved_m3": "Whole period (Mm³)",
            **{k: f"{v} (Mm³)" for k, v in zones.items()},
        }
    )
    numeric = summary.columns[1:]
    summary[numeric] = (summary[numeric] / MILLION).round(2) + 0.0  # no "-0.0"
    return summary


def report(inputs, outputs, basins_path, output):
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
        f"{int((baseline.unserved_m3 > 1).sum())} of {len(baseline)} months.",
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
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report(args.inputs, args.outputs, args.basins, args.output)


if __name__ == "__main__":
    main()
