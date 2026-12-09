# Energy notebooks

Three notebooks for checking the energy model while working on `src/energy/`:

- `00_inputs.ipynb`: the inputs (CEB data, OpenStreetMap, night lights). It
  builds and downloads nothing; a cell whose file is missing prints the command
  that makes it.
- `01_networks.ipynb`: build the networks, from a cell or the terminal, then
  look at one of them: summary, map, node and edge tables, validation report
  and PyPSA network.
- `02_criticality.ipynb`: the N-1 criticality results: the method, the demand
  of each substation area, the transmission line ratings, the unmet demand when
  each component fails, by cause and by substation area, and maps of the
  critical lines, substations and plants and of the distribution network left
  without supply, then the unmet demand when each distribution line fails. It
  reads the tables of `build_energy_criticality` and builds nothing.

After editing `src/energy/`, rebuild the networks (set `RUN_BUILD = True` in
`01_networks.ipynb`, or run the command it prints) and rerun `01_networks.ipynb`.
After editing `src/energy/criticality.py` or `src/energy/connectivity.py`, ask
for the network's `criticality.csv` by path with `-R build_energy_criticality`
(see "Running the model" in the energy docs), then rerun `02_criticality.ipynb`;
the rule writes only to `data/results/`, so the OneDrive links can stay.

All three import `_helpers.py` as `h`, which takes its paths from
`config/config.yaml` and `config/energy/energy.yaml`; its docstring lists the
helpers. Plotting code stays here, not in `src/energy/`. Maps for users are in
the separate viewer, [nismod/irv-standalone](https://github.com/nismod/irv-standalone).

Open the notebooks with Jupyter in the `mu-star` environment. How to get the
data is in "Running the model" in `docs/src/infrastructure-energy.md`;
for the one-time notebook setup (nbstripout, pre-commit) see
[`../README.md`](../README.md).
