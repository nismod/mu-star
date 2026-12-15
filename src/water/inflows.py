"""Island-wide monthly basin inflows, environmental flows and observed reservoir storage.

Inflows integrate SWIO runoff over each of the 25 river basins. SWIO validates
poorly against gauges: its seasonal cycle is reversed. It is used anyway as a
long, consistent series for evaluating the water resources model. See
docs/src/infrastructure-water.md ("SWIO diagnostics").
"""

import argparse
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import xarray as xr

from water.swio import monthly_volumes

VMF_FRACTIONS = {0.6: "low flow", 0.45: "intermediate flow", 0.3: "high flow"}


def vmf(runoff_m3):
    """Pastor et al. (2014) variable monthly flow targets in m³/day for each basin.

    A calendar month whose mean flow is at most 40% of the mean annual flow keeps
    60% of it; up to 80%, 45%; above, 30%.
    """
    days = pd.Series(runoff_m3.index.days_in_month, index=runoff_m3.index)
    month = runoff_m3.index.month
    monthly_rate = runoff_m3.groupby(month).sum().div(days.groupby(month).sum(), axis=0)
    annual_rate = runoff_m3.sum() / days.sum()
    fraction = np.select([monthly_rate <= 0.4 * annual_rate, monthly_rate <= 0.8 * annual_rate], [0.6, 0.45], 0.3)
    return monthly_rate * fraction


def basin_runoff(runoff, basins):
    """Monthly surface, subsurface and total runoff volume (m³) for each basin, in long format."""
    parts = {
        "surface_runoff_m3": monthly_volumes(runoff, basins, ["surface_runoff_mm"]),
        "subsurface_runoff_m3": monthly_volumes(runoff, basins, ["subsurface_runoff_mm"]),
    }
    table = pd.concat({name: frame.stack() for name, frame in parts.items()}, axis=1)
    table.index.names = ["date", "basin_id"]
    table["runoff_m3"] = table.surface_runoff_m3 + table.subsurface_runoff_m3
    return table.reset_index().sort_values(["basin_id", "date"], ignore_index=True)


def environmental_flow(runoff):
    """Pastor VMF targets by basin and calendar month, from complete calendar years of total runoff."""
    wide = runoff.pivot(index="date", columns="basin_id", values="runoff_m3")
    complete = wide.iloc[:, 0].groupby(wide.index.year).transform("size").eq(12).to_numpy()
    wide = wide.loc[complete]
    days = pd.Series(wide.index.days_in_month, index=wide.index)
    mean_flow = wide.groupby(wide.index.month).sum().div(days.groupby(wide.index.month).sum(), axis=0)
    target = vmf(wide)
    table = pd.concat(
        {"mean_flow_m3_per_day": mean_flow.stack(), "environmental_flow_m3_per_day": target.stack()}, axis=1
    )
    table.index.names = ["month", "basin_id"]
    table = table.reset_index()
    table["vmf_fraction"] = (table.environmental_flow_m3_per_day / table.mean_flow_m3_per_day).round(2)
    table["flow_regime"] = table.vmf_fraction.map(VMF_FRACTIONS)
    table["first_year"], table["last_year"] = wide.index.year.min(), wide.index.year.max()
    return table.sort_values(["basin_id", "month"], ignore_index=True)


def observed_storage(levels, reservoirs, basins):
    """Monthly mean, minimum and maximum storage (m³) for reservoirs with Digest level records.

    Digest names drop the register's " Dam" suffix to match. Basins come from the
    reservoir location, because the register's basin field is sometimes ambiguous.
    """
    located = gpd.sjoin(reservoirs.to_crs(basins.crs), basins[["basin_id", "geometry"]], how="left")
    located = located.drop_duplicates("name").set_index("name")
    table = levels.assign(name=levels.reservoir_name.str.removesuffix(" Dam"))
    missing = sorted(set(table.name) - set(located.index))
    if missing:
        raise ValueError(f"Reservoirs with levels but not in the register: {missing}.")
    table["basin_id"] = table.name.map(located.basin_id)
    table["reservoir_id"] = table.name.map(located["id"])
    for statistic in ["mean", "min", "max"]:
        table[f"{statistic}_storage_m3"] = table[f"{statistic}_level_pct"] / 100 * table.capacity_m3
    columns = ["date", "reservoir_id", "reservoir_name", "basin_id", "capacity_m3", "mean_storage_m3", "min_storage_m3"]
    columns += ["max_storage_m3", "mean_level_pct", "source"]
    return table[columns].sort_values(["reservoir_name", "date"], ignore_index=True)


def build(swio_runoff, basins_path, reservoirs_path, levels_path, output):
    output.mkdir(parents=True, exist_ok=True)
    basins = gpd.read_parquet(basins_path).set_index("basin_id")
    with xr.open_dataset(swio_runoff) as runoff_depth:
        runoff = basin_runoff(runoff_depth, basins)
    runoff.assign(source=swio_runoff.name).to_parquet(output / "basin-runoff-monthly.parquet")
    environmental_flow(runoff).assign(source="Pastor VMF from SWIO runoff").to_parquet(
        output / "basin-environmental-flow.parquet"
    )
    storage = observed_storage(pd.read_parquet(levels_path), gpd.read_parquet(reservoirs_path), basins.reset_index())
    storage.to_parquet(output / "reservoir-storage-observed-monthly.parquet")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("swio_runoff", type=Path)
    parser.add_argument("basins", type=Path)
    parser.add_argument("reservoirs", type=Path)
    parser.add_argument("reservoir_levels", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.swio_runoff, args.basins, args.reservoirs, args.reservoir_levels, args.output)


if __name__ == "__main__":
    main()
