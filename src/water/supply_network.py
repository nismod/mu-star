"""Validate the curated water supply network and derive which basins each supply zone covers.

The curated tables (one CSV each, see the snapshot folder's README) say which
zones exist, what feeds each treatment plant, which zones each plant serves,
transfers between reservoirs and which reservoirs supply non-potable demand.
They refer to assets by register id. Zone coverage is not curated: each basin is
shared between zones in proportion to the length of each zone's pipe network
inside it. The pipes are read only for this and are not written out.
"""

import argparse
from pathlib import Path

import geopandas as gpd
import pandas as pd

PROVENANCE = ["source", "notes", "decision"]
TABLES = {
    "zones": ("zones.csv", ["zone", "label", "digest_name", "cwa_zone_code", "pipe_file"], ["zone"]),
    "plant-intakes": (
        "plant-intakes.csv",
        ["plant_id", "plant_name", "reservoir_id", "reservoir_name", "basin_id"],
        ["plant_id", "reservoir_id", "basin_id"],
    ),
    "plant-zones": ("plant-zones.csv", ["plant_id", "plant_name", "zone"], ["plant_id", "zone"]),
    "transfers": (
        "transfers.csv",
        [
            "transfer",
            "transfer_name",
            "from_reservoir_id",
            "from_reservoir_name",
            "to_reservoir_id",
            "to_reservoir_name",
            "river_basin_ids",
            "capacity_m3_per_s",
        ],
        ["transfer"],
    ),
    "non-potable-reservoirs": (
        "non-potable-reservoirs.csv",
        ["reservoir_id", "reservoir_name", "zone"],
        ["reservoir_id"],
    ),
}


def read_tables(folder):
    """Read the curated tables, keeping only the expected columns, with text cells stripped."""
    tables = {}
    for name, (file, columns, _) in TABLES.items():
        table = pd.read_csv(folder / file, dtype=str).apply(lambda c: c.str.strip())
        missing = set(columns + PROVENANCE) - set(table.columns)
        if missing:
            raise ValueError(f"{file} lacks columns {sorted(missing)}.")
        tables[name] = table[columns + PROVENANCE]
    tables["transfers"]["capacity_m3_per_s"] = tables["transfers"].capacity_m3_per_s.astype(float)
    return tables


def validate(tables, reservoirs, plants, basin_ids, digest_zones):
    """Raise one error listing every broken reference, duplicate or missing source."""
    errors = []
    zones = set(tables["zones"].zone)
    names = {"reservoir": reservoirs.set_index("id").name, "plant": plants.set_index("id").name}

    def check_asset(file, kind, ids, labels):
        for asset_id, label in zip(ids, labels):
            if pd.isna(asset_id):
                continue
            if asset_id not in names[kind].index:
                errors.append(f"{file}: unknown {kind} id {asset_id}.")
            elif names[kind][asset_id] != label:
                errors.append(f"{file}: {asset_id} is {names[kind][asset_id]!r} in the register, not {label!r}.")

    for name, (file, _, key) in TABLES.items():
        table = tables[name]
        if table.duplicated(key).any():
            errors.append(f"{file}: duplicate rows {table.loc[table.duplicated(key), key].to_dict('records')}.")
        if table.source.isna().any():
            errors.append(f"{file}: rows without a source: {table.index[table.source.isna()].tolist()}.")
        if "zone" in table and name != "zones":
            errors += [f"{file}: unknown zone {z}." for z in sorted(set(table.zone) - zones)]

    unknown = set(tables["zones"].digest_name) - set(digest_zones)
    errors += [f"zones.csv: {name!r} is not a Digest Table 40 zone." for name in sorted(unknown)]

    intakes = tables["plant-intakes"]
    check_asset("plant-intakes.csv", "plant", intakes.plant_id, intakes.plant_name)
    check_asset("plant-intakes.csv", "reservoir", intakes.reservoir_id, intakes.reservoir_name)
    both = intakes.reservoir_id.notna() == intakes.basin_id.notna()
    errors += [
        f"plant-intakes.csv: row {i} needs exactly one of reservoir_id and basin_id." for i in intakes.index[both]
    ]
    errors += [f"plant-intakes.csv: unknown basin {b}." for b in sorted(set(intakes.basin_id.dropna()) - basin_ids)]

    served = tables["plant-zones"]
    check_asset("plant-zones.csv", "plant", served.plant_id, served.plant_name)
    for kind, table in [("intake", intakes), ("zone", served)]:
        errors += [f"Plant {p} has no {kind}." for p in sorted(set(plants.id) - set(table.plant_id))]

    transfers = tables["transfers"]
    check_asset("transfers.csv", "reservoir", transfers.from_reservoir_id, transfers.from_reservoir_name)
    check_asset("transfers.csv", "reservoir", transfers.to_reservoir_id, transfers.to_reservoir_name)
    rivers = {b for value in transfers.river_basin_ids.dropna() for b in value.split()}
    errors += [f"transfers.csv: unknown basin {b}." for b in sorted(rivers - basin_ids)]
    if not transfers.capacity_m3_per_s.gt(0).all():
        errors.append("transfers.csv: every capacity must be positive.")

    non_potable = tables["non-potable-reservoirs"]
    check_asset("non-potable-reservoirs.csv", "reservoir", non_potable.reservoir_id, non_potable.reservoir_name)
    if errors:
        raise ValueError("Invalid water supply network:\n" + "\n".join(errors))


