"""Delineate gauge and reservoir drainage areas from the national DEM."""

import argparse
import heapq
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
import shapely
from rasterio.enums import Resampling
from rasterio.features import shapes
from rasterio.warp import reproject
from scipy import ndimage

# ESA WorldCover permanent water class.
WATER_CLASS = 80

NEIGHBOURS = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def read_dem(path, resolution_m):
    """Average the DEM onto a coarser square grid; cells off the island are masked."""
    with rasterio.open(path) as src:
        scale = resolution_m / src.res[0]
        shape = (round(src.height / scale), round(src.width / scale))
        dem = src.read(1, out_shape=shape, resampling=Resampling.average, masked=True)
        transform = src.transform @ src.transform.scale(src.width / shape[1], src.height / shape[0])
        return dem, transform, src.crs


def flow_tree(dem):
    """Route every land cell to the sea with a priority flood.

    Cells are opened from the coast in order of elevation, raised to their spill
    level, so each cell drains to the lower neighbour that first reached it. The
    result is a drainage tree without pits or unresolved flats. Returns the flat
    index of each cell's receiver (-1 at coastal outlets and off the island) and
    the order cells were reached, in which receivers always precede their donors.
    """
    land = ~np.ma.getmaskarray(dem)
    rows, cols = dem.shape
    padded = np.pad(land, 1, constant_values=False)
    coast = land & ~ndimage.binary_erosion(padded, np.ones((3, 3)))[1:-1, 1:-1]
    # Plain lists keep the per-cell loop fast enough without a compiled routine.
    elevation = np.ma.filled(dem, 0).astype(float).ravel().tolist()
    closed = (~land).ravel().tolist()
    receiver = [-1] * dem.size
    seeds = np.flatnonzero(coast).tolist()
    for cell in seeds:
        closed[cell] = True
    # The counter breaks ties first-in first-out, so flats drain toward their spill point.
    queue = [(elevation[cell], i, cell) for i, cell in enumerate(seeds)]
    heapq.heapify(queue)
    counter = len(queue)
    order = []
    while queue:
        level, _, cell = heapq.heappop(queue)
        order.append(cell)
        row, col = divmod(cell, cols)
        for dy, dx in NEIGHBOURS:
            y, x = row + dy, col + dx
            if 0 <= y < rows and 0 <= x < cols:
                neighbour = y * cols + x
                if not closed[neighbour]:
                    closed[neighbour] = True
                    receiver[neighbour] = cell
                    heapq.heappush(queue, (max(elevation[neighbour], level), counter, neighbour))
                    counter += 1
    return np.array(receiver), np.array(order)


def upstream_cells(receiver, order):
    """Count the cells draining through each cell, including itself."""
    receiver_list = receiver.tolist()
    count = [1] * len(receiver_list)
    for cell in reversed(order.tolist()):
        downstream = receiver_list[cell]
        if downstream >= 0:
            count[downstream] += count[cell]
    return np.array(count)


