import argparse
import json
from pathlib import Path

import pandas as pd
import pywr.domains.river  # noqa: F401
from pywr.model import Model

DEMANDS = ["municipal", "industrial", "irrigation"]
TS_FILES = {
    "inflow": "inflow_monthly_m3.csv",
    "demand_municipal": "demand_municipal_monthly_m3.csv",
    "demand_industrial": "demand_industrial_monthly_m3.csv",
    "demand_irrigation": "demand_irrigation_monthly_m3.csv",
}


def _validate_inputs(basin_parameters, monthly_volumes, transfers):
    basins = set(basin_parameters.index)
    if not basins or basin_parameters.index.hasnans or "" in basins:
        raise ValueError("basin_parameters.csv must define non-empty basin IDs.")
    if not basin_parameters.index.is_unique:
        raise ValueError("basin_parameters.csv contains duplicate basin IDs after normalization.")

    dates = monthly_volumes["inflow"].index
    if dates.empty or dates.hasnans or not dates.equals(pd.period_range(dates[0], dates[-1], freq="M")):
        raise ValueError(f"{TS_FILES['inflow']} must contain a contiguous, ordered monthly index.")

    for key, volumes in monthly_volumes.items():
        filename = TS_FILES[key]
        if not volumes.columns.is_unique:
            raise ValueError(f"{filename} contains duplicate basin IDs after normalization.")
        missing = basins - set(volumes.columns)
        unknown = set(volumes.columns) - basins
        if missing or unknown:
            raise ValueError(f"{filename} basin mismatch: missing {sorted(missing)}, unknown {sorted(unknown)}.")
        if not volumes.index.equals(dates):
            raise ValueError(f"{filename} must have the same monthly index as {TS_FILES['inflow']}.")

    for column in ("from_basin", "to_basin"):
        if column not in transfers:
            raise ValueError(f"interbasin_transfers.csv is missing the {column} column.")
        invalid = transfers.loc[~transfers[column].isin(basins), column].fillna("<missing>").unique()
        if len(invalid):
            raise ValueError(f"interbasin_transfers.csv has unknown {column} IDs: {sorted(invalid)}.")


