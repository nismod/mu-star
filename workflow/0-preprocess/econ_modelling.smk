"""Run the global BHM model for a prepared Mauritius model run."""

from economy import CATALOGUE_ROOT, OUTPUT_ROOT

# The run that downstream rules read: a label (normally the date the run was
# started) for one folder below the model folder. globdata-run names its
# folder with a timestamp; econ_modelling renames it to this label.
model_run = config["local_econ"]["model_run"]
model_run_directory = f"{model_directory}/{model_run}"
model_output = f"{model_run_directory}/{config['local_econ']['country_code']}_output.parquet"


rule econ_modelling:
    """
    Run the BHM dispatcher after model setup and catalogue inputs are ready.

    Takes hours and needs the private globdata package. Downstream rules read
    model_output directly and never trigger this rule: run it deliberately.

    Run with:
    snakemake -c8 data/processed/socio-economic/bhm/models/<model_name>/<model_run>/.globdata-run-complete
    """
    input:
        model_params=rules.econ_model_setup.output.model_params,
        job_index=rules.econ_model_setup.output.job_index,
        constraint_table=rules.preprocess_local_econ.output.table,
        custom_bounds=rules.econ_catalogue.output.custom_bounds,
        catalogue_layers=rules.econ_catalogue.output.layers,
    output:
        complete=touch(f"{model_run_directory}/.globdata-run-complete"),
    params:
        output_root=OUTPUT_ROOT,
        catalogue_root=CATALOGUE_ROOT,
        model_name=model_name,
        model_directory=model_directory,
        model_run=model_run,
    log:
        f"logs/{model_name}_{model_run}_run.log",
    run:
        from economy.model_setup import run_model

        run_model(
            model_name=params.model_name,
            model_directory=params.model_directory,
            model_run=params.model_run,
            output_root=params.output_root,
            catalogue_root=params.catalogue_root,
            log_path=log[0],
        )
