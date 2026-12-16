"""Join economic output to utility catchments, then map it.

    BHM model output (pinned run) ──> econ_utilities ──> econ_utilities_plots
    utility assets, road network ─────┘      (tables)         (figures)
"""

from economy import (
    UTILITIES_TABLES,
    cppRosm_edges_path,
    cppRosm_nodes_path,
    econ_utilities_data_folder,
    econ_utilities_folder,
    main_roads,
    roads_path,
    substations_path,
    utility_full_plots,
    utility_plot_limits,
    voronoids_fig_path,
    wtp_path,
    wwtp_path,
)

rule econ_utilities:
    """Assign road nodes and model cells to the catchments of utility assets (tables only)."""
    input:
        # The pinned model run (local_econ.model_run); never triggers a model run.
        output_path=model_output,
        wtp=wtp_path,
        wwtp=wwtp_path,
        nodes=cppRosm_nodes_path,
        edges=cppRosm_edges_path,
        substations=substations_path,
        code="src/economy/utilities.py",
    output:
        tables=expand(f"{econ_utilities_data_folder}/{{table}}", table=UTILITIES_TABLES.values()),
    params:
        main_roads=main_roads,
        directory=econ_utilities_data_folder,
        tables=UTILITIES_TABLES,
    log:
        "logs/econ_utilities.log",
    run:
        from economy.utilities import econ_utilities

        econ_utilities(
            output_path=input.output_path,
            wtp_path=input.wtp,
            wwtp_path=input.wwtp,
            nodes_path=input.nodes,
            edges_path=input.edges,
            substations_path=input.substations,
            main_roads=params.main_roads,
            output_directory=params.directory,
            tables=params.tables,
            log_path=log[0],
        )


rule econ_utilities_plots:
    """Map utility assets, their catchments and the output in each (figures only)."""
    input:
        tables=rules.econ_utilities.output.tables,
        roads=roads_path,
        custom_bounds=rules.econ_catalogue.output.custom_bounds,
        code="src/economy/utilities_plots.py",
    output:
        figures=directory(econ_utilities_folder),
    params:
        data_directory=econ_utilities_data_folder,
        tables=UTILITIES_TABLES,
        country_code=config["local_econ"]["country_code"],
        full_plots=utility_full_plots,
        plot_limits=utility_plot_limits,
        dpi=config["figures"]["dpi"],
        voronoids_fig=voronoids_fig_path,
    run:
        from economy.utilities_plots import econ_utilities_plots

        econ_utilities_plots(
            data_directory=params.data_directory,
            tables=params.tables,
            roads_path=input.roads,
            country_code=params.country_code,
            plot_limits=params.plot_limits,
            full_plots=params.full_plots,
            dpi=params.dpi,
            voronoids_fig=params.voronoids_fig,
            econ_utilities_figs=output.figures,
        )
