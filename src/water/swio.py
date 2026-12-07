"""Aggregate the SWIO three-hourly runoff archive over drainage areas."""

import json
import tarfile

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from numcodecs import get_codec


def _cell_overlap_m2(x, y, native_crs, basins):
    xx, yy = np.meshgrid(x, y)
    dx, dy = abs(np.diff(x).mean()) / 2, abs(np.diff(y).mean()) / 2
    cells = shapely.box(xx.ravel() - dx, yy.ravel() - dy, xx.ravel() + dx, yy.ravel() + dy)
    cells = gpd.GeoSeries(cells, crs=native_crs).to_crs(basins.crs).array
    weights = np.column_stack([shapely.area(shapely.intersection(cells, geom)) for geom in basins.geometry])
    if not np.allclose(weights.sum(axis=0), basins.area, rtol=1e-3):
        raise ValueError("SWIO grid does not cover the model source basins.")
    return weights


def monthly_runoff(archive_path, basins):
    """Integrate the sampled CLM runoff rates to monthly basin volumes in m³."""
    # Read only the required chunks from the uncompressed Zarr v2 tar archive.
    with tarfile.open(archive_path, "r:") as archive:

        def read(path):
            with archive.extractfile(f"swio.zarr/3hr/{path}") as member:
                return member.read()

        def chunk(name, index, metadata):
            compressed = read(f"{name}/{index}")
            return np.frombuffer(get_codec(metadata["compressor"]).decode(compressed), dtype=metadata["dtype"])

        def coordinate(name):
            meta = json.loads(read(f"{name}/.zarray"))
            chunks = (meta["shape"][0] + meta["chunks"][0] - 1) // meta["chunks"][0]
            return np.concatenate([chunk(name, i, meta) for i in range(chunks)])[: meta["shape"][0]]

        time = pd.to_datetime(coordinate("time"), unit="ns")
        expected = pd.date_range(time[0], time[-1], freq="3h")
        if not time.equals(expected):
            raise ValueError("SWIO runoff timestamps must be contiguous three-hour intervals.")
        variables = ("SFROFF", "UDROFF")
        if {json.loads(read(f"{var}/.zattrs"))["units"] for var in variables} != {"mm"}:
            raise ValueError("Expected runoff depths in mm.")

        settings = json.loads(read(".zattrs"))
        if settings["SF_SURFACE_PHYSICS"] != 5:
            raise ValueError("Expected SWIO with the WRF Community Land Model surface scheme.")
        # CLM resets qsfxy/qdnxy on each call and stores the depth for that call.
        # Convert each three-hour sample from depth per surface step to interval depth.
        interval_factor = 3 * 3600 / settings["DT"]
        x, y = coordinate("x"), coordinate("y")
        native_crs = json.loads(read("spatial_ref/.zattrs"))["crs_wkt"]
        weights = _cell_overlap_m2(x, y, native_crs, basins)
        active = weights.any(axis=1)
        weights = weights[active] * interval_factor / 1000
        meta = {var: json.loads(read(f"{var}/.zarray")) for var in variables}
        steps = meta["SFROFF"]["chunks"][0]
        if any(
            var["chunks"] != [steps, len(y), len(x)] or var["shape"] != [len(time), len(y), len(x)]
            for var in meta.values()
        ):
            raise ValueError("Unexpected SWIO runoff chunk layout.")
        volumes = []
        for index, start in enumerate(range(0, len(time), steps)):
            size = min(steps, len(time) - start)
            depth = sum(
                chunk(var, f"{index}.0.0", meta[var]).reshape(-1, len(active))[:size, active] for var in variables
            )
            if not np.isfinite(depth).all() or (depth < 0).any():
                raise ValueError("Non-finite or negative runoff in source basin cells.")
            volumes.append(depth @ weights)

    monthly = pd.DataFrame(np.concatenate(volumes), index=time, columns=basins.index).resample("MS").sum()
    counts = pd.Series(1, index=time).resample("MS").sum()
    return monthly.loc[counts.eq(counts.index.days_in_month * 8)].rename_axis("date")
