"""Land transport, part 2 of 2: baseline assignment and single-asset criticality.

DRAFT. Needs the outputs of workflow/0-preprocess/transport_land.smk.

1. Baseline: assign peak-period commuting demand (all modes at once) to the
   multimodal network with transport_flow_model (sequential, capacity constrained,
   so bus and metro capacity binds; roads unconstrained unless configured).
2. Failure sets: one scenario per physical asset that carries baseline flow
   (a road edge together with the bus segments over it, a metro segment, or a
   metro station closure),
   split into a fixed number of batches.
3. Criticality: per batch, transport_flow_model.disrupt reroutes the affected
   flows; we report the changes in journey time, distance and generalised cost,
   and count the isolated trips.
4. Summary: one row per failed asset, joined to its geometry for mapping.

Wildcards:
    {data}    data root
    {island}  "mauritius" or "rodrigues"
    {zoning}  zone system, e.g. "h3-r8"
    {batch}   "batch-0000" ... one per criticality job (count: criticality.n_batches)

Run everything with:
    snakemake -c8 data/out/transport/land/mauritius/h3-r8/central/criticality/asset-criticality.geoparquet
"""

TL_LOSS_SCRIPTS = "workflow/2-losses"
TL_OUT = "{data}/out/transport/land/{island}/{zoning}/{scenario}"
TL_N_BATCHES = int(config["transport_land"]["criticality"]["n_batches"])
TL_BATCHES = [f"batch-{index:04d}" for index in range(TL_N_BATCHES)]


rule transport_baseline_assignment:
    """
    Assign the baseline demand. Writes link flows (by mode), per-path detail
    (needed by disrupt), per-OD journey time / distance / cost, and the demand
    that could not be assigned (bus or metro over capacity, or no path).

    If mode_split.pt_overflow is "car", unassigned bus and metro trips are moved to their
    car centroids and assigned in a second pass.

    Test with:
    snakemake -c1 data/out/transport/land/mauritius/h3-r8/central/baseline/link-flows.parquet
    """
    input:
        links="{data}/processed/transport/{island}/networks/multimodal/{zoning}/{scenario}/links.parquet",
        demand="{data}/processed/transport/{island}/demand/{zoning}/{scenario}/demand-by-mode.parquet",
        metro_fare_stages=tl_island_optional("metro_fare_stages"),
        code=["src/transport/costs.py", "src/transport/fares.py", "src/transport/land.py"],
        script=f"{TL_LOSS_SCRIPTS}/transport_baseline_assignment.py",
    output:
        link_flows=f"{TL_OUT}/baseline/link-flows.parquet",
        paths=f"{TL_OUT}/baseline/paths.parquet",
        od_journeys=f"{TL_OUT}/baseline/od-journeys.parquet",
        unassigned=f"{TL_OUT}/baseline/unassigned.parquet",
        summary=f"{TL_OUT}/baseline/summary.json",
        purpose_shares=f"{TL_OUT}/baseline/purpose-shares.parquet",
        rounds=f"{TL_OUT}/baseline/rounds.parquet",
    params:
        metro_fare_stages=tl_flag("metro-fare-stages"),
    shell:
        """
        python {input.script} --config {TL_CONFIG} \
            --island {wildcards.island} --scenario {wildcards.scenario} \
            --links {input.links} --demand {input.demand} {params.metro_fare_stages} \
            --output-purpose-shares {output.purpose_shares} \
            --output-link-flows {output.link_flows} --output-paths {output.paths} \
            --output-od-journeys {output.od_journeys} --output-unassigned {output.unassigned} \
            --output-summary {output.summary} --output-rounds {output.rounds}
        """


rule transport_failure_sets:
    """
    List the single-asset failure scenarios to evaluate: failure units (from the
    network build) whose links carry baseline flow, filtered by asset type and
    road class from config, each given a batch number.

    Test with:
    snakemake -c1 data/out/transport/land/mauritius/h3-r8/central/criticality/failure-sets.parquet
    """
    input:
        failure_units="{data}/processed/transport/{island}/networks/multimodal/{zoning}/{scenario}/failure-units.parquet",
        link_flows=rules.transport_baseline_assignment.output.link_flows,
        script=f"{TL_LOSS_SCRIPTS}/transport_failure_sets.py",
    output:
        failure_sets=f"{TL_OUT}/criticality/failure-sets.parquet",
    shell:
        """
        python {input.script} --config {TL_CONFIG} \
            --failure-units {input.failure_units} --link-flows {input.link_flows} \
            --output {output.failure_sets}
        """


