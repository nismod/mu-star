# Water Allocation Model (Pywr)

This module implements the catchment water allocation model using Pywr river components and the GLPK solver.

## Requirements
- Python 3.12+
- `pywr`, `glpk`, and `pandas` from the project’s `environment.yaml`. The Python package also declares `pywr` and `pandas` in `pyproject.toml`.

## Input files

Place these CSV files under `data/` inside the input directory.

1. `costs.csv` — Priority costs driving water allocation (more negative = higher priority).
2. `basin_parameters.csv` — Per-basin physical settings:
   - `basin`: Catchment ID.
   - `reservoir_capacity_m3`: Maximum dam storage (`0.0` for run-of-river basins).
   - `dead_storage_m3`: Minimum unusable storage (`0.0` if no reservoir).
   - `hydropower_max_m3`: Maximum monthly turbine flow (`0.0` if no hydropower).
   - `mrf_target_m3`: Monthly Minimum Residual Flow ecological target (`0.0` if none).
   - `initial_storage_m3`: Starting storage volume at month 1 (`0.0` if no reservoir).
3. Monthly time-series files with a `date` column in `YYYY-MM-DD` format and one monthly volume column per basin, such as `A_m3`. Existing files with plain basin headers such as `A` also work.
   - `inflow_monthly_m3.csv`
   - `demand_municipal_monthly_m3.csv`
   - `demand_industrial_monthly_m3.csv`
   - `demand_irrigation_monthly_m3.csv`
4. `interbasin_transfers.csv` (optional) — Inter-basin transfer links (`from_basin`, `to_basin`, `link_name`, `max_capacity_m3`).

Use one row per month, in order with no gaps, and the same months and basins in all four time-series files. Basin IDs are matched after trimming whitespace and converting to uppercase. Monthly volumes and flow limits are converted to m³/day using each month's actual length.

## Running the model

From the repository root:

```bash
python src/water/model.py path/to/inputs path/to/outputs
```

The model writes `simplified_water_balance_summary.csv` to the output directory. Pass `--export-json` to also write `water_model.json` with the network and derived daily rates. The Python API exposes `build_model(input_dir)` and `run_model(input_dir, output_dir, export_json=False)` from `water`.
