"""Plots of modelled economic output and the jobs allocated from it.

Reads only the economy interface (economy.smk), never the model run, so it
runs without globdata or the catalogue.

Test with:
snakemake -c1 figures/economic/output-and-jobs/h3-r8
"""

from economy import econ_figures_folder, utility_plot_limits


rule plot_economic_output_and_jobs:
    """Maps of output and jobs per cell, output by section, and how concentrated both are."""
    input:
        activity="data/processed/economy/economic-activity.parquet",
        jobs="data/processed/economy/{zoning}/jobs.parquet",
        summary="data/processed/economy/{zoning}/jobs-by-section.csv",
        code="src/economy/plots.py",
    output:
        figures=directory(f"{econ_figures_folder}/output-and-jobs/{{zoning}}"),
    wildcard_constraints:
        zoning=r"h3-r\d+",
    params:
        dpi=config["figures"]["dpi"],
        limits=utility_plot_limits,
    run:
        from economy.plots import plot_output_and_jobs

        plot_output_and_jobs(
            input.activity, input.jobs, input.summary, output.figures, dpi=params.dpi, limits=params.limits
        )
