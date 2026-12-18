"""Calculate direct damages to splits and assets of one layer, for one hazard.

For each asset type in the layer, look up vulnerability, damage curves and
costs from the damage configuration workbook, then sample damages with snail
across all hazard scenarios and return periods (see ``damages.calculate``).
Writes a Zarr store with ``split``, ``asset`` and ``asset_type`` groups (see
``damages.output``).

Asset types that are not vulnerable to the hazard's intensity metric get zero
damage. Asset types missing from the workbook, or vulnerable but missing
curves or costs, get NaN damage and a warning (or an error with ``--strict``).
Scenarios for which the hazard has no data anywhere on its grid get NaN
damage.

Example:

    python workflow/1-damage/damage_calculate.py \\
        --splits split.gpq \\
        --intensity intensity.zarr \\
        --hazard-data example/processed/hazard/rp/peril-flood/subperil-coastal.zarr \\
        --layer road \\
        --damage-config example/config/asset-type-cost-curves.xlsx \\
        --hazard coastal_aqueduct \\
        --n-samples 1000 --quantile 0.05 --quantile 0.5 --quantile 0.95 --seed 1 \\
        --output damage.zarr
"""

import json
import logging
import warnings

import click
import numpy as np
import pandas as pd
import xarray as xr
import zarr
from snail.io import read_split_dataset

from damages.calculate import ASSET_ID, RETURN_PERIOD, SPLIT, damage_model, sample_damages
from damages.config import read_damage_config
from damages.output import ASSET, ASSET_TYPE, combine, filled, finish
from damages.plan import CALCULATED, NOT_CONFIGURED, NOT_VULNERABLE, AssetTypePlan, plan_asset_type
from damages.quantity import split_quantity

# Snakemake writes a .snakemake_timestamp file in directory outputs, which zarr reports when opening the store
warnings.filterwarnings("ignore", message=r"Object at \.snakemake_timestamp is not recognized")

INTENSITY = "intensity"


def missing_scenarios(hazard_path: str, variable: str) -> xr.DataArray:
    """Scenarios (combinations of hazard dimensions other than return period) with no data on the grid."""
    hazard = xr.open_zarr(hazard_path, consolidated=False)
    y_dim, x_dim = hazard.attrs.get("spatial:dimensions", ["y", "x"])
    has_data = hazard[variable].notnull().any([y_dim, x_dim]).any(RETURN_PERIOD).compute()
    return ~has_data.drop_vars([c for c in has_data.coords if c not in has_data.dims])


