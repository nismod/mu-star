"""Road network of one island from the provided data (transport-data item 11).

Reads the snapshot's road lines and writes layer "edges" in the item 11
schema (see transport.provided.roads_from_provided), and a summary JSON:
edges and km by class, what was not drivable, and the connected components
dropped.
"""

import json
from pathlib import Path

import click
import geopandas

from transport import open_osm, provided


@click.command()
@click.option("--roads", required=True, help="provided road lines (any format geopandas reads)")
@click.option("--crs-metric", required=True, help="metric CRS for the summary lengths")
@click.option("--output", required=True, help="roads.gpkg")
@click.option("--summary", required=True, help="summary JSON")
def main(roads, crs_metric, output, summary):
    raw = geopandas.read_file(roads)
    edges, dropped = provided.roads_from_provided(raw)
    stats = open_osm.road_summary(edges, crs_metric)
    stats.update({"source": roads, "source_lines": len(raw), **dropped})
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    edges.to_file(output, layer="edges", driver="GPKG")
    Path(summary).write_text(json.dumps(stats, indent=2))
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