def snap(points, reported_km2, upstream_km2, transform, radius_m, tolerance=1.1):
    """Move each gauge to a nearby channel cell that matches its reported area.

    Recorded coordinates rarely fall on the DEM channel. Within the radius, find
    the best match of delineated to reported area, then take the nearest cell
    whose match is within ``tolerance`` of that best ratio. This keeps the snap
    close to the recorded point when several cells on a channel match about
    equally well. Returns flat cell indices and snap distances in metres.
    """
    rows, cols = upstream_km2.shape
    resolution = transform.a
    reach = int(radius_m // resolution)
    dy, dx = np.mgrid[-reach : reach + 1, -reach : reach + 1]
    distance = np.hypot(dy, dx) * resolution
    cells, distances = [], []
    for point, reported in zip(points, reported_km2):
        col, row = (int(v) for v in ~transform @ (point.x, point.y))
        y, x = row + dy, col + dx
        valid = (distance <= radius_m) & (y >= 0) & (y < rows) & (x >= 0) & (x < cols)
        mismatch = np.abs(np.log(upstream_km2[y[valid], x[valid]] / reported))
        acceptable = mismatch <= mismatch.min() + np.log(tolerance)
        best = np.flatnonzero(acceptable)[np.argmin(distance[valid][acceptable])]
        cells.append(int(y[valid][best] * cols + x[valid][best]))
        distances.append(float(distance[valid][best]))
    return np.array(cells), np.array(distances)


def label_outlets(receiver, order, outlets):
    """Label each cell with the nearest outlet downstream of it, or 0 if none.

    Returns the label grid (outlet i is labelled i + 1; outlets sharing a cell
    share a label) and, for each outlet, the label of the next outlet downstream.
    """
    label = np.zeros(len(receiver), dtype=np.int64)
    for i, cell in enumerate(outlets):
        if label[cell] == 0:
            label[cell] = i + 1
    own = label.tolist()
    labels = own.copy()
    receiver_list = receiver.tolist()
    for cell in order.tolist():
        downstream = receiver_list[cell]
        if own[cell] == 0 and downstream >= 0:
            labels[cell] = labels[downstream]
    labels = np.array(labels)
    downstream_label = np.array([labels[r] if r >= 0 else 0 for r in receiver[outlets]])
    return labels, downstream_label


def drainage_areas(dem, transform):
    """Return each cell's receiver, the routing order and the upstream area grid in km²."""
    receiver, order = flow_tree(dem)
    cell_km2 = abs(transform.a * transform.e) / 1e6
    return receiver, order, (upstream_cells(receiver, order) * cell_km2).reshape(dem.shape)


def outlet_polygons(receiver, order, outlets, shape, transform):
    """Return the drainage polygon of each outlet cell and the index of the next outlet downstream.

    A polygon covers the whole area upstream of its outlet, including the areas of
    any outlets nested upstream. The downstream index is -1 where there is none.
    """
    labels, downstream = label_outlets(receiver, order, outlets)
    own_label = labels[outlets]

    # Vectorise each label's own region, then union the regions of nested gauges.
    grid = labels.reshape(shape).astype(np.int32)
    regions = {}
    for geometry, value in shapes(grid, mask=grid > 0, transform=transform):
        regions.setdefault(int(value), []).append(shapely.geometry.shape(geometry))
    regions = {value: shapely.union_all(parts) for value, parts in regions.items()}
    children = {}
    for label, parent in zip(own_label, downstream):
        if parent and parent != label:
            children.setdefault(int(parent), set()).add(int(label))

    def upstream_labels(label):
        found = {label}
        for child in children.get(label, ()):
            found |= upstream_labels(child)
        return found

    geometries = [shapely.union_all([regions[v] for v in upstream_labels(int(label))]) for label in own_label]
    downstream_index = [int(np.flatnonzero(own_label == parent)[0]) if parent else -1 for parent in downstream]
    return geometries, downstream_index


def gauge_catchments(dem, transform, crs, gauges, radius_m):
    """Return one drainage polygon per gauge with its area checks.

    ``gauges`` holds ``station_id`` points and ``reported_catchment_area_km2``. A
    polygon covers the whole area upstream of the snapped outlet, including the
    areas of any gauges nested upstream.
    """
    receiver, order, upstream_km2 = drainage_areas(dem, transform)
    points = gauges.geometry.to_crs(crs)
    reported = gauges["reported_catchment_area_km2"].to_numpy(float)
    outlets, distances = snap(points, reported, upstream_km2, transform, radius_m)
    geometries, downstream = outlet_polygons(receiver, order, outlets, dem.shape, transform)
    delineated = upstream_km2.ravel()[outlets]
    return gpd.GeoDataFrame(
        {
            "station_id": gauges["station_id"].to_numpy(),
            "reported_catchment_area_km2": reported,
            "delineated_catchment_area_km2": delineated,
            "area_ratio": delineated / reported,
            "snap_distance_m": distances,
            "downstream_station_id": [gauges["station_id"].iloc[i] if i >= 0 else None for i in downstream],
        },
        geometry=geometries,
        crs=crs,
    )


def water_surfaces(land_cover_path, shape, transform, crs, land):
    """Label connected open water regions on the DEM grid, from the land cover's permanent water class."""
    classes = np.zeros(shape, dtype="uint8")
    with rasterio.open(land_cover_path) as src:
        reproject(
            src.read(1),
            classes,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=transform,
            dst_crs=crs,
            resampling=Resampling.mode,
        )
    regions, _ = ndimage.label((classes == WATER_CLASS) & land)
    return regions


def reservoir_outlets(points, regions, upstream_km2, transform, max_distance_m):
    """Outlet cell of each reservoir: the cell draining most area on or beside its water surface.

    Each point takes the water region it lies in, or the nearest within
    ``max_distance_m``. The region is widened by two cells to reach a dam just
    below the water's edge. Returns flat cell indices, water areas and distances.
    """
    distance, (near_row, near_col) = ndimage.distance_transform_edt(regions == 0, return_indices=True)
    resolution = transform.a
    cells, water_km2, distances = [], [], []
    for point in points:
        col, row = (int(v) for v in ~transform @ (point.x, point.y))
        gap = float(distance[row, col] * resolution)
        if gap > max_distance_m:
            raise ValueError(f"No open water within {max_distance_m} m of the reservoir at {point}.")
        region = regions == regions[near_row[row, col], near_col[row, col]]
        widened = ndimage.binary_dilation(region, iterations=2)
        cells.append(int(np.argmax(np.where(widened, upstream_km2, 0))))
        water_km2.append(float(region.sum() * resolution**2 / 1e6))
        distances.append(gap)
    return np.array(cells), np.array(water_km2), np.array(distances)


def reservoir_catchments(dem, transform, crs, reservoirs, land_cover_path, max_distance_m):
    """Return one drainage polygon per reservoir, with the published local area as a check.

    ``reservoirs`` holds ``id`` and ``name`` points and ``local_catchment_area_km2_wru``.
    """
    receiver, order, upstream_km2 = drainage_areas(dem, transform)
    land = ~np.ma.getmaskarray(dem)
    regions = water_surfaces(land_cover_path, dem.shape, transform, crs, land)
    points = reservoirs.geometry.to_crs(crs)
    outlets, water_km2, distances = reservoir_outlets(points, regions, upstream_km2, transform, max_distance_m)
    geometries, downstream = outlet_polygons(receiver, order, outlets, dem.shape, transform)
    delineated = upstream_km2.ravel()[outlets]
    published = reservoirs["local_catchment_area_km2_wru"].to_numpy(float)
    return gpd.GeoDataFrame(
        {
            "reservoir_id": reservoirs["id"].to_numpy(),
            "name": reservoirs["name"].to_numpy(),
            "delineated_catchment_area_km2": delineated,
            "published_catchment_area_km2": published,
            "area_ratio": delineated / published,
            "water_surface_km2": water_km2,
            "distance_to_water_m": distances,
            "downstream_reservoir_id": [reservoirs["id"].iloc[i] if i >= 0 else None for i in downstream],
        },
        geometry=geometries,
        crs=crs,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    g = sub.add_parser("gauges", help="Gauge drainage areas, snapped to their reported areas")
    g.add_argument("dem", type=Path)
    g.add_argument("gauges", type=Path)
    g.add_argument("output", type=Path)
    g.add_argument("--resolution-m", type=float, default=20)
    g.add_argument("--snap-radius-m", type=float, default=250)
    r = sub.add_parser("reservoirs", help="Reservoir drainage areas, from the outlet of each water surface")
    r.add_argument("dem", type=Path)
    r.add_argument("reservoirs", type=Path)
    r.add_argument("land_cover", type=Path)
    r.add_argument("output", type=Path)
    r.add_argument("--resolution-m", type=float, default=20)
    r.add_argument("--max-distance-m", type=float, default=250)
    args = parser.parse_args()
    dem, transform, crs = read_dem(args.dem, args.resolution_m)
    if args.command == "gauges":
        gauges = gpd.read_parquet(args.gauges)
        # Without a reported area there is no basis for snapping to the right channel.
        gauges = gauges.loc[gauges["reported_catchment_area_km2"].gt(0)].reset_index(drop=True)
        catchments = gauge_catchments(dem, transform, crs, gauges, args.snap_radius_m)
        catchments["source"] = f"{args.dem.name} at {args.resolution_m:g} m, gauges from {args.gauges.name}"
    else:
        # Only reservoirs with a published local catchment are modelled; the others are not delineated.
        reservoirs = gpd.read_parquet(args.reservoirs)
        reservoirs = reservoirs.loc[reservoirs["local_catchment_area_km2_wru"].notna()].reset_index(drop=True)
        catchments = reservoir_catchments(dem, transform, crs, reservoirs, args.land_cover, args.max_distance_m)
        catchments["source"] = (
            f"{args.dem.name} at {args.resolution_m:g} m; outlets on {args.land_cover.name} permanent water"
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    catchments.to_parquet(args.output)
    with pd.option_context("display.width", 200):
        print(catchments.drop(columns=["geometry", "source"]).round(2).to_string(index=False))


if __name__ == "__main__":
    main()