@click.command()
@click.option("--splits", "splits_path", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--intensity", "intensity_path", required=True, type=click.Path(exists=True))
@click.option("--hazard-data", "hazard_path", required=True, type=click.Path(exists=True), help="Hazard Zarr store")
@click.option(
    "--layer", "layer_name", required=True, help="Layer name, to key each asset's random draws within the layer"
)
@click.option("--damage-config", "config_path", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--hazard", required=True, help="Hazard key, as listed on the 'hazard' sheet of the damage config")
@click.option("--n-samples", default=10000, show_default=True, type=int)
@click.option("--quantile", "quantiles", multiple=True, type=float, default=(0.05, 0.5, 0.95), show_default=True)
@click.option("--seed", required=True, type=click.IntRange(0, 2**64 - 1))
@click.option("--hazard-cv", default=0.0, show_default=True, type=float)
@click.option("--eta-sd", default=0.0, show_default=True, type=float)
@click.option("--strict/--no-strict", default=False, help="Fail on asset types with incomplete configuration")
@click.option("--threads", default=1, show_default=True, type=int, help="Threads to sample damages with")
@click.option("--output", "output_path", required=True, type=click.Path())
def main(
    splits_path,
    intensity_path,
    hazard_path,
    layer_name,
    config_path,
    hazard,
    n_samples,
    quantiles,
    seed,
    hazard_cv,
    eta_sd,
    strict,
    threads,
    output_path,
):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    quantiles = sorted(quantiles)
    config = read_damage_config(config_path)
    metric = config.intensity_metric(hazard)

    # Raises if the file and store were not written together
    splits, values = read_split_dataset(splits_path, intensity_path)
    splits = pd.DataFrame(splits.drop(columns=splits.geometry.name))
    intensity = values[INTENSITY].load()
    if RETURN_PERIOD not in intensity.dims:
        raise click.ClickException(f"Hazard intensity in {intensity_path} has no {RETURN_PERIOD!r} dimension")
    intensity = intensity.drop_vars([c for c in intensity.coords if SPLIT in intensity[c].dims and c != ASSET_ID])
    scenario_dims = [d for d in intensity.dims if d not in (SPLIT, RETURN_PERIOD)]
    missing = missing_scenarios(hazard_path, intensity.attrs["hazard_variable"])
    like = intensity.isel({SPLIT: 0}, drop=True) if len(splits) else intensity.sum(SPLIT)

    asset_type_of_split = splits.asset_type.astype(str).to_numpy()
    asset_id_of_split = splits[ASSET_ID].astype(str).to_numpy()
    asset_ids, n_splits_of_asset = np.unique(asset_id_of_split, return_counts=True)
    asset_type_of_asset = pd.Series(asset_type_of_split, index=asset_id_of_split).groupby(level=0).first()
    asset_types = sorted(set(asset_type_of_split))
    intensity = intensity.assign_coords({ASSET_ID: (SPLIT, asset_id_of_split)})

    parts = {SPLIT: [], ASSET: [], ASSET_TYPE: []}
    status, currency, n_assets, run_metadata = {}, {}, {}, {}
    for asset_type in asset_types:
        split_pos = np.flatnonzero(asset_type_of_split == asset_type)
        assets_of_type = np.unique(asset_id_of_split[split_pos])
        n_assets[asset_type] = len(assets_of_type)

        plan = plan_asset_type(config, asset_type, metric)
        if plan.status == CALCULATED:
            try:
                quantity = split_quantity(splits.iloc[split_pos], plan.cost.unit)
            except (KeyError, ValueError) as err:
                plan = AssetTypePlan(asset_type, metric, NOT_CONFIGURED, str(err))
        status[asset_type] = plan.status
        currency[asset_type] = plan.cost.unit.currency if plan.status == CALCULATED else ""

        if plan.status == NOT_CONFIGURED:
            if strict:
                raise click.ClickException(f"{asset_type}: {plan.reason}")
            logging.warning("Skipping %s, damage will be NaN: %s", asset_type, plan.reason)
            continue

        if plan.status == NOT_VULNERABLE:
            logging.info("%s is not vulnerable to %s, damage is zero", asset_type, metric)
            for group, dim, labels in [(SPLIT, SPLIT, split_pos), (ASSET, ASSET_ID, assets_of_type)]:
                parts[group].append(filled(group, dim, labels, like, quantiles, 0.0).where(~missing))
            parts[ASSET_TYPE].append(filled(ASSET_TYPE, ASSET_TYPE, [asset_type], like, quantiles, 0.0).where(~missing))
            continue

        logging.info(
            "%s: %d splits of %d assets, curves %s, cost %g %s",
            asset_type,
            len(split_pos),
            len(assets_of_type),
            plan.weights,
            plan.cost.mean,
            plan.cost.unit,
        )
        result, run_metadata[asset_type] = sample_damages(
            intensity.isel({SPLIT: split_pos}),
            quantity,
            damage_model(plan, hazard_cv, eta_sd),
            quantiles=quantiles,
            n_samples=n_samples,
            seed=seed,
            missing=missing,
            key_namespace=layer_name,
            threads=threads,
        )
        parts[SPLIT].append(result[SPLIT].assign_coords({SPLIT: split_pos}))
        parts[ASSET].append(result[ASSET])
        parts[ASSET_TYPE].append(result["total"].expand_dims({ASSET_TYPE: [asset_type]}))

    split = combine(parts[SPLIT], SPLIT, np.arange(len(splits)), filled(SPLIT, SPLIT, [], like, quantiles, np.nan))
    asset = combine(parts[ASSET], ASSET_ID, asset_ids, filled(ASSET, ASSET_ID, [], like, quantiles, np.nan))
    totals = combine(
        parts[ASSET_TYPE], ASSET_TYPE, asset_types, filled(ASSET_TYPE, ASSET_TYPE, [], like, quantiles, np.nan)
    )
    datasets = {
        SPLIT: finish(
            split.drop_vars(SPLIT),
            SPLIT,
            scenario_dims,
            {
                ASSET_ID: asset_id_of_split,
                "split_id": splits.split_id.to_numpy(dtype=np.int64),
                ASSET_TYPE: asset_type_of_split,
            },
        ),
        ASSET: finish(
            asset.drop_vars(ASSET_ID).rename_dims({ASSET_ID: ASSET}),
            ASSET,
            scenario_dims,
            {
                ASSET_ID: asset_ids,
                ASSET_TYPE: asset_type_of_asset.reindex(asset_ids).to_numpy(dtype=str),
                "n_splits": n_splits_of_asset,
            },
        ),
        ASSET_TYPE: finish(
            totals,
            ASSET_TYPE,
            scenario_dims,
            {
                "n_assets": np.asarray([n_assets[t] for t in asset_types]),
                "status": np.asarray([status[t] for t in asset_types], dtype=str),
                "currency": np.asarray([currency[t] for t in asset_types], dtype=str),
            },
        ),
    }

    root = zarr.open_group(output_path, mode="w")
    root.attrs.update(
        {
            "title": "Direct damages",
            "hazard": hazard,
            "intensity_metric": metric,
            "hazard_path": intensity.attrs.get("hazard_path", ""),
            "hazard_variable": intensity.attrs.get("hazard_variable", ""),
            "scenario_dims": scenario_dims,
            "n_samples": n_samples,
            "seed": seed,
            "layer": layer_name,
            "damage_config": str(config_path),
            "snail_metadata": json.dumps(run_metadata, default=str),
        }
    )
    for group, ds in datasets.items():
        ds.to_zarr(output_path, group=group, mode="w", consolidated=False)
    logging.info("Wrote %s", output_path)


if __name__ == "__main__":
    main()
