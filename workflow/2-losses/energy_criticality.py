"""Write the N-1 criticality tables of a network (see energy.criticality)."""

import logging
from pathlib import Path

import click

from energy.criticality import DEFAULT_GRID_FORMING_CARRIERS, DEFAULT_MAX_RADIAL_LINE_VOLTAGE_KV, build_criticality


@click.command()
@click.option("--network", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--substation-weights", "substation_weights", required=True, type=click.Path(exists=True, path_type=Path))
@click.option("--node-weights", "node_weights", required=True, type=click.Path(exists=True, path_type=Path))
@click.option("--demand-levels", "demand_levels", required=True, type=click.Path(exists=True, path_type=Path))
@click.option("--output-dir", "output_dir", required=True, type=click.Path(file_okay=False, path_type=Path))
@click.option("--line-circuits", "line_circuits", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--line-type",
    "line_types",
    type=(int, str),
    multiple=True,
    help="A design voltage (kV) and the PyPSA line type of one circuit; repeat for each design voltage.",
)
@click.option(
    "--max-radial-line-voltage-kv",
    "max_radial_line_voltage_kv",
    type=float,
    default=DEFAULT_MAX_RADIAL_LINE_VOLTAGE_KV,
    show_default=True,
    help="Lines above this voltage, and the transformers between them, form the transmission network in meshed "
    "operation (power flow); the lines and transformers at or below it form the distribution network in radial "
    "operation (connectivity).",
)
@click.option(
    "--grid-forming-carrier",
    "grid_forming_carriers",
    multiple=True,
    default=DEFAULT_GRID_FORMING_CARRIERS,
    show_default=True,
    help="A carrier of the plants that can supply a part of the network cut off from the rest; repeat for each.",
)
def main(
    network,
    substation_weights,
    node_weights,
    demand_levels,
    output_dir,
    line_circuits,
    line_types,
    max_radial_line_voltage_kv,
    grid_forming_carriers,
):
    logging.basicConfig(format="%(levelname)s: %(message)s", level=logging.WARNING)
    for name in ("pypsa", "linopy"):
        logging.getLogger(name).setLevel(logging.ERROR)
    outputs = build_criticality(
        network_path=network,
        substation_weights_path=substation_weights,
        node_weights_path=node_weights,
        demand_levels_path=demand_levels,
        output_dir=output_dir,
        line_circuits_path=line_circuits,
        line_types=dict(line_types) or None,
        max_radial_line_voltage_kv=max_radial_line_voltage_kv,
        grid_forming_carriers=tuple(grid_forming_carriers),
    )
    click.echo(f"wrote {outputs.metadata.parent}")


if __name__ == "__main__":
    main()
