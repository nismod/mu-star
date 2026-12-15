"""Monthly runoff and rainfall from the SWIO archive, and their integration over drainage areas."""

import json
import tarfile

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import xarray as xr
from numcodecs import get_codec

RUNOFF_VARIABLES = {"SFROFF": "surface_runoff_mm", "UDROFF": "subsurface_runoff_mm"}


class _Group:
    """Read arrays from one time-step group of the uncompressed Zarr v2 tar archive, chunk by chunk."""

    def __init__(self, archive, group):
        self.archive, self.group = archive, group

    def read(self, path):
        with self.archive.extractfile(f"swio.zarr/{self.group}/{path}") as member:
            return member.read()

    def json(self, path):
        return json.loads(self.read(path))

    def chunk(self, name, index, metadata):
        try:
            compressed = self.read(f"{name}/{index}")
        except KeyError:
            # Zarr omits chunks that hold only the fill value (NaN, so missing data, in this archive).
            fill = np.nan if metadata["fill_value"] == "NaN" else metadata["fill_value"]
            return np.full(np.prod(metadata["chunks"]), fill, dtype=metadata["dtype"])
        return np.frombuffer(get_codec(metadata["compressor"]).decode(compressed), dtype=metadata["dtype"])

    def coordinate(self, name):
        meta = self.json(f"{name}/.zarray")
        chunks = (meta["shape"][0] + meta["chunks"][0] - 1) // meta["chunks"][0]
        return np.concatenate([self.chunk(name, i, meta) for i in range(chunks)])[: meta["shape"][0]]

    def grid(self, variables, step, contiguous=True, units="mm"):
        """Return times, x, y, CRS and a generator of (time slice, {variable: block}) over the grids.

        ``units`` is one unit for every variable, or a mapping from variable to unit.
        """
        time = pd.to_datetime(self.coordinate("time"), unit="ns")
        if contiguous and not time.equals(pd.date_range(time[0], time[-1], freq=step)):
            raise ValueError(f"SWIO {self.group} timestamps must be contiguous {step} intervals.")
        if not time.is_monotonic_increasing or not time.is_unique:
            raise ValueError(f"SWIO {self.group} timestamps must be strictly increasing.")
        expected = units if isinstance(units, dict) else dict.fromkeys(variables, units)
        found = {var: self.json(f"{var}/.zattrs")["units"] for var in variables}
        if found != expected:
            raise ValueError(f"Expected SWIO units {expected}, found {found}.")
        x, y = self.coordinate("x"), self.coordinate("y")
        crs_wkt = self.json("spatial_ref/.zattrs")["crs_wkt"]
        meta = {var: self.json(f"{var}/.zarray") for var in variables}
        steps = meta[variables[0]]["chunks"][0]
        if any(
            var["chunks"] != [steps, len(y), len(x)] or var["shape"] != [len(time), len(y), len(x)]
            for var in meta.values()
        ):
            raise ValueError(f"Unexpected SWIO {self.group} chunk layout.")

        def blocks():
            for index, start in enumerate(range(0, len(time), steps)):
                size = min(steps, len(time) - start)
                yield (
                    slice(start, start + size),
                    {
                        var: self.chunk(var, f"{index}.0.0", meta[var]).reshape(-1, len(y), len(x))[:size].astype(float)
                        for var in variables
                    },
                )

        return time, x, y, crs_wkt, blocks()


def _monthly_sums(months, blocks, shape):
    """Sum each variable's blocks into calendar months, given each sample's month (in time order)."""
    month_index = ((months.year - months[0].year) * 12 + months.month - months[0].month).to_numpy()
    totals = {}
    for window, values in blocks:
        block_months = month_index[window]
        # Samples are in time order, so each month is a contiguous run within a block.
        starts = np.flatnonzero(np.diff(block_months, prepend=-1))
        for var, block in values.items():
            totals.setdefault(var, np.zeros((month_index[-1] + 1, *shape)))
            totals[var][block_months[starts]] += np.add.reduceat(block, starts, axis=0)
    counts = pd.Series(1, index=months).resample("MS").sum()
    return totals, counts


def _dataset(variables, counts, samples_per_day, x, y, crs_wkt, attrs):
    complete = counts.eq(counts.index.days_in_month * samples_per_day).to_numpy()
    dataset = xr.Dataset(
        {name: (("time", "y", "x"), values[complete], {"units": "mm"}) for name, values in variables.items()},
        coords={"time": counts.index[complete], "y": y, "x": x, "spatial_ref": ((), 0, {"crs_wkt": crs_wkt})},
        attrs=attrs,
    )
    for name in variables:
        dataset[name].attrs["grid_mapping"] = "spatial_ref"
    return dataset


def monthly_runoff_depth(archive_path):
    """Sum the sampled CLM runoff to monthly depths in mm for every grid cell.

    Only complete months are kept. Cells off the land surface keep whatever the
    archive holds there, which may be missing values.
    """
    with tarfile.open(archive_path, "r:") as archive:
        group = _Group(archive, "3hr")
        settings = group.json(".zattrs")
        if settings["SF_SURFACE_PHYSICS"] != 5:
            raise ValueError("Expected SWIO with the WRF Community Land Model surface scheme.")
        # CLM resets qsfxy/qdnxy on each call and stores the depth for that call.
        # Convert each three-hour sample from depth per surface step to interval depth.
        interval_factor = 3 * 3600 / settings["DT"]
        time, x, y, crs_wkt, blocks = group.grid(list(RUNOFF_VARIABLES), "3h")
        totals, counts = _monthly_sums(time, blocks, (len(y), len(x)))
    return _dataset(
        {name: totals[var] * interval_factor for var, name in RUNOFF_VARIABLES.items()},
        counts,
        8,
        x,
        y,
        crs_wkt,
        {
            "title": "SWIO monthly runoff depth",
            "conversion": (
                "Each three-hour CLM sample is the depth for one surface step; multiplied by "
                f"3 h / DT ({interval_factor:g}) and summed over complete months."
            ),
        },
    )


