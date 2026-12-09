import io
import json
import tarfile

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from numcodecs import Zlib
from shapely.geometry import Point

from water.diagnostics import crosswalk
from water.swio import monthly_climate


def write_group(path, group, attrs, time, variables, crs="EPSG:32740"):
    """Write a minimal SWIO-style Zarr v2 group, one chunk per array, into a tar archive."""
    codec = Zlib()
    with tarfile.open(path, "w") as tar:

        def add(name, data):
            item = tarfile.TarInfo(f"swio.zarr/{group}/{name}")
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))

        def array(name, values, chunk_name):
            meta = {
                "shape": values.shape,
                "chunks": values.shape,
                "dtype": values.dtype.str,
                "compressor": codec.get_config(),
                "fill_value": "NaN",
            }
            add(f"{name}/.zarray", json.dumps(meta).encode())
            add(f"{name}/{chunk_name}", codec.encode(values))

        add(".zattrs", json.dumps(attrs).encode())
        add("spatial_ref/.zattrs", json.dumps({"crs_wkt": gpd.GeoSeries(crs=crs).crs.to_wkt()}).encode())
        array("x", np.array([400500.0, 401500.0]), "0")
        array("y", np.array([7760500.0, 7761500.0]), "0")
        array("time", time.asi8, "0")
        for name, (units, values) in variables.items():
            add(f"{name}/.zattrs", json.dumps({"units": units}).encode())
            array(name, values, "0.0.0")


def test_monthly_climate_differences_accumulated_rain_across_rounding_and_restarts(tmp_path):
    # Hourly samples ending through February 2024; 0.5 mm falls every hour.
    time = pd.date_range("2024-02-01", "2024-03-01", freq="h")
    k = np.arange(len(time), dtype=float)
    accumulated = 1000 + 0.5 * k
    accumulated[50] -= 0.004  # float32 rounding of a large total, recovered next hour
    accumulated[100:] = 0.5 * (k[100:] - 99)  # simulation restarted, accumulation reset
    grid = np.ones((len(time), 2, 2))
    path = tmp_path / "swio.tar"
    write_group(
        path,
        "hour",
        {"DT": 6.0},
        time,
        {
            "RAINC": ("mm", (grid * 0).astype("f4")),
            "RAINNC": ("mm", (grid * accumulated[:, None, None]).astype("f8")),
            "RAINNCV": ("mm", (grid * 0.5 / 600).astype("f4")),
            "T2": ("K", (grid * 293.15).astype("f4")),
        },
    )
    climate = monthly_climate(path)
    assert climate.time.values.tolist() == [pd.Timestamp("2024-02-01").value]
    assert climate.precipitation_mm.values.ravel() == pytest.approx(0.5 * 24 * 29)
    assert climate.precipitation_from_step_samples_mm.values.ravel() == pytest.approx(0.5 * 24 * 29, rel=1e-6)
    assert climate.air_temperature_2m_c.values.ravel() == pytest.approx(20, abs=1e-4)
    assert "1 hours with an accumulation reset" in climate.attrs["conversion"]


def test_crosswalk_matches_nearby_stations_with_the_same_reported_area():
    hdb = gpd.GeoDataFrame(
        {"station_id": ["W05", "W04"], "reported_catchment_area_km2": [20.65, 17.57]},
        geometry=[Point(0, 0), Point(200, 0)],
        crs="EPSG:32740",
    )
    grdc = gpd.GeoDataFrame(
        {"station_id": ["1689200", "1689999"], "reported_catchment_area_km2": [20.65, 17.57]},
        geometry=[Point(800, 0), Point(5000, 0)],
        crs="EPSG:32740",
    )
    pairs = crosswalk(hdb, grdc)
    assert pairs.to_dict("records") == [{"grdc_station_id": "1689200", "station_id": "W05", "coordinate_offset_m": 800}]


def test_full_years_keep_complete_november_to_october_years():
    from water.diagnostics import _full_years, _hydrological_year

    months = pd.date_range("2000-11-01", "2002-03-01", freq="MS")
    table = pd.DataFrame({"swio": 1.0, "observed": 2.0}, index=months)
    full = _full_years(table)
    assert full.index.min() == pd.Timestamp("2000-11-01")
    assert full.index.max() == pd.Timestamp("2001-10-01")
    assert set(_hydrological_year(full.index)) == {2001}
