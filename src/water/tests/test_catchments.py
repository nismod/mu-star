import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Point

from water.catchments import flow_tree, gauge_catchments, snap, upstream_cells

CELL_M = 1000


@pytest.fixture
def valley():
    """A valley draining south to one river mouth, ringed by sea and a ridge, with a pit."""
    rows, cols = np.mgrid[0:9, 0:7]
    elevation = 10.0 + (7 - rows) + 3 * abs(cols - 3)
    ridge = (rows == 1) | (rows == 7) | (cols == 1) | (cols == 5)
    elevation[ridge] = 100
    mouth = (7, 3)
    elevation[mouth] = 1
    elevation[4, 3] = 0  # pit below the mouth, which must still drain out
    sea = (rows == 0) | (rows == 8) | (cols == 0) | (cols == 6)
    return np.ma.masked_array(elevation, mask=sea), mouth


def test_priority_flood_drains_pit_to_mouth(valley):
    dem, mouth = valley
    receiver, order = flow_tree(dem)
    count = upstream_cells(receiver, order).reshape(dem.shape)
    # The 5 x 3 valley floor and the mouth itself, including the pit.
    assert count[mouth] == 16
    assert len(order) == dem.count()
    land = np.flatnonzero(~dem.mask.ravel())
    position = np.empty(dem.size, dtype=int)
    position[order] = np.arange(len(order))
    has_receiver = land[receiver[land] >= 0]
    assert (position[receiver[has_receiver]] < position[has_receiver]).all()


def test_nested_gauges_share_upstream_area(valley):
    dem, _ = valley
    transform = from_origin(0, dem.shape[0] * CELL_M, CELL_M, CELL_M)
    cells = {"lower": (6, 3), "upper": (3, 3)}
    points = [Point((c + 0.5) * CELL_M, (dem.shape[0] - r - 0.5) * CELL_M) for r, c in cells.values()]
    gauges = gpd.GeoDataFrame(
        {"station_id": list(cells), "reported_catchment_area_km2": [15.0, 3.0]}, geometry=points, crs="EPSG:32740"
    )
    catchments = gauge_catchments(dem, transform, "EPSG:32740", gauges, radius_m=0).set_index("station_id")
    lower, upper = catchments.loc["lower"], catchments.loc["upper"]
    assert upper.downstream_station_id == "lower"
    assert lower.downstream_station_id is None
    assert upper.geometry.within(lower.geometry.buffer(1))
    delineated = catchments.delineated_catchment_area_km2.to_numpy()
    assert catchments.geometry.area.div(1e6).to_numpy() == pytest.approx(delineated)
    assert lower.delineated_catchment_area_km2 > upper.delineated_catchment_area_km2


def test_snap_prefers_nearest_cell_close_to_best_match():
    upstream_km2 = np.array([[10, 0.1, 9.5, 0.1, 10]])
    transform = from_origin(0, CELL_M, CELL_M, CELL_M)
    cells, distances = snap([Point(2.5 * CELL_M, 0.5 * CELL_M)], [10], upstream_km2, transform, radius_m=2 * CELL_M)
    assert cells.tolist() == [2]
    assert distances.tolist() == [0]
    cells, _ = snap([Point(2.5 * CELL_M, 0.5 * CELL_M)], [10], upstream_km2, transform, 2 * CELL_M, tolerance=1.01)
    assert cells.tolist() in ([0], [4])


def test_reservoir_outlet_is_the_largest_drainage_on_or_beside_its_water_surface():
    from water.catchments import reservoir_outlets

    upstream = np.ones((4, 7))
    upstream[1, 1] = 4.0  # on the lake
    upstream[1, 2] = 9.0  # the dam, one cell beyond the water's edge
    upstream[:, 6] = 80.0  # a larger river four cells away, beyond the two-cell widening
    regions = np.zeros(upstream.shape, dtype=int)
    regions[0:3, 0:2] = 1
    transform = from_origin(0, 4 * CELL_M, CELL_M, CELL_M)
    outlets, water_km2, distances = reservoir_outlets(
        [Point(4500, 2500)], regions, upstream, transform, max_distance_m=4 * CELL_M
    )
    assert outlets.tolist() == [np.ravel_multi_index((1, 2), upstream.shape)]
    assert water_km2.tolist() == [6.0]
    assert distances.tolist() == [pytest.approx(3 * CELL_M)]