def build_model(input_dir):
    """Read CSVs from input_dir/data and return basin IDs and a Pywr model definition."""
    data_dir = Path(input_dir) / "data"
    df_params = pd.read_csv(data_dir / "basin_parameters.csv", dtype={"basin": "string"}, encoding="utf-8-sig")
    df_params["basin"] = df_params["basin"].str.strip().str.upper()
    df_params = df_params.set_index("basin")

    monthly_volumes = {}
    for key, filename in TS_FILES.items():
        frame = pd.read_csv(data_dir / filename, index_col="date", dtype={"date": "string"}, encoding="utf-8-sig")
        frame.columns = frame.columns.str.strip().str.upper().str.removesuffix("_M3")
        try:
            frame.index = pd.to_datetime(frame.index).to_period("M")
        except ValueError as exc:
            raise ValueError(f"{filename} contains invalid dates.") from exc
        monthly_volumes[key] = frame

    tr_path = data_dir / "interbasin_transfers.csv"
    basin_columns = ["from_basin", "to_basin"]
    df_tr = (
        pd.read_csv(tr_path, dtype=dict.fromkeys(basin_columns, "string"), encoding="utf-8-sig")
        if tr_path.exists()
        else pd.DataFrame(columns=basin_columns)
    )
    for column in basin_columns:
        if column in df_tr:
            df_tr[column] = df_tr[column].astype("string").str.strip().str.upper()

    _validate_inputs(df_params, monthly_volumes, df_tr)
    basins = sorted(df_params.index)
    months = monthly_volumes["inflow"].index
    years = (months[-1].ordinal - months[0].ordinal + 1) / 12
    annual_factor = 1 / (years * 1e6)

    days_in_month = months.days_in_month
    rate_columns = {}
    parameters = {}

    def rate_ref(name, monthly_volume_m3):
        column = f"{name}_m3d"
        rate_columns[column] = monthly_volume_m3 / days_in_month
        parameters[name] = {"type": "dataframe", "table": "daily_rates", "column": column}
        return name

    costs = pd.read_csv(data_dir / "costs.csv", index_col="component", encoding="utf-8-sig")["cost"]
    used_zero = False

    def cost(comp):
        return float(costs.loc[comp])

    nodes = []
    edges = []
    recorders = {}

    for b in basins:
        row = df_params.loc[b]
        has_res = float(row["reservoir_capacity_m3"]) > 0
        has_hydro = float(row["hydropower_max_m3"]) > 0
        has_mrf = float(row["mrf_target_m3"]) > 0
        store = f"reservoir_{b}" if has_res else f"junction_{b}"

        inflow = rate_ref(f"inflow_{b}", monthly_volumes["inflow"][b])
        nodes.append({"name": f"catchment_{b}", "type": "catchment", "flow": inflow})
        recorders[f"inflow_Mm3_{b}"] = {
            "type": "totalflownoderecorder",
            "node": f"catchment_{b}",
            "factor": annual_factor,
        }

        if has_res:
            nodes.append(
                {
                    "name": store,
                    "type": "reservoir",
                    "max_volume": float(row["reservoir_capacity_m3"]),
                    "min_volume": float(row["dead_storage_m3"]),
                    "initial_volume": float(row["initial_storage_m3"]),
                    "cost": cost("reservoir"),
                }
            )
        else:
            nodes.append({"name": store, "type": "river"})
        edges.append([f"catchment_{b}", store])
        nodes.append({"name": f"river_{b}", "type": "river"})

        if has_hydro:
            station = f"hydropower_station_{b}"
            hydro_flow = rate_ref(f"hydro_flow_{b}", float(row["hydropower_max_m3"]))
            nodes.append(
                {
                    "name": station,
                    "type": "piecewiselink",
                    "nsteps": 2,
                    "max_flows": [hydro_flow, None],
                    "costs": [cost("hydropower"), 0.0],
                }
            )
            edges.extend([[store, station], [station, f"river_{b}"]])
            recorders[f"hydro_Mm3_{b}"] = {
                "type": "totalflownoderecorder",
                "node": f"{station} Sublink 0",
                "factor": annual_factor,
            }
        else:
            edges.append([store, f"river_{b}"])
            recorders[f"hydro_Mm3_{b}"] = {"type": "meanparameterrecorder", "parameter": "zero"}
            used_zero = True

        for d in DEMANDS:
            demand = rate_ref(f"demand_{d}_{b}", monthly_volumes[f"demand_{d}"][b])
            nodes.append(
                {
                    "name": f"demand_{d}_{b}",
                    "type": "output",
                    "max_flow": demand,
                    "cost": cost(f"demand_{d}"),
                }
            )
            edges.append([f"river_{b}", f"demand_{d}_{b}"])
            recorders[f"{d}_Mm3_{b}"] = {
                "type": "totalflownoderecorder",
                "node": f"demand_{d}_{b}",
                "factor": annual_factor,
            }
            recorders[f"def_{d}_{b}"] = {
                "type": "deficitfrequencynoderecorder",
                "node": f"demand_{d}_{b}",
            }

        recorders[f"demands_Mm3_{b}"] = {
            "type": "aggregatedrecorder",
            "recorders": [f"{d}_Mm3_{b}" for d in DEMANDS],
            "agg_func": "sum",
        }

        mrf = rate_ref(f"mrf_{b}", float(row["mrf_target_m3"]))
        nodes.append(
            {
                "name": f"environmental_mrf_{b}",
                "type": "rivergauge",
                "mrf": mrf,
                "mrf_cost": cost("environmental_mrf"),
            }
        )
        nodes.append({"name": f"sea_outlet_{b}", "type": "output", "cost": cost("sea_outlet")})
        edges.extend([[f"river_{b}", f"environmental_mrf_{b}"], [f"environmental_mrf_{b}", f"sea_outlet_{b}"]])
        recorders[f"sea_Mm3_{b}"] = {
            "type": "totalflownoderecorder",
            "node": f"sea_outlet_{b}",
            "factor": annual_factor,
        }
        if has_mrf:
            recorders[f"def_mrf_{b}"] = {
                "type": "deficitfrequencynoderecorder",
                "node": f"environmental_mrf_{b} Sublink 0",
            }
        else:
            recorders[f"def_mrf_{b}"] = {"type": "meanparameterrecorder", "parameter": "zero"}
            used_zero = True

    tr_in = {b: [] for b in basins}
    tr_out = {b: [] for b in basins}
    for _, tr in df_tr.iterrows():
        src_b = tr["from_basin"]
        dst_b = tr["to_basin"]
        link_name = tr["link_name"].strip()
        node_name = f"transfer_{link_name}"
        tr_out[src_b].append(link_name)
        tr_in[dst_b].append(link_name)
        src_store = (
            f"reservoir_{src_b}" if float(df_params.loc[src_b, "reservoir_capacity_m3"]) > 0 else f"junction_{src_b}"
        )
        dst_store = (
            f"reservoir_{dst_b}" if float(df_params.loc[dst_b, "reservoir_capacity_m3"]) > 0 else f"junction_{dst_b}"
        )
        max_flow = rate_ref(f"max_flow_{node_name}", float(tr["max_capacity_m3"]))
        nodes.append(
            {
                "name": node_name,
                "type": "link",
                "max_flow": max_flow,
                "cost": cost("interbasin_transfer"),
            }
        )
        edges.extend([[src_store, node_name], [node_name, dst_store]])
        recorders[f"tr_Mm3_{link_name}"] = {
            "type": "totalflownoderecorder",
            "node": node_name,
            "factor": annual_factor,
        }

    for b in basins:
        for side, links in [("transfer_in_Mm3", tr_in[b]), ("transfer_out_Mm3", tr_out[b])]:
            if links:
                recorders[f"{side}_{b}"] = {
                    "type": "aggregatedrecorder",
                    "recorders": [f"tr_Mm3_{ln}" for ln in links],
                    "agg_func": "sum",
                }
            else:
                recorders[f"{side}_{b}"] = {"type": "meanparameterrecorder", "parameter": "zero"}
                used_zero = True

    if used_zero:
        parameters["zero"] = {"type": "constant", "value": 0.0}

    # Pywr infers the frequency of embedded tables from at least three dates.
    # It slices the table to the modeled months before evaluating any rates.
    table_months = pd.period_range(months[0], periods=max(3, len(months)), freq="M")
    daily_rates = pd.DataFrame(rate_columns, index=months).reindex(table_months, fill_value=0)
    daily_rates.index = daily_rates.index.to_timestamp("M").strftime("%Y-%m-%d")
    schema = {
        "metadata": {"title": "Water allocation model", "minimum_version": "1.0"},
        "timestepper": {
            "start": str(months[0].start_time.date()),
            "end": str(months[-1].end_time.date()),
            "timestep": "M",
        },
        "solver": {"name": "glpk"},
        "tables": {
            "daily_rates": {"data": daily_rates.to_dict(), "parse_dates": True},
        },
        "parameters": parameters,
        "nodes": nodes,
        "edges": edges,
        "recorders": recorders,
    }
    return basins, schema