def zone_pipes(pipes_folder, zones, crs):
    """Each zone's pipes, without exact duplicate lines."""
    frames = []
    for zone, file in zip(zones.zone, zones.pipe_file):
        pipes = gpd.read_file(pipes_folder / file, columns=[]).to_crs(crs)
        pipes = pipes.loc[~pipes.geometry.normalize().to_wkb().duplicated()]
        frames.append(pipes.assign(zone=zone))
    return gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=crs)


def zone_basin_shares(pipes, basins, service_reservoirs, zones):
    """Share of each basin's pipe length belonging to each zone.

    A basin without pipes takes the zone of its nearest pipe. Service reservoirs
    in use, counted by their zone code, are reported alongside as a check.
    """
    pieces = gpd.overlay(pipes, basins.reset_index()[["basin_id", "geometry"]], keep_geom_type=True)
    length = pieces.assign(km=pieces.length / 1000).groupby(["basin_id", "zone"]).km.sum()
    table = length.rename("pipe_length_km").reset_index().assign(assignment="pipe length")
    empty = sorted(set(basins.index) - set(table.basin_id))
    if empty:
        points = basins.loc[empty].representative_point().rename("geometry").reset_index()
        nearest = gpd.sjoin_nearest(gpd.GeoDataFrame(points, crs=basins.crs), pipes[["zone", "geometry"]])
        nearest = nearest.drop_duplicates("basin_id")[["basin_id", "zone"]]
        table = pd.concat([table, nearest.assign(pipe_length_km=0.0, assignment="nearest pipe")], ignore_index=True)
    total = table.groupby("basin_id").pipe_length_km.transform("sum")
    table["share"] = (table.pipe_length_km / total).where(total > 0, 1.0)

    codes = zones.set_index("cwa_zone_code").zone
    in_use = service_reservoirs.loc[~service_reservoirs.Capacity.fillna("").str.contains("disused", case=False)]
    in_use = in_use.assign(zone=in_use.Zone.str.strip().map(codes)).dropna(subset=["zone"]).to_crs(basins.crs)
    counted = gpd.sjoin(in_use, basins.reset_index()[["basin_id", "geometry"]]).groupby(["basin_id", "zone"]).size()
    table = table.merge(counted.rename("service_reservoirs").reset_index(), how="left", on=["basin_id", "zone"])
    table["service_reservoirs"] = table.service_reservoirs.fillna(0).astype(int)
    return table.sort_values(["basin_id", "share"], ascending=[True, False], ignore_index=True)


def zone_positions(pipes, zones):
    """Each zone at the length-weighted centroid of its pipes, with pipe length."""
    centres = pipes.geometry.centroid
    weights = pipes.length
    frame = pd.DataFrame({"zone": pipes.zone, "x": centres.x * weights, "y": centres.y * weights, "w": weights})
    sums = frame.groupby("zone").sum()
    points = gpd.points_from_xy(sums.x / sums.w, sums.y / sums.w, crs=pipes.crs)
    located = gpd.GeoDataFrame({"zone": sums.index, "pipe_length_km": sums.w.to_numpy() / 1000}, geometry=points)
    return gpd.GeoDataFrame(zones.merge(located, on="zone", how="left"), crs=pipes.crs)


def build(folder, pipes_folder, service_reservoirs, reservoirs, plants, basins, production, output):
    tables = read_tables(folder)
    basins = gpd.read_parquet(basins).set_index("basin_id")
    validate(
        tables,
        gpd.read_parquet(reservoirs),
        gpd.read_parquet(plants),
        set(basins.index),
        set(pd.read_parquet(production).supply_zone),
    )
    pipes = zone_pipes(pipes_folder, tables["zones"], basins.crs)
    shares = zone_basin_shares(pipes, basins, gpd.read_file(service_reservoirs), tables["zones"])

    output.mkdir(parents=True, exist_ok=True)
    zone_positions(pipes, tables.pop("zones")).drop(columns="pipe_file").to_parquet(output / "zones.geoparquet")
    shares.to_parquet(output / "basin-zones.parquet", index=False)
    tables["transfers"]["river_basin_ids"] = tables["transfers"].river_basin_ids.fillna("").str.split()
    for name, table in tables.items():
        table.to_parquet(output / f"{name}.parquet", index=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("network", type=Path, help="Folder of curated network CSVs")
    parser.add_argument("pipes", type=Path, help="Folder holding each zone's pipe network")
    parser.add_argument("service_reservoirs", type=Path, help="CWA service reservoirs with zone codes")
    parser.add_argument("reservoirs", type=Path, help="Processed reservoir register")
    parser.add_argument("plants", type=Path, help="Processed treatment plant register")
    parser.add_argument("basins", type=Path, help="Processed basins")
    parser.add_argument("production", type=Path, help="Processed supply zone production (Digest Table 40)")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(
        args.network,
        args.pipes,
        args.service_reservoirs,
        args.reservoirs,
        args.plants,
        args.basins,
        args.production,
        args.output,
    )


if __name__ == "__main__":
    main()
