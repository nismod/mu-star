"""Exercise JBA preparation with small rasters, including delivered grid quirks."""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
import xarray as xr
from affine import Affine
from click.testing import CliRunner
from snail import GridDefinition

from damages import jba as jba_inventory
from damages.geozarr import check_coords_match_grid
from damages.tests.conftest import REPO

SCRIPT = REPO / "workflow" / "0-preprocess" / "flood_prepare_jba.py"
SPEC = importlib.util.spec_from_file_location("flood_prepare_jba", SCRIPT)
jba = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = jba
SPEC.loader.exec_module(jba)

TRANSFORM = Affine(0.1, 0, 57, 0, -0.1, -19)
BOUNDS = (57.15, -19.45, 57.65, -19.05)
NODATA = np.finfo("float32").min


def write_raster(path, transform=TRANSFORM, shape=(6, 8), value=1, crs="EPSG:4326"):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.full(shape, value, dtype="float32")
    data[1, 2] = 0
    data[2, 3] = NODATA
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        count=1,
        height=shape[0],
        width=shape[1],
        dtype="float32",
        crs=crs,
        transform=transform,
        nodata=NODATA,
    ) as dst:
        dst.write(data, 1)
        dst.update_tags(1, UNITS="m")
    return data


def write_delivery(root, subperil):
    spec = jba_inventory.SUBPERILS[subperil]
    folder, code = spec.folder, spec.code
    for case, level in enumerate(spec.parameter.levels):
        token = "" if case == 0 else f"_GMSLR{level}cm" if subperil == "coastal" else f"_GWL{level}"
        for rp in reversed(jba.RETURN_PERIODS):
            path = root / folder / f"{code}{token}" / f"MU_202604_{code}_U{token}_RP{rp}_RD_30m_4326.tif"
            transform, shape = TRANSFORM, (6, 8)
            if case == 0 and rp == 500:
                # A larger, offset pluvial-style footprint.
                transform, shape = TRANSFORM * Affine.translation(-1, -1), (8, 10)
            elif case > 0:
                # Climate maps have slightly different serialized origins.
                transform = Affine(0.1, 0, 57 + 1e-12, 0, -0.1, -19 - 1e-12)
            write_raster(path, transform, shape, value=(case + 1) * rp / 100)
    # Sidecars and overviews are not source rasters.
    Path(str(path) + ".ovr").touch()
    Path(str(path) + ".aux.xml").touch()


@pytest.mark.parametrize("subperil", ["fluvial", "pluvial", "coastal"])
def test_prepare_native_pixels_and_geozarr(tmp_path, subperil):
    incoming = tmp_path / "incoming"
    write_delivery(incoming, subperil)
    inventory = jba_inventory.discover_rasters(incoming, subperil)
    assert len(inventory) == 30
    assert list(inventory) == sorted(inventory)
    output = tmp_path / "out.zarr"
    result = CliRunner().invoke(
        jba.main,
        [
            "--input-dir",
            str(incoming),
            "--subperil",
            subperil,
            "--bounds",
            *map(str, BOUNDS),
            "--output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    with xr.open_zarr(output, consolidated=False) as ds:
        parameter = jba_inventory.SUBPERILS[subperil].parameter
        dimension = parameter.name
        assert set(ds.data_vars) == {"inundation_depth"}
        assert ds.inundation_depth.dims == (dimension, "return_period", "y", "x")
        assert ds.inundation_depth.dtype == np.float32
        assert ds.inundation_depth.attrs["units"] == "m"
        np.testing.assert_array_equal(ds[dimension], parameter.levels)
        np.testing.assert_array_equal(ds.return_period, jba.RETURN_PERIODS)
        assert ds.sizes["x"] == 6 and ds.sizes["y"] == 5
        assert ds.inundation_depth.encoding["chunks"] == (1, 1, 5, 6)
        grid = GridDefinition.from_geozarr_attrs(ds.attrs)
        check_coords_match_grid(ds.x.values, ds.y.values, grid)
        assert ds.attrs["source"] == "JBA"
        assert len(ds.attrs["source_files"]) == 30
        # Every retained pixel must be identical to its source, including masks.
        for (level, rp), path in inventory.items():
            with rasterio.open(path) as src:
                rows, cols = rasterio.transform.rowcol(src.transform, *np.meshgrid(ds.x.values, ds.y.values))
                rows = np.asarray(rows).reshape(ds.sizes["y"], ds.sizes["x"])
                cols = np.asarray(cols).reshape(ds.sizes["y"], ds.sizes["x"])
                source = src.read(1, masked=True).filled(np.nan)
                expected = np.full((ds.sizes["y"], ds.sizes["x"]), np.nan, dtype="float32")
                valid = (rows >= 0) & (rows < src.height) & (cols >= 0) & (cols < src.width)
                expected[valid] = source[rows[valid], cols[valid]]
            np.testing.assert_array_equal(ds.inundation_depth.sel({dimension: level, "return_period": rp}), expected)
        baseline = ds.inundation_depth.isel({dimension: 0, "return_period": 0})
        assert baseline.values[1, 1] == 0
        assert np.isnan(baseline.values[2, 2])