def run_model(input_dir, output_dir, *, export_json=False):
    """Solve the model and write the water balance summary to output_dir."""
    basins, schema = build_model(input_dir)
    model = Model.load(schema)
    model.check()
    model.run()

    rec = model.recorders
    rows = [
        {
            "basin": b,
            "inflow_Mm3_yr": round(float(rec[f"inflow_Mm3_{b}"].aggregated_value()), 2),
            "transfer_in_Mm3_yr": round(float(rec[f"transfer_in_Mm3_{b}"].aggregated_value()), 2),
            "transfer_out_Mm3_yr": round(float(rec[f"transfer_out_Mm3_{b}"].aggregated_value()), 2),
            "demands_delivered_Mm3_yr": round(float(rec[f"demands_Mm3_{b}"].aggregated_value()), 2),
            "municipal_Mm3_yr": round(float(rec[f"municipal_Mm3_{b}"].aggregated_value()), 2),
            "industrial_Mm3_yr": round(float(rec[f"industrial_Mm3_{b}"].aggregated_value()), 2),
            "irrigation_Mm3_yr": round(float(rec[f"irrigation_Mm3_{b}"].aggregated_value()), 2),
            "sea_discharge_Mm3_yr": round(float(rec[f"sea_Mm3_{b}"].aggregated_value()), 2),
            "hydropower_Mm3_yr": round(float(rec[f"hydro_Mm3_{b}"].aggregated_value()), 2),
            "mrf_reliability_pct": round((1.0 - float(rec[f"def_mrf_{b}"].aggregated_value())) * 100.0, 1),
            "municipal_reliability_pct": round((1.0 - float(rec[f"def_municipal_{b}"].aggregated_value())) * 100.0, 1),
            "industrial_reliability_pct": round(
                (1.0 - float(rec[f"def_industrial_{b}"].aggregated_value())) * 100.0, 1
            ),
            "irrigation_reliability_pct": round(
                (1.0 - float(rec[f"def_irrigation_{b}"].aggregated_value())) * 100.0, 1
            ),
        }
        for b in basins
    ]

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if export_json:
        (output_dir / "water_model.json").write_text(json.dumps(schema, indent=2), encoding="utf-8")
    out_csv = output_dir / "simplified_water_balance_summary.csv"
    summary_df = pd.DataFrame(rows)
    summary_df.to_csv(out_csv, index=False, encoding="utf-8-sig")
    print(f"Solved {len(basins)} basins -> {out_csv}")
    return summary_df


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the Pywr water allocation model.")
    parser.add_argument("input_dir", type=Path, help="Directory containing the data/ input folder")
    parser.add_argument("output_dir", type=Path, help="Directory for model outputs")
    parser.add_argument("--export-json", action="store_true", help="Export the model definition for debugging")
    args = parser.parse_args()
    run_model(args.input_dir, args.output_dir, export_json=args.export_json)
