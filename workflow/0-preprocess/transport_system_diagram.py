"""System diagram of an island's land transport network (transport.plots.system_diagram)."""

import click
import geopandas

from transport.plots import system_diagram


@click.command()
@click.option("--island", required=True)
@click.option("--road-edges", required=True)
@click.option("--metro-stations", required=True)
@click.option("--metro-segments", required=True)
@click.option("--bus-segments", required=True)
@click.option("--bus-stops", required=True)
@click.option("--output", required=True)
def main(island, road_edges, metro_stations, metro_segments, bus_segments, bus_stops, output):
    system_diagram(
        geopandas.read_parquet(road_edges),
        geopandas.read_parquet(metro_stations),
        geopandas.read_parquet(metro_segments),
        island,
        output,
        bus_segments=geopandas.read_parquet(bus_segments),
        bus_stops=geopandas.read_parquet(bus_stops),
    )


if __name__ == "__main__":
    main()
