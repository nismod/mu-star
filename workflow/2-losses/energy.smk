"""Energy criticality: the unmet demand when each component of a network is failed individually in turn (N-1).

The rule build_energy_criticality analyses the network named in its paths ({network}), with demand shares from
workflow/0-preprocess/energy.smk and, if set, the line circuits table in the incoming folder (on Mauritius, read
from the CEB network map). It fails each substation, transmission line, transmission transformer and plant and solves a
linear optimal power flow on the lines and transformers above max_radial_line_voltage_kv (src/energy/criticality.py),
and fails each line and transformer of the distribution network, at or below it, from the connectivity of the network
(src/energy/connectivity.py). Ask for the tables by path, for example
data/results/energy/<date>-results/criticality/inferred-provided-mauritius-rodrigues/criticality.csv.

Settings are under criticality in config/energy/energy.yaml; the method is in docs/src/infrastructure-energy.md.
"""

from energy.paths import results_name

# The optional line circuits table, as a path in the incoming folder.
LINE_CIRCUITS = (
    {"line_circuits": f"{INCOMING_DIR}/{CRITICALITY['line_circuits']}"} if CRITICALITY.get("line_circuits") else {}
)
# Results of the model-data pack: 20261012-model-data gives 20261012-results.
CRITICALITY_DIR = f"{{data}}/results/energy/{results_name(ENERGY)}/criticality/{{network}}"


rule build_energy_criticality:
    """
    Fail each component of the network individually in turn (N-1) and record the unmet demand at peak (MW) and per
    day of outage (MWh, at average demand): each substation, transmission line, transmission transformer and plant
    by a linear optimal power flow on the lines and transformers above max_radial_line_voltage_kv, and each line and
    transformer of the distribution network, at or below it, from the connectivity of the network, in radial
    operation without switching.

    Test with:
    snakemake -c1 data/results/energy/<date>-results/criticality/inferred-provided-mauritius-rodrigues/criticality.csv
    """
    wildcard_constraints:
        network=r"[^/]+",
    input:
        network=f"{NETWORKS_DIR}/{{network}}/{{network}}.nc",
        substation_weights=f"{DEMAND_DIR}/{{network}}/service_weights_substations.csv",
        node_weights=f"{DEMAND_DIR}/{{network}}/service_weights_nodes.csv",
        demand_levels=f"{DEMAND_DIR}/{{network}}/demand_levels.csv",
        script=ancient("workflow/2-losses/energy_criticality.py"),
        **LINE_CIRCUITS,
    output:
        criticality=f"{CRITICALITY_DIR}/criticality.csv",
        by_area=f"{CRITICALITY_DIR}/criticality_by_area.csv",
        line_ratings=f"{CRITICALITY_DIR}/line_ratings.csv",
        metadata=f"{CRITICALITY_DIR}/metadata.json",
    params:
        output_dir=CRITICALITY_DIR,
        line_circuits=lambda wildcards, input: " ".join(
            f"--line-circuits {shlex.quote(input[name])}" for name in LINE_CIRCUITS
        ),
        line_types=" ".join(
            f"--line-type {int(kv)} {shlex.quote(str(line_type))}"
            for kv, line_type in CRITICALITY.get("line_types", {}).items()
        ),
        max_radial_line_voltage_kv=MAX_RADIAL_LINE_VOLTAGE_KV,
        grid_forming_carriers=" ".join(
            f"--grid-forming-carrier {shlex.quote(str(carrier))}"
            for carrier in CRITICALITY.get("grid_forming_carriers", [])
        ),
    shell:
        """
        python {input.script:q} \
            --network {input.network:q} \
            --substation-weights {input.substation_weights:q} \
            --node-weights {input.node_weights:q} \
            --demand-levels {input.demand_levels:q} \
            --output-dir {params.output_dir:q} \
            {params.line_circuits} \
            {params.line_types} \
            --max-radial-line-voltage-kv {params.max_radial_line_voltage_kv} \
            {params.grid_forming_carriers}
        """
