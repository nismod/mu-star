"""Metro Express stations, lines and station order from the provided data (items 15-17).

Reads the snapshot's track sections, station points and curated station
order (line-stations.csv), checks that every station is near its line and
in order along it, and writes metro_stations.gpkg, metro_lines.gpkg and
metro_line_stations.csv.
"""

from pathlib import Path

import click
import geopandas
import pandas as pd

from transport import provided


@click.command()
@click.option("--sections", required=True, help="track sections, station to station (rows referred to by order)")
@click.option("--stations", required=True, help="station points with a Name column")
@click.option("--line-stations", required=True, help="curated station order (line-stations.csv)")
@click.option("--crs-metric", required=True)
@click.option("--output-stations", required=True)
@click.option("--output-lines", required=True)
@click.option("--output-line-stations", required=True)
def main(sections, stations, line_stations, crs_metric, output_stations, output_lines, output_line_stations):
    order = pd.read_csv(line_stations, dtype={"station_id": str, "line_id": str, "segments_to_next": str})
    out_stations, out_lines, out_order = provided.metro_from_provided(
        geopandas.read_file(sections), geopandas.read_file(stations), order, crs_metric
    )
    Path(output_stations).parent.mkdir(parents=True, exist_ok=True)
    out_stations.to_file(output_stations, driver="GPKG")
    out_lines.to_file(output_lines, driver="GPKG")
    out_order.to_csv(output_line_stations, index=False)
    km = out_lines.to_crs(crs_metric).length / 1000.0
    for line_id, length in zip(out_lines["line_id"], km):
        print(f"{line_id}: {(out_order['line_id'] == line_id).sum()} stations, {length:.1f} km")


if __name__ == "__main__":
    main()
