"""Delineate gauge drainage areas from the national DEM."""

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
from scipy import ndimage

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


def gauge_catchments(dem, transform, crs, gauges, radius_m):
    """Return one drainage polygon per gauge with its area checks.

    ``gauges`` holds ``station_id`` points and ``reported_catchment_area_km2``. A
    polygon covers the whole area upstream of the snapped outlet, including the
    areas of any gauges nested upstream.
    """
    receiver, order = flow_tree(dem)
    cell_km2 = abs(transform.a * transform.e) / 1e6
    upstream_km2 = (upstream_cells(receiver, order) * cell_km2).reshape(dem.shape)
    points = gauges.geometry.to_crs(crs)
    reported = gauges["reported_catchment_area_km2"].to_numpy(float)
    outlets, distances = snap(points, reported, upstream_km2, transform, radius_m)
    labels, downstream = label_outlets(receiver, order, outlets)
    own_label = labels[outlets]

    # Vectorise each label's own region, then union the regions of nested gauges.
    grid = labels.reshape(dem.shape).astype(np.int32)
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
    delineated = upstream_km2.ravel()[outlets]
    return gpd.GeoDataFrame(
        {
            "station_id": gauges["station_id"].to_numpy(),
            "reported_catchment_area_km2": reported,
            "delineated_catchment_area_km2": delineated,
            "area_ratio": delineated / reported,
            "snap_distance_m": distances,
            "downstream_station_id": [
                gauges["station_id"].iloc[np.flatnonzero(own_label == parent)[0]] if parent else None
                for parent in downstream
            ],
        },
        geometry=geometries,
        crs=crs,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dem", type=Path)
    parser.add_argument("gauges", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--resolution-m", type=float, default=20)
    parser.add_argument("--snap-radius-m", type=float, default=250)
    args = parser.parse_args()

    gauges = gpd.read_parquet(args.gauges)
    # Without a reported area there is no basis for snapping to the right channel.
    gauges = gauges.loc[gauges["reported_catchment_area_km2"].gt(0)].reset_index(drop=True)
    dem, transform, crs = read_dem(args.dem, args.resolution_m)
    catchments = gauge_catchments(dem, transform, crs, gauges, args.snap_radius_m)
    catchments["source"] = f"{args.dem.name} at {args.resolution_m:g} m, gauges from {args.gauges.name}"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    catchments.to_parquet(args.output)
    with pd.option_context("display.width", 200):
        print(catchments.drop(columns=["geometry", "source"]).round(2).to_string(index=False))


if __name__ == "__main__":
    main()
