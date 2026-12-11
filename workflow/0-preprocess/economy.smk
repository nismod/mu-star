"""Economic activity and jobs on the H3 grid, for other parts of the workflow.

The interface between the economics model and its users (land transport
reads jobs per cell as trip destinations). These rules read the pinned BHM
model run (local_econ.model_run) and never trigger a model run: if the run
is missing, they fail on the missing input. Run econ_modelling deliberately.

    BHM model output (pinned run) ──> economic_activity_h3 ──┐
    census Table CA3 ──> economic_employment_by_section ─────┴─> economic_jobs_h3 {zoning}
"""

ECON_JOBS = config["local_econ"]["jobs"]
ECON_OUT = "{data}/processed/economy"


rule economic_activity_h3:
    """
    Sectoral output per H3 cell from the pinned BHM model run, one row per cell.

    Output columns: h3_index (the model's resolution), output_<section>
    (posterior mean of gross output, USD, national accounts year) and
    output_std_<section> (posterior standard deviation) for each modelled
    section (C to S).

    Test with:
    snakemake -c1 data/processed/economy/economic-activity.parquet
    """
    input:
        model_output=model_output,
        code="src/economy/jobs.py",
    output:
        activity=f"{ECON_OUT}/economic-activity.parquet",
    params:
        sections=constraint_settings["industries_to_predict"],
    run:
        from economy.jobs import output_sections, read_model_output

        activity = read_model_output(input.model_output)
        missing = sorted(set(params.sections) - set(output_sections(activity)))
        if missing:
            raise ValueError(f"Model output {input.model_output} has no output for sections {missing}")
        activity.to_parquet(output.activity, index=False)


rule economic_employment_by_section:
    """
    Employment by ISIC section, 2022 census (Table CA3, Republic of Mauritius,
    both sexes). Also writes a reconciliation with the Digest of Labour
    Statistics (Table 1.4) by industry group.

    Test with:
    snakemake -c1 data/processed/economy/employment-by-section.csv
    """
    input:
        census=ECON_JOBS["census_workbook"],
        labour=ECON_JOBS["labour_workbook"],
        code="src/economy/jobs.py",
    output:
        table=f"{ECON_OUT}/employment-by-section.csv",
        reconciliation=f"{ECON_OUT}/employment-by-section-reconciliation.csv",
    params:
        census_sheet=ECON_JOBS["census_sheet"],
        census_total=ECON_JOBS["census_total"],
        labour_sheet=ECON_JOBS["labour_sheet"],
        labour_year=ECON_JOBS["labour_year"],
    run:
        from economy.jobs import build_employment, parse_census_employment, parse_labour_employment, read_sheet

        census = parse_census_employment(read_sheet(input.census, params.census_sheet))
        labour = parse_labour_employment(read_sheet(input.labour, params.labour_sheet), params.labour_year)
        table, reconciliation = build_employment(
            census,
            source="Statistics Mauritius, 2022 Housing and Population Census, Vol VII Economic characteristics, "
            "Table CA3, Republic of Mauritius, both sexes",
            expected_total=params.census_total,
            labour=labour,
            labour_year=params.labour_year,
        )
        table.to_csv(output.table, index=False)
        reconciliation.to_csv(output.reconciliation, index=False)


rule economic_jobs_h3:
    """
    Jobs per H3 cell at the {zoning} resolution: each section's employment
    shared out by the cell's share of the section's modelled output.
    Sections that are not modelled (A, B, T, U) get no jobs; the summary
    lists what was allocated.

    Output columns: h3_index, jobs (all sections), output (all sections,
    USD), jobs_<section> for each allocated section.

    Test with:
    snakemake -c1 data/processed/economy/h3-r8/jobs.parquet
    """
    input:
        activity=rules.economic_activity_h3.output.activity,
        employment=rules.economic_employment_by_section.output.table,
        code="src/economy/jobs.py",
    output:
        jobs=f"{ECON_OUT}/{{zoning}}/jobs.parquet",
        summary=f"{ECON_OUT}/{{zoning}}/jobs-by-section.csv",
    wildcard_constraints:
        zoning=r"h3-r\d+",
    run:
        import pandas as pd

        from economy.jobs import allocate_jobs

        resolution = int(wildcards.zoning.removeprefix("h3-r"))
        employment = pd.read_csv(input.employment).set_index("section")["employment"]
        cells, summary = allocate_jobs(pd.read_parquet(input.activity), employment, resolution)
        cells.to_parquet(output.jobs, index=False)
        summary.to_csv(output.summary, index=False)