def monthly_climate(archive_path):
    """Monthly rainfall in mm and mean 2 m air temperature for every grid cell.

    ``precipitation_mm`` differences the hourly accumulated totals (RAINC +
    RAINNC), which is exact. ``precipitation_from_step_samples_mm`` scales each
    hourly single-step sample (RAINNCV) by 1 h / DT, the same sampling assumption
    used for runoff, so the two can be compared to test that assumption.
    ``air_temperature_2m_c`` is the mean of the hourly T2 values. Each hour is
    assigned to the month in which it ends.
    """
    with tarfile.open(archive_path, "r:") as archive:
        group = _Group(archive, "hour")
        interval_factor = 3600 / group.json(".zattrs")["DT"]
        # The hourly record has gaps (four days in February 1992). Differences of the
        # accumulated totals stay exact across a gap, but such months fail the
        # completeness check below and are dropped.
        variables = {"RAINC": "mm", "RAINNC": "mm", "RAINNCV": "mm", "T2": "K"}
        time, x, y, crs_wkt, blocks = group.grid(list(variables), "h", contiguous=False, units=variables)
        resets = 0

        def increments():
            nonlocal resets
            previous = None
            for window, values in blocks:
                accumulated = values["RAINC"] + values["RAINNC"]
                before = np.concatenate([accumulated[:1] if previous is None else previous, accumulated[:-1]])
                # Keep small negative steps: they are float32 rounding of totals near 1e5 mm,
                # and the raw differences telescope to the exact change over each month.
                step = accumulated - before
                # A restarted simulation would reset the accumulation; count its new total as the hour's rain.
                restarted = (step < -1) & (accumulated < 0.5 * before)
                resets += int(restarted.any(axis=(1, 2)).sum())
                step = np.where(restarted, accumulated, step)
                previous = accumulated[-1:]
                yield (
                    window,
                    {
                        "accumulated": step,
                        "sampled": values["RAINNCV"] * interval_factor,
                        "temperature": values["T2"] - 273.15,
                    },
                )

        # Hours end at the timestamp, so 00:00 on the first closes the previous month.
        ending = time - pd.Timedelta(hours=1)
        totals, counts = _monthly_sums(ending, increments(), (len(y), len(x)))
    mean_temperature = totals["temperature"] / counts.to_numpy()[:, None, None]
    # The first sample has no earlier total to difference against, so its month is incomplete.
    counts.iloc[0] -= 1
    climate = _dataset(
        {
            "precipitation_mm": totals["accumulated"],
            "precipitation_from_step_samples_mm": totals["sampled"],
            "air_temperature_2m_c": mean_temperature,
        },
        counts,
        24,
        x,
        y,
        crs_wkt,
        {
            "title": "SWIO monthly rainfall and 2 m air temperature",
            "conversion": (
                "precipitation_mm: differences of hourly accumulated RAINC + RAINNC "
                f"({resets} hours with an accumulation reset). precipitation_from_step_samples_mm: "
                f"hourly single-step RAINNCV multiplied by 1 h / DT ({interval_factor:g}). "
                "air_temperature_2m_c: mean of hourly T2."
            ),
        },
    )
    climate["air_temperature_2m_c"].attrs["units"] = "degC"
    return climate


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


def monthly_volumes(runoff, areas, variables=tuple(RUNOFF_VARIABLES.values())):
    """Integrate monthly runoff depths over drainage areas to volumes in m³, one column per area.

    By default this is total runoff, surface plus subsurface; pass ``variables`` to integrate a subset.
    """
    depth = sum(runoff[name] for name in variables).transpose("time", "y", "x").to_numpy()
    weights = _cell_overlap_m2(runoff.x.to_numpy(), runoff.y.to_numpy(), runoff.spatial_ref.attrs["crs_wkt"], areas)
    active = weights.any(axis=1)
    depth = depth.reshape(len(runoff.time), -1)[:, active]
    if not np.isfinite(depth).all() or (depth < 0).any():
        raise ValueError("Non-finite or negative runoff in drainage area cells.")
    volumes = depth @ weights[active] / 1000
    return pd.DataFrame(volumes, index=pd.DatetimeIndex(runoff.time.to_numpy(), name="date"), columns=areas.index)


def area_means(field, crs_wkt, areas):
    """Area-weighted mean of a gridded monthly field over each polygon, one column per area."""
    weights = _cell_overlap_m2(field.x.to_numpy(), field.y.to_numpy(), crs_wkt, areas)
    active = weights.any(axis=1)
    values = field.transpose("time", "y", "x").to_numpy().reshape(len(field.time), -1)[:, active]
    weights = weights[active] / weights[active].sum(axis=0)
    return pd.DataFrame(
        values @ weights, index=pd.DatetimeIndex(field.time.to_numpy(), name="date"), columns=areas.index
    )
