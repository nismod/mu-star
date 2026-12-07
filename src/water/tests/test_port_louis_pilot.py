import pandas as pd
import pytest

from water.pilot import run_case, vmf


@pytest.fixture
def pilot():
    dates = pd.date_range("2024-01-01", periods=3, freq="MS", name="date")
    network = {
        "plants": {"works": {"intake": "dam", "max_flow_m3d": 10}},
        "reservoirs": {"dam": {"basin": "W", "area_fraction": 1, "max_volume_m3": 500, "initial_volume_m3": 100}},
        "transfers": {},
    }
    inflow = pd.DataFrame({"W": dates.days_in_month * 10}, index=dates)
    demand = pd.DataFrame({"surface_m3": inflow.W, "borehole_m3": 0}, index=dates)
    targets = pd.DataFrame({"W": 0}, index=dates)
    costs = {"environmental_mrf": -100, "demand_municipal": -50, "reservoir": -5}
    return network, inflow, demand, targets, costs


@pytest.mark.parametrize("failed_asset", ["dam", "works"])
def test_outage_bypasses_failed_storage_and_recovers(pilot, failed_asset):
    outage = pd.Timestamp("2024-02-01")
    baseline = run_case(*pilot)
    failed = run_case(*pilot, failed_asset, outage)
    assert baseline.unserved_m3.sum() == pytest.approx(0)
    assert failed.unserved_m3.tolist() == pytest.approx([0, 290, 0])
    assert failed.balance_residual_m3.abs().max() < 1e-6
    assert failed.at[outage, "works_m3"] == pytest.approx(0)
    if failed_asset == "dam":
        assert failed.storage_dam_m3.tolist() == pytest.approx([100, 100, 100])
        assert failed.sea_W_m3.tolist() == pytest.approx([0, 290, 0])


def test_vmf_applies_seasonal_fractions_to_calendar_month_rates():
    dates = pd.date_range("2023-01", "2024-12", freq="MS")
    rates = [1, 2, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10] * 2
    volumes = pd.DataFrame({"W": dates.days_in_month * rates}, index=dates)
    assert vmf(volumes).W.tolist() == pytest.approx([0.6, 1.2, *([3] * 10)])


def test_swio_integrates_single_step_depth_over_three_hours(tmp_path):
    import io
    import json
    import tarfile

    import geopandas as gpd
    import numpy as np
    from numcodecs import Zlib
    from shapely.geometry import box

    from water.swio import monthly_runoff_depth, monthly_volumes

    path = tmp_path / "swio.tar"
    crs = "EPSG:32740"
    basins = gpd.GeoDataFrame(geometry=[box(400000, 7760000, 401000, 7761000)], crs=crs, index=["W"])
    time = pd.date_range("2024-02-01", "2024-03-01", freq="3h", inclusive="left")
    codec = Zlib()
    with tarfile.open(path, "w") as tar:

        def add(name, data):
            item = tarfile.TarInfo(f"swio.zarr/3hr/{name}")
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))

        def array(name, values, chunk_name):
            meta = {
                "shape": values.shape,
                "chunks": values.shape,
                "dtype": values.dtype.str,
                "compressor": codec.get_config(),
            }
            add(f"{name}/.zarray", json.dumps(meta).encode())
            add(f"{name}/{chunk_name}", codec.encode(values))

        add(".zattrs", json.dumps({"DT": 6.0, "SF_SURFACE_PHYSICS": 5}).encode())
        add("spatial_ref/.zattrs", json.dumps({"crs_wkt": basins.crs.to_wkt()}).encode())
        array("x", np.array([400500, 401500]), "0")
        array("y", np.array([7760500, 7761500]), "0")
        array("time", time.asi8, "0")
        for name, value in [("SFROFF", 0.006), ("UDROFF", 0.0)]:
            add(f"{name}/.zattrs", b'{"units": "mm"}')
            array(name, np.full((len(time), 2, 2), value), "0.0.0")

    depth = monthly_runoff_depth(path)
    assert depth.surface_runoff_mm.sum(("y", "x")).item() == pytest.approx(4 * 0.006 * 1800 * 8 * 29)
    runoff = monthly_volumes(depth, basins)
    assert runoff.W.tolist() == pytest.approx([10_800 * 8 * 29])