rule transport_criticality_batch:
    """
    Evaluate one batch of single-asset failure scenarios against the baseline.

    scenario-impacts: one row per failure, with affected / rerouted / shifted /
    isolated trips and the totals of extra person-minutes, person-km, fares and
    cost, split by mode and purpose. Bus detours and skipped stops are
    applied; mode-switch changes are raw.
    od-impacts: one row per scenario and affected OD pair (for drill-down; can
    be large).

    Test with:
    snakemake -c1 data/out/transport/land/mauritius/h3-r8/central/criticality/batches/batch-0000/scenario-impacts.parquet
    """
    input:
        links="{data}/processed/transport/{island}/networks/multimodal/{zoning}/{scenario}/links.parquet",
        paths=rules.transport_baseline_assignment.output.paths,
        link_flows=rules.transport_baseline_assignment.output.link_flows,
        failure_sets=rules.transport_failure_sets.output.failure_sets,
        purpose_shares=rules.transport_baseline_assignment.output.purpose_shares,
        metro_fare_stages=tl_island_optional("metro_fare_stages"),
        code=["src/transport/costs.py", "src/transport/fallback.py", "src/transport/fares.py", "src/transport/land.py"],
        script=f"{TL_LOSS_SCRIPTS}/transport_criticality_batch.py",
    output:
        scenario_impacts=f"{TL_OUT}/criticality/batches/{{batch}}/scenario-impacts.parquet",
        od_impacts=f"{TL_OUT}/criticality/batches/{{batch}}/od-impacts.parquet",
    params:
        metro_fare_stages=tl_flag("metro-fare-stages"),
    shell:
        """
        python {input.script} --config {TL_CONFIG} --batch {wildcards.batch} \
            --island {wildcards.island} --scenario {wildcards.scenario} \
            --links {input.links} --paths {input.paths} --link-flows {input.link_flows} \
            --failure-sets {input.failure_sets} --purpose-shares {input.purpose_shares} \
            {params.metro_fare_stages} \
            --output-scenario-impacts {output.scenario_impacts} --output-od-impacts {output.od_impacts}
        """


rule transport_criticality_summary:
    """
    Gather all batches into one table per failed asset, rank them, and join the
    asset geometry (road edge or metro segment) for mapping and the viewer.

    Test with:
    snakemake -c1 data/out/transport/land/mauritius/h3-r8/central/criticality/asset-criticality.geoparquet
    """
    input:
        scenario_impacts=expand(
            f"{TL_OUT}/criticality/batches/{{batch}}/scenario-impacts.parquet",
            batch=TL_BATCHES,
            allow_missing=True,
        ),
        failure_sets=rules.transport_failure_sets.output.failure_sets,
        road_edges="{data}/processed/transport/{island}/networks/road/edges.geoparquet",
        metro_segments="{data}/processed/transport/{island}/networks/metro/segments.geoparquet",
        metro_stations="{data}/processed/transport/{island}/networks/metro/stations.geoparquet",
        baseline_summary=rules.transport_baseline_assignment.output.summary,
        script=f"{TL_LOSS_SCRIPTS}/transport_criticality_summary.py",
    output:
        table=f"{TL_OUT}/criticality/asset-criticality.csv",
        spatial=f"{TL_OUT}/criticality/asset-criticality.geoparquet",
    shell:
        """
        python {input.script} --config {TL_CONFIG} \
            --failure-sets {input.failure_sets} \
            --road-edges {input.road_edges} --metro-segments {input.metro_segments} \
            --metro-stations {input.metro_stations} \
            --baseline-summary {input.baseline_summary} \
            --output-table {output.table} --output-spatial {output.spatial} \
            {input.scenario_impacts}
        """


rule transport_land_all:
    """
    Run the whole land transport analysis for both islands, default zoning,
    and the default scenarios.

    snakemake -c8 transport_land_all
    """
    input:
        expand(
            "{data}/out/transport/land/{island}/{zoning}/{scenario}/criticality/asset-criticality.geoparquet",
            data=config.get("data_root", "data"),
            island=list(config["transport_land"]["islands"]),
            zoning="h3-r8",
            scenario=config["transport_land"]["default_scenarios"],
        ),
        expand(
            "{data}/processed/transport/{island}/zones/{zoning}/jobs-district-check.csv",
            data=config.get("data_root", "data"),
            island=[i for i, c in config["transport_land"]["islands"].items() if c.get("district_od")],
            zoning="h3-r8",
        ),
