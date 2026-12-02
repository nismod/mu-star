"""Energy criticality: the unmet demand when one substation, transmission line, transformer or power plant fails.

compute_energy_criticality analyses the network named in its paths ({network}), with demand shares
from workflow/0-preprocess/energy.smk and, if set, two tables in the incoming folder (line circuits,
substation names; on Mauritius read from the CEB network map). The target rule
build_energy_criticality asks for the tables of the network set by criticality.network, in the data
folder set by data_root, so `snakemake -c1 build_energy_criticality` runs it. Settings are under
criticality in config/energy/energy.yaml; the method is in src/energy/criticality.py and
docs/src/infrastructure-energy.md.
"""

from energy.paths import results_name

CRITICALITY = ENERGY.get("criticality", {})
# Optional tables, as paths in the incoming folder.
CRITICALITY_TABLES = {
    name: f"{INCOMING_DIR}/{CRITICALITY[name]}" for name in ("line_circuits", "substation_names") if CRITICALITY.get(name)
}
# The network of the usual run: the name set by criticality.network, with the region added.
CRITICALITY_NETWORK = f"{CRITICALITY.get('network', 'inferred-provided')}-{REGION_SLUG}"
# Results of the model-data pack: 20261012-model-data gives 20261012-results.
CRITICALITY_DIR = f"{{data}}/results/energy/{results_name(ENERGY)}/criticality/{{network}}"


def criticality_table_options(wildcards, input):
    """Return the command-line options that pass the optional tables."""
    return " ".join(f"--{name.replace('_', '-')} {shlex.quote(input[name])}" for name in CRITICALITY_TABLES)


rule compute_energy_criticality:
    """
    Fail each substation, transmission line, transformer and power plant of a network in turn,
    solve a linear power flow on the lines and transformers above max_radial_line_voltage_kv, and
    record the unmet demand at peak (MW) and per day of outage (MWh, at average demand).

    Test with:
    snakemake -c1 data/results/energy/<date>-results/criticality/inferred-provided-mauritius-rodrigues/criticality.csv
    """
    wildcard_constraints:
        network=r"[^/]+",
    input:
        network=f"{NETWORKS_DIR}/{{network}}/{{network}}.nc",
        substation_weights=f"{DEMAND_DIR}/{{network}}/service_weights_substations.csv",
        demand_levels=f"{DEMAND_DIR}/{{network}}/demand_levels.csv",
        script=ancient("workflow/2-losses/energy_criticality.py"),
        **CRITICALITY_TABLES,
    output:
        criticality=f"{CRITICALITY_DIR}/criticality.csv",
        by_area=f"{CRITICALITY_DIR}/criticality_by_area.csv",
        line_ratings=f"{CRITICALITY_DIR}/line_ratings.csv",
        metadata=f"{CRITICALITY_DIR}/metadata.json",
    params:
        output_dir=CRITICALITY_DIR,
        tables=criticality_table_options,
        line_types=" ".join(
            f"--line-type {int(kv)} {shlex.quote(str(line_type))}"
            for kv, line_type in CRITICALITY.get("line_types", {}).items()
        ),
        max_radial_line_voltage_kv=CRITICALITY.get("max_radial_line_voltage_kv", 35),
        s_max_pu=CRITICALITY.get("s_max_pu", 1.0),
        island_carriers=" ".join(
            f"--island-carrier {shlex.quote(str(carrier))}"
            for carrier in CRITICALITY.get("island_carriers", [])
        ),
    shell:
        """
        python {input.script:q} \
            --network {input.network:q} \
            --substation-weights {input.substation_weights:q} \
            --demand-levels {input.demand_levels:q} \
            --output-dir {params.output_dir:q} \
            {params.tables} \
            {params.line_types} \
            --max-radial-line-voltage-kv {params.max_radial_line_voltage_kv} \
            --s-max-pu {params.s_max_pu} \
            {params.island_carriers}
        """


rule build_energy_criticality:
    """
    Build the criticality tables of the network set by criticality.network (inferred-provided-<region>
    by default), in the data folder set by data_root (data/ by default).

    Run with:
    snakemake -c1 build_energy_criticality
    """
    input:
        expand(rules.compute_energy_criticality.output, data=ENERGY_DATA_ROOT, network=CRITICALITY_NETWORK),
