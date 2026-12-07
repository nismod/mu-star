"""Monthly runoff from the SWIO three-hourly archive, and its integration over drainage areas."""

import json
import tarfile

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import xarray as xr
from numcodecs import get_codec

RUNOFF_VARIABLES = {"SFROFF": "surface_runoff_mm", "UDROFF": "subsurface_runoff_mm"}


def monthly_runoff_depth(archive_path):
    """Sum the sampled CLM runoff to monthly depths in mm for every grid cell.

    Only complete months are kept. Cells off the land surface keep whatever the
    archive holds there, which may be missing values.
    """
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
        if {json.loads(read(f"{var}/.zattrs"))["units"] for var in RUNOFF_VARIABLES} != {"mm"}:
            raise ValueError("Expected runoff depths in mm.")

        settings = json.loads(read(".zattrs"))
        if settings["SF_SURFACE_PHYSICS"] != 5:
            raise ValueError("Expected SWIO with the WRF Community Land Model surface scheme.")
        # CLM resets qsfxy/qdnxy on each call and stores the depth for that call.
        # Convert each three-hour sample from depth per surface step to interval depth.
        interval_factor = 3 * 3600 / settings["DT"]
        x, y = coordinate("x"), coordinate("y")
        crs_wkt = json.loads(read("spatial_ref/.zattrs"))["crs_wkt"]
        meta = {var: json.loads(read(f"{var}/.zarray")) for var in RUNOFF_VARIABLES}
        steps = meta["SFROFF"]["chunks"][0]
        if any(
            var["chunks"] != [steps, len(y), len(x)] or var["shape"] != [len(time), len(y), len(x)]
            for var in meta.values()
        ):
            raise ValueError("Unexpected SWIO runoff chunk layout.")

        month_index = ((time.year - time[0].year) * 12 + time.month - time[0].month).to_numpy()
        totals = {var: np.zeros((month_index[-1] + 1, len(y), len(x))) for var in RUNOFF_VARIABLES}
        for index, start in enumerate(range(0, len(time), steps)):
            size = min(steps, len(time) - start)
            chunk_months = month_index[start : start + size]
            # Samples are in time order, so each month is a contiguous run within a chunk.
            starts = np.flatnonzero(np.diff(chunk_months, prepend=-1))
            for var in RUNOFF_VARIABLES:
                depth = chunk(var, f"{index}.0.0", meta[var]).reshape(-1, len(y), len(x))[:size]
                totals[var][chunk_months[starts]] += np.add.reduceat(depth.astype(float), starts, axis=0)

    counts = pd.Series(1, index=time).resample("MS").sum()
    complete = counts.eq(counts.index.days_in_month * 8).to_numpy()
    runoff = xr.Dataset(
        {
            name: (("time", "y", "x"), totals[var][complete] * interval_factor, {"units": "mm"})
            for var, name in RUNOFF_VARIABLES.items()
        },
        coords={"time": counts.index[complete], "y": y, "x": x, "spatial_ref": ((), 0, {"crs_wkt": crs_wkt})},
        attrs={
            "title": "SWIO monthly runoff depth",
            "conversion": (
                "Each three-hour CLM sample is the depth for one surface step; multiplied by "
                f"3 h / DT ({interval_factor:g}) and summed over complete months."
            ),
        },
    )
    for name in RUNOFF_VARIABLES.values():
        runoff[name].attrs["grid_mapping"] = "spatial_ref"
    return runoff


def _cell_overlap_m2(x, y, native_crs, areas, min_coverage=0.99):
    """Overlap of each grid cell with each area, in m².

    Areas may extend slightly beyond the grid: basin A includes offshore islets
    north of the SWIO domain. Those parts get no runoff, which is right for
    islets that do not drain to the mainland rivers. Less than ``min_coverage``
    is an error.
    """
    xx, yy = np.meshgrid(x, y)
    dx, dy = abs(np.diff(x).mean()) / 2, abs(np.diff(y).mean()) / 2
    cells = shapely.box(xx.ravel() - dx, yy.ravel() - dy, xx.ravel() + dx, yy.ravel() + dy)
    cells = gpd.GeoSeries(cells, crs=native_crs).to_crs(areas.crs).array
    weights = np.column_stack([shapely.area(shapely.intersection(cells, geom)) for geom in areas.geometry])
    coverage = weights.sum(axis=0) / areas.area.to_numpy()
    if (coverage < min_coverage).any():
        raise ValueError(f"SWIO grid covers too little of {list(areas.index[coverage < min_coverage])}.")
    return weights


def monthly_volumes(runoff, areas):
    """Integrate monthly runoff depths over drainage areas to volumes in m³, one column per area."""
    depth = sum(runoff[name] for name in RUNOFF_VARIABLES.values()).transpose("time", "y", "x").to_numpy()
    weights = _cell_overlap_m2(runoff.x.to_numpy(), runoff.y.to_numpy(), runoff.spatial_ref.attrs["crs_wkt"], areas)
    active = weights.any(axis=1)
    depth = depth.reshape(len(runoff.time), -1)[:, active]
    if not np.isfinite(depth).all() or (depth < 0).any():
        raise ValueError("Non-finite or negative runoff in drainage area cells.")
    volumes = depth @ weights[active] / 1000
    return pd.DataFrame(volumes, index=pd.DatetimeIndex(runoff.time.to_numpy(), name="date"), columns=areas.index)
