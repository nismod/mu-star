"""Baseline and single-asset outage runs for the Port Louis water pilot."""


rule water_port_louis:
    input:
        f"{config.get('data_root', 'data')}/results/water/port-louis",


rule run_port_louis_water:
    input:
        tables=expand("{{data}}/processed/water/port-louis/{table}", table=PORT_LOUIS_TABLES),
        costs="config/water/costs.csv",
        code=["src/water/port_louis.py", "src/water/pilot.py"],
    output:
        directory("{data}/results/water/port-louis"),
    params:
        processed="{data}/processed/water/port-louis",
    shell:
        "python -m water.port_louis run {params.processed:q} {output:q} {input.costs:q}"
