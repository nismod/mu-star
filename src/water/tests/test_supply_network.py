import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import LineString, Point, box

from water.supply_network import validate, zone_basin_shares, zone_positions


def _provenance(rows):
    return [{**row, "source": "test", "notes": None, "decision": None} for row in rows]


@pytest.fixture
def registers():
    reservoirs = pd.DataFrame({"id": ["res_0", "res_1"], "name": ["Lake", "Dam"]})
    plants = pd.DataFrame({"id": ["wtw_0"], "name": ["Works"]})
    return reservoirs, plants


@pytest.fixture
def tables():
    return {
        "zones": pd.DataFrame(
            _provenance(
                [
                    {"zone": "town", "label": "Town", "digest_name": "Town", "cwa_zone_code": "A", "pipe_file": "a"},
                    {"zone": "farm", "label": "Farm", "digest_name": "Farm", "cwa_zone_code": "B", "pipe_file": "b"},
                ]
            )
        ),
        "plant-intakes": pd.DataFrame(
            _provenance(
                [
                    {
                        "plant_id": "wtw_0",
                        "plant_name": "Works",
                        "reservoir_id": "res_0",
                        "reservoir_name": "Lake",
                        "basin_id": None,
                    },
                    {
                        "plant_id": "wtw_0",
                        "plant_name": "Works",
                        "reservoir_id": None,
                        "reservoir_name": None,
                        "basin_id": "A",
                    },
                ]
            )
        ),
        "plant-zones": pd.DataFrame(_provenance([{"plant_id": "wtw_0", "plant_name": "Works", "zone": "town"}])),
        "transfers": pd.DataFrame(
            _provenance(
                [
                    {
                        "transfer": "canal",
                        "transfer_name": "Canal",
                        "from_reservoir_id": "res_1",
                        "from_reservoir_name": "Dam",
                        "to_reservoir_id": "res_0",
                        "to_reservoir_name": "Lake",
                        "river_basin_ids": "B",
                        "capacity_m3_per_s": 1.0,
                    }
                ]
            )
        ),
        "non-potable-reservoirs": pd.DataFrame(
            _provenance([{"reservoir_id": "res_1", "reservoir_name": "Dam", "zone": "farm"}])
        ),
    }


def test_valid_network_passes(tables, registers):
    validate(tables, *registers, {"A", "B"}, {"Town", "Farm"})


def test_every_broken_reference_is_reported_together(tables, registers):
    tables["plant-intakes"].loc[0, "reservoir_name"] = "Pond"  # name does not match the id
    tables["plant-intakes"].loc[1, "basin_id"] = "Q"  # unknown basin
    tables["plant-zones"].loc[0, "zone"] = "city"  # unknown zone
    tables["transfers"].loc[0, "source"] = None  # no source
    tables["zones"].loc[1, "digest_name"] = "Fields"  # not a Digest zone
    with pytest.raises(ValueError) as error:
        validate(tables, *registers, {"A", "B"}, {"Town", "Farm"})
    message = str(error.value)
    for expected in [
        "'Lake' in the register, not 'Pond'",
        "unknown basin Q",
        "unknown zone city",
        "transfers.csv: rows without a source",
        "'Fields' is not a Digest Table 40 zone",
    ]:
        assert expected in message


def test_intake_needs_exactly_one_of_reservoir_and_basin(tables, registers):
    tables["plant-intakes"].loc[1, "reservoir_id"] = "res_1"
    tables["plant-intakes"].loc[1, "reservoir_name"] = "Dam"
    with pytest.raises(ValueError, match="exactly one of reservoir_id and basin_id"):
        validate(tables, *registers, {"A", "B"}, {"Town", "Farm"})


def test_basins_are_shared_by_pipe_length_and_empty_basins_take_the_nearest_zone():
    crs = "EPSG:32740"
    basins = gpd.GeoDataFrame(
        {"basin_id": ["A", "B", "C"]},
        geometry=[box(0, 0, 1000, 1000), box(1000, 0, 2000, 1000), box(2000, 0, 3000, 1000)],
        crs=crs,
    ).set_index("basin_id")
    pipes = gpd.GeoDataFrame(
        {"zone": ["town", "farm", "farm"]},
        geometry=[
            LineString([(100, 500), (1400, 500)]),
            LineString([(1400, 600), (1800, 600)]),
            LineString([(500, 900), (600, 900)]),
        ],
        crs=crs,
    )
    zones = pd.DataFrame({"zone": ["town", "farm"], "cwa_zone_code": ["A", "B"]})
    service = gpd.GeoDataFrame(
        {"Zone": ["A", "B", "B"], "Capacity": ["100 m³", "Disused", "50 m³"]},
        geometry=[Point(200, 200), Point(1500, 200), Point(1600, 200)],
        crs=crs,
    )
    shares = zone_basin_shares(pipes, basins, service, zones).set_index(["basin_id", "zone"])
    # Basin A: 900 m of town pipe and 100 m of farm pipe.
    assert shares.share[("A", "town")] == pytest.approx(0.9)
    assert shares.share[("A", "farm")] == pytest.approx(0.1)
    # Basin B: 400 m of town pipe and 400 m of farm pipe.
    assert shares.share[("B", "town")] == pytest.approx(0.5)
    # Basin C has no pipe: the nearest is farm's, ending 200 m away.
    assert shares.loc[("C", "farm")].tolist()[1:] == ["nearest pipe", 1.0, 0]
    # Disused service reservoirs are not counted.
    assert shares.service_reservoirs[("B", "farm")] == 1
    assert shares.service_reservoirs[("A", "town")] == 1


def test_zone_position_is_the_length_weighted_pipe_centroid():
    pipes = gpd.GeoDataFrame(
        {"zone": ["town", "town"]},
        geometry=[LineString([(0, 0), (300, 0)]), LineString([(1000, 0), (1100, 0)])],
        crs="EPSG:32740",
    )
    zones = pd.DataFrame({"zone": ["town"], "label": ["Town"]})
    point = zone_positions(pipes, zones).geometry.iloc[0]
    assert (point.x, point.y) == pytest.approx(((150 * 300 + 1050 * 100) / 400, 0))
