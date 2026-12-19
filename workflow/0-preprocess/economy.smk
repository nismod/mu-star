"""Jobs per H3 cell, from the economics workflow.

STUB on this branch. The real rules are on feat/econ-connections
(workflow/0-preprocess/economy.smk there): they read the pinned BHM model
run and share out 2022 census employment by section (Table CA3) by each
cell's share of the section's modelled output. Take that version when the
branches are merged; the rule name and output are the same.
"""


rule economic_jobs_h3:
    """
    Jobs per H3 cell at the {zoning} resolution.

    Output schema: one row per cell.
        h3_index        str, H3 cell id at the {zoning} resolution (e.g. h3-r8)
        jobs            float, jobs in all sections (2022 census employment)
        output          float, modelled output in all sections (USD)
        jobs_<section>  float, jobs in each ISIC section with modelled output
                        (C to S; A, B, T and U have no jobs)

    Test with:
    snakemake -c1 data/processed/economy/h3-r8/jobs.parquet
    """
    output:
        jobs="{data}/processed/economy/{zoning}/jobs.parquet",
        summary="{data}/processed/economy/{zoning}/jobs-by-section.csv",
    shell:
        """
        echo "economic_jobs_h3 is a stub on this branch: merge feat/econ-connections" >&2
        exit 1
        """
