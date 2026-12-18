"""Check jobs per district against the census workplace totals (Table CA27).

Jobs come from the economics workflow (economic_jobs_h3), scaled to the
island's employed residents in transport_zones. CA27 gives the employed
population by district of workplace (its columns). The comparison is of
shares, district by district; districts outside the tolerance are flagged
and printed as a warning. It checks the jobs from the economics model
(`jobs_model`, before any scaling to district workplaces in transport_zones).

Output (csv): district, jobs, census_workplaces, jobs_share, census_share,
share_ratio, flagged.
"""

import click
import geopandas
import pandas as pd

from transport.census import compare_jobs_by_district
from transport.land import read_config


@click.command()
@click.option("--zones", required=True)
@click.option("--district-od", required=True, help="census CA27 district OD")
@click.option("--config", "config_path", default="config/transport/transport.yaml")
@click.option("--output", required=True)
def main(zones, district_od, config_path, output):
    cfg = read_config(config_path)
    tolerance = cfg["jobs"]["district_check_tolerance"]
    zones = geopandas.read_parquet(zones)
    column = "jobs_model" if "jobs_model" in zones else "jobs"
    table = compare_jobs_by_district(zones, pd.read_parquet(district_od), tolerance, column=column)
    table.to_csv(output, index=False)
    flagged = table[table["flagged"]]
    if not flagged.empty:
        names = cfg["districts"]
        listed = ", ".join(f"{names.get(d, d)} ({r:.2f})" for d, r in zip(flagged["district"], flagged["share_ratio"]))
        click.echo(f"WARNING: jobs share differs from census workplaces by more than x{tolerance}: {listed}", err=True)


if __name__ == "__main__":
    main()
