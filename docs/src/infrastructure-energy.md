# Energy

The energy workflow builds models of an electricity network from provided data
and public data, fails each component of the network individually in turn
(N-1), and measures the unmet demand after each failure. Where the provided
data covers the transmission network but not the distribution network, as the
data of the Central Electricity Board (CEB) of Mauritius does, the workflow
estimates the distribution network from roads and night-time lights.

The energy rules take their settings from `config/energy/energy.yaml`, separate
from mu-star's main `config/config.yaml`. Two settings choose what a run uses:
`model_data`, the model-data pack, and `region`, an OpenStreetMap place. The
other settings hold each step's defaults and are described with the step.

## Data

The workflow reads its inputs from `data/incoming/Infrastructure/Energy/` and
writes the processed files to `data/processed/energy/<model_data>/`, a folder
named by the `model_data` setting in `config/energy/energy.yaml`. Project
members can use a model-data pack instead of building the processed files: the
processed folder of one build, kept on the project OneDrive and named
`yyyymmdd-model-data` after the date of the build.

For Mauritius and Rodrigues, the inputs are below; CEB's files are shared under
licence and are not public.

| Data | Source | Folder |
| --- | --- | --- |
| Roads, power features, island outlines | OpenStreetMap, downloaded | `OpenStreetMap/<region>/` |
| Night lights, 12 monthly images for 2024 | VIIRS (Earth Observation Group), downloaded | `Nighttime Lights/` |
| Population, 100 m grid for 2020 | WorldPop, downloaded | `Population/` |
| Substations and 66 kV lines (Mauritius) | CEB | `Substation/`, `Power Transmission/` |
| Circuits and design voltage of each line, substation names | read from CEB's map of power stations and main transmission lines (2025) | `Power Transmission/ceb_line_circuits.csv`, `Substation/ceb_substation_names.csv` |
| Generation sites | CEB | `Generation Source/` |
| Monthly peak demand, annual demand by sector | CEB | `Power Demand/` |
| Power plants and installed capacity | extracted from the CEB Annual Report 2023-24, pp. 50-51 and 97 | `CEB Annual Report/` |
| Plant locations | CEB sites, OpenStreetMap, geocoded villages | `CEB Annual Report/` |
| Peak and average demand of each island | extracted from the annual report, pp. 45, 51, 96 and 98 | `CEB Annual Report/` |

## Methods

The workflow runs in five steps. Each step is one or two rules, which write
the step's folder: the first four write to the model-data pack,
`data/processed/energy/<model_data>/`, and the last to
`data/results/energy/<date>-results/`, which takes the date of the pack.

| Step | Rules | Examples of the files written, in the pack or the results folder |
| --- | --- | --- |
| 1. Provided data | `prepare_energy_assets` | `provided/substations.parquet`, `provided/generators.csv` |
| 2. Lit areas | `build_energy_nightlight_composite`, `build_energy_nightlight_targets` | `nightlight/<region>/viirs-composite.tif`, `nightlight/<region>/targets.geoparquet` |
| 3. Networks | `build_provided_energy_network`, `build_inferred_energy_network` | `networks/<network>/<network>.nc`, `networks/<network>/lines.csv` |
| 4. Demand shares | `build_energy_demand` | `demand/<network>/service_areas.geoparquet`, `demand/<network>/service_weights_nodes.csv` |
| 5. Criticality | `build_energy_criticality` | `criticality/<network>/criticality.csv`, `criticality/<network>/criticality_by_area.csv` |

`<network>` is the name of a network. `<region>` is the `region` setting in
`config/energy/energy.yaml`, an OpenStreetMap place: `mauritius` (the main
island only), `rodrigues`, or `mauritius-rodrigues` (both, the default), keys
set in `src/energy/osm.py`. Any other name is looked up with OpenStreetMap's
geocoder, Nominatim. The provided data is tagged with these keys, so a network
built with it needs one of them. The rules `fetch_energy_osm`,
`fetch_energy_nightlights` and `fetch_energy_population` download the public
data when it is missing, and the notebooks in `notebooks/energy/` show the
inputs, the networks and the criticality results.

### Provided data

`prepare_energy_assets` takes the provided data and cleans it into standard
tables in `provided/`: the substations, each moved onto the nearest
transmission line so that the two connect (`snapped_substations.parquet`); the
transmission lines (`transmission_routes.parquet`); and the power plants, each
located and assigned to the nearest substation where its island has one
(`generators.csv`). The substations take their names from an optional names
table (`substation_names` in `config/energy/energy.yaml`), or keep their ids.
For Mauritius, the rule reads CEB's files (`Substation/Substation.shp`,
`Power Transmission/PowerGrid.shp`, `Generation Source/GenSource1.shp` and
`GenSource2.shp`) and the tables taken from its annual report
(`CEB Annual Report/`). Other data needs a reader that writes the same tables.

### Lit areas

`build_energy_nightlight_composite` combines the twelve monthly night-light
images into one, the median of each pixel, saved as
`nightlight/<region>/viirs-composite.tif`. `build_energy_nightlight_targets`
filters it as in [GridFinder](https://github.com/carderne/gridfinder) into
*targets*, the lit places that the network must reach, saved as
`nightlight/<region>/targets.geoparquet`. The demand step uses the composite
too. The setting `nightlights` in `config/energy/energy.yaml` replaces it with a
radiance image of your own, so that the monthly images are neither downloaded
nor combined.

### Networks

Three networks are built, each named by its sources and saved in
`networks/<network>/`:

- `build_provided_energy_network` builds `provided-mauritius` from the
  substations, transmission lines and power plants in `provided/`.
- `build_inferred_energy_network` with `variant=provided` builds
  `inferred-provided-<region>`: the provided substations, lines and plants,
  with an estimated distribution network. One line runs along each drivable
  OpenStreetMap road within 1 km of a target or a power asset, representing the
  medium- and low-voltage lines together; a line joins each substation and
  plant to the nearest road, and a transformer joins lines of two voltages
  where they meet.
- `build_inferred_energy_network` with `variant=osm` builds
  `inferred-osm-<region>` from public data: OpenStreetMap's substations and
  plants, joined by a distribution network estimated as for
  `inferred-provided-<region>`. It has no transmission lines, as the workflow
  does not use OpenStreetMap's power lines.

The variant is the wildcard in the network's name,
`inferred-{variant}-<region>`, so the path asked for sets it; `<region>` is the
`region` setting, which the path must match.

Neither network with the provided data needs the other: both are built from
the tables in `provided/`. A network keeps only the substations, plants and
lines on the islands of its region. The estimate's voltages and ratings are
defaults, set in `config/energy/energy.yaml`: 11 kV and 5 MVA for each road
line, 66 kV for the provided transmission lines, and 137 MVA for the
connections to substations and plants and for the transformers there.

Each network's folder holds:

- `<network>.nc`: the [PyPSA](https://pypsa.org/) network, with its metadata
  (inputs, settings, checksums) in `<network>_metadata.json`;
- `geoparquet/`: the nodes and edges for GIS, which the viewer shows. The
  nodes are the buses, with their `kind` (`substation`, `generator`,
  `transformer`, `distribution_node`, or `junction` in `provided-mauritius`)
  and voltage (`model_v_nom_kv`). The edges are the lines and transformers,
  told apart by `component_type` (`Line` or `Transformer`), with their buses
  (`bus0`, `bus1`), a line's length (`length_km`), their `source`
  (`provided_transmission` for the provided lines, `osm` for the road lines,
  `substation_anchor` or `generator_anchor` for the connections, and
  `transformer_junction` for the transformers the build adds), `in_service`
  where the network gives it, and `is_inferred`, true for what the estimate
  added. In the inferred networks `v_nom_kv` and `s_nom_mva` are empty, and
  `model_v_nom_kv` and `model_s_nom_mva` hold the default values;
- `inferred_distribution/`: for the inferred networks, the road network as
  CSV tables;
- `generators.csv`, `lines.csv` and `validation.json`, for review;
  `validation.json` compares the network's line length and installed capacity
  with published values (CEB's, for Mauritius).

### Demand shares

`build_energy_demand` splits the demand of the region, island by island,
between the nodes of one network, and saves the shares in `demand/<network>/`.
Each supply point serves its service area:
the nodes nearer to it along the lines and transformers of the distribution
network than to any other supply point, and the land nearer to those nodes than
to any other node. The supply points are the substations that transformers join
to the transmission network; on an island with no transmission network, every
substation, and on an island with no substation, such as Rodrigues, the power
stations. Nodes that the distribution network does not join to a supply point,
such as the bends of transmission lines, get no demand. An area's share of its
island's demand is 0.6 times its share of the island's night-light radiance
plus 0.4 times its share of the population, each grid cell counting towards the
nearest node: PyPSA-Earth's method, with night lights in place of GDP, whose
grids are too coarse for small islands. The same weights split each area's
demand between its nodes. Each island's peak and average demand come from the
provided data (for Mauritius, CEB's annual report).

The folder holds:

- `service_areas.geoparquet`: the service area of each supply point, named by
  the supply point's bus (`bus_id`) and with its name;
- `service_weights_substations.csv`: each area's share of its island's demand
  (`service_weight`), with its name;
- `service_weights_nodes.csv`: each node's share of its island's demand, with
  its area (`area_bus_id`);
- `demand_levels.csv`: each island's peak and average demand, with its source.

### Criticality

`build_energy_criticality` fails each component of the network individually in
turn (N-1): each substation, line, transformer and power plant. It measures the
unmet demand after each failure, saved in `criticality/<network>/` in the
results folder (see "Results"), and assumes no hazard: whether a hazard damages
a component depends on the hazard's intensity there and on the component's
vulnerability curve, and this analysis gives the consequence for supply if it
does. It runs the same way on any network: where the network gives a value the
analysis needs, such as a line's rating or whether a line is in service, the
analysis uses it, and where it does not, a default fills the gap.

`max_radial_line_voltage_kv` in `config/energy/energy.yaml` splits the network.
Lines above it are transmission lines, in meshed operation; lines at or below it
are distribution lines, in radial operation, each fed from one substation. The
default of 35 kV follows IEC 60038, the international standard of system
voltages, which lists the systems up to 35 kV apart from those above it; on
Mauritius, for example, CEB runs its transmission at 66 kV and its distribution
at 22 and 6.6 kV. A transformer joins two buses of different voltages at the
same place, such as a substation's 66 kV and 11 kV busbars. One with both buses
above the setting, such as 132/66 kV, is part of the transmission network. One
with both buses at or below it is failed individually, like a distribution line,
unless it joins two buses of one substation, such as its 22 and 6.6 kV buses;
that one, and one between the two networks, such as 66/11 kV, fails with its
substation.

The rule uses two methods, one for each part of the network:

- a linear optimal power flow for each failure of a substation, transmission
  line, transmission transformer or power plant, so that the ratings of lines
  and transformers count;
- the connectivity of the network for each failure of a line or transformer of
  the distribution network. Without switching, a power flow would give the same
  unmet demand: in radial operation, a failure cuts off the nodes downstream of
  it and can only reduce the flows on the rest. A power flow for each of the
  38,262 distribution lines in service on Mauritius, at peak and at average
  demand, would take about 60,000 to 120,000 core-hours; the whole rule takes
  about 70 s on one laptop core for Mauritius and Rodrigues.

Keep the setting between the voltages of the distribution and transmission
lines (11 and 66 kV in `inferred-provided` for Mauritius). Below the
distribution lines, it would put them all in service in the power flow, in
meshed operation, so the rule stops with an error if lines of the estimated
distribution network would enter it. Above every line, it leaves no
transmission network, and the rule warns in `metadata.json`. It also warns,
before it starts, when the power flow would take more than an hour on one core.

#### Power flow

For each failure, a linear optimal power flow (PyPSA) on the transmission lines
and the transformers between them supplies as much demand as the remaining
network allows. A transmission line or transformer that the network marks as
out of service (`in_service` false) carries no flow. The distribution network
is left out: the demand of each substation's service area sits on the
substation's transmission bus, as do the plants assigned to the substation. An
island without transmission lines, such as Rodrigues, is one bus with all its
plants and demand, and its unmet demand is split between its supply points'
areas in proportion to their demand. The demand the power flow cannot supply at
a substation is its unmet demand.

A failed substation takes its buses out of the network, at every voltage, with
the lines, transformers and plants connected to them, so the demand of its whole
area is unmet. Lines and plants carry no demand, so the unmet demand when one of
them fails lies in the areas that the remaining network cannot fully supply. A
transmission line made of several segments fails as a whole. A part of the
network cut off from the rest keeps supply only from a thermal or hydro plant,
because solar and wind farms disconnect when they lose the grid.

A line keeps the rating and reactance the network gives it where the network
marks them as given (`s_nom_inferred` and `x_inferred` false). Otherwise it
takes the defaults of the standard PyPSA line type of its design voltage: its number of circuits times the rating of one
circuit at the voltage it runs at, and the type's reactance per km times its
length, divided by its circuits. The circuits come from the optional line
circuits table (`line_circuits`; for Mauritius, read from CEB's map); without
it, each run of segments between two substations or junctions is one line of
one circuit, designed for the voltage it runs at. A transformer's rating and
reactance come from the network. After a failure, lines and transformers can
carry up to their full rating, with no margin for unmodelled failures, since
each failure is modelled. Each failure that leaves demand unmet at peak is
solved a second time without the ratings of lines and transformers; the
difference, `unmet_peak_due_to_ratings_mw`, is the part of the unmet demand due
to the ratings. With the default ratings, it is zero for every failure on
Mauritius.

#### Connectivity

The rule fails each line and transformer of the distribution network in radial
operation, the normal operation of distribution networks. Each substation feeds
each node of its service area along the shortest path through the area's lines
and transformers. The lines in service form a shortest-path tree (found with
Dijkstra's algorithm), not a minimum spanning tree: operators place their open
points to keep each feeder short, while a minimum spanning tree keeps the lines
of least total length and can feed a node the long way round. The lines and
transformers on no such path, those between areas, and those the network marks
as out of service, such as an operator's normally open points, are open.

A failed line or transformer cuts off the nodes downstream of it until it is
repaired, without switching. The demand the power flow supplies to those nodes
with nothing failed is unmet, except for what a thermal or hydro plant among
them can supply. The connections that the build adds from a substation or plant
to the nearest road fail with that substation or plant. Nodes are not failed: a
node's failure would cut off the same nodes as the failure of the line that
feeds it.

#### Results

Each failure is solved at peak and at average demand, which gives two
quantities, each the rise in unmet demand over that with nothing failed:

- `unmet_peak_mw`: the unmet demand in the worst hour (MW);
- `unmet_mwh_per_day`: the unmet energy per day of outage (MWh), which is the
  unmet demand at average demand over 24 hours. Multiplied by a restoration
  time in days, it gives the energy not supplied.

The per-day value is exact when whole areas lose supply. It is too low for
shortfalls that occur only near peak: on Rodrigues, for example, losing a power
station leaves demand unmet at peak but not at average demand.

The rule writes `data/results/energy/<date>-results/criticality/<network>/`.
The main table, `criticality.csv`, has one row per component, so it is the
table to map:

| Column | Meaning |
| --- | --- |
| `asset_id`, `name`, `island` | The component. A distribution line's or transformer's `asset_id` is its `asset_id` in the network's edges layer. |
| `asset_type` | `substation`, `transmission_line`, `transmission_transformer`, `plant`, `distribution_line` or `distribution_transformer`. |
| `unmet_peak_mw`, `unmet_mwh_per_day` | The unmet demand when the component fails. |
| `unmet_peak_due_to_ratings_mw` | The part of `unmet_peak_mw` due to the ratings of lines and transformers; empty for the distribution network. |
| `method` | `power_flow` or `connectivity`. |
| `line_ids` | The network's lines that make up a transmission line, or the distribution line itself. |
| `in_service` | False for an open line or transformer of the distribution network. |
| `inferred` | True where the network marks the component as estimated. |
| `inferred_in_service` | For a line or transformer, true where the workflow set the service status (switch open or closed) rather than taking it from data. |

The other files:

- `criticality_by_area.csv`: one row for each failure and each service area
  left with unmet demand, with the same two quantities. A line or transformer
  of the distribution network has one row, for its own area; neither table
  lists the nodes it cuts off. `area_bus_id` names the area by the bus of its
  supply point, which `service_weights_nodes.csv` links to the nodes, and
  `area_name` by its name;
- `line_ratings.csv`: the rating of each transmission line segment
  (`rating_mva`), with its line (`asset_id`), its design voltage
  (`design_voltage_kv`), its circuits, its nominal voltage
  (`nominal_voltage_kv`), and `inferred_rating`, true where the rating is a
  default rather than the network's own;
- `metadata.json`: the inputs and settings, the unmet demand with nothing
  failed, counts of components, and any warnings.

## Running the model

Run the commands below from the repository root, in the `mu-star` conda
environment (see the [Developer's README](./dev-introduction.md)).

### Setting up the data

The workflow downloads the public data itself, which is enough to build
`inferred-osm-<region>`. The other networks, the demand shares and the
criticality analysis also need the provided data. Project members get it by
linking two folders of the project OneDrive into the repository:

```shell
SHARED="<synced OneDrive project folder>"  # contains Incoming Data and Processed Data
MODEL_DATA=$(sed -n 's/^ *model_data: *//p' config/energy/energy.yaml)
mkdir -p data/incoming/Infrastructure data/processed/energy
ln -s "$SHARED/Incoming Data/Infrastructure/Energy" data/incoming/Infrastructure/
ln -s "$SHARED/Processed Data/Infrastructure/Energy/$MODEL_DATA" data/processed/energy/
```

The first link gives the inputs. The second gives the model-data pack named
in `config/energy/energy.yaml`, so the networks do not need to be built.

Snakemake writes through the links only when it rebuilds a file: after a change
to an energy rule or its script in `workflow/`, or with `-F` or `-R`. The
rebuilt files then replace the shared ones for everyone, and `-F` also reruns
the downloads. Before changing an energy rule or forcing a rerun, replace the
links with local copies:

```shell
rm data/incoming/Infrastructure/Energy "data/processed/energy/$MODEL_DATA"  # removes the links, not the shared folders
cp -Rp "$SHARED/Incoming Data/Infrastructure/Energy" data/incoming/Infrastructure/
cp -Rp "$SHARED/Processed Data/Infrastructure/Energy/$MODEL_DATA" data/processed/energy/
```

The `-p` flag keeps each file's modification time. Snakemake compares these
times to decide what is out of date, so without `-p` it would rebuild every
file whose inputs were copied after it.

### Commands

As with the other rules in mu-star, ask Snakemake for the file you want, by its
path, and it runs the rules needed to make it (see the [Developer's
README](./dev-introduction.md)). Any file a rule writes will do:
`prepare_energy_assets`, for example, runs when asked for any of the tables it
writes to the pack's `provided/` folder, such as `generators.csv` or
`substations.parquet`. The paths start with the data folder, `data`, and hold
the pack's name and the region from `config/energy/energy.yaml`, as in these
examples:

```shell
MODEL_DATA=$(sed -n 's/^ *model_data: *//p' config/energy/energy.yaml)
# the network from public data; downloads the public data it needs if missing
snakemake -c1 "data/processed/energy/$MODEL_DATA/networks/inferred-osm-mauritius-rodrigues/inferred-osm-mauritius-rodrigues.nc"
# the provided network
snakemake -c1 "data/processed/energy/$MODEL_DATA/networks/provided-mauritius/provided-mauritius.nc"
# the provided network with the estimated distribution network, then its demand shares
snakemake -c1 "data/processed/energy/$MODEL_DATA/networks/inferred-provided-mauritius-rodrigues/inferred-provided-mauritius-rodrigues.nc"
snakemake -c1 "data/processed/energy/$MODEL_DATA/demand/inferred-provided-mauritius-rodrigues/service_weights_nodes.csv"
# its criticality: the results folder takes the pack's date, so 20261012-model-data gives 20261012-results
snakemake -c1 "data/results/energy/${MODEL_DATA%-model-data}-results/criticality/inferred-provided-mauritius-rodrigues/criticality.csv"
```

For another network, change its name in the path. The criticality rule first
builds the network's demand shares in the pack's folder, so replace a linked
pack with a copy first (see "Setting up the data"). Add `-n` to a command to
list the jobs it would run without running them.

Snakemake does not notice a change to `src/energy/`. To rerun a rule after one,
add `-R` and the rule's name after the path, since `-R` takes every word after
it as a rule name. The criticality rule writes only to `data/results/`, so the
links to the shared folders can stay:

```shell
snakemake -c1 "data/results/energy/${MODEL_DATA%-model-data}-results/criticality/inferred-provided-mauritius-rodrigues/criticality.csv" -R build_energy_criticality
```

### Criticality settings

The criticality rule reads its settings from `criticality` in
`config/energy/energy.yaml`:

| Setting | Default | Effect |
| --- | --- | --- |
| `max_radial_line_voltage_kv` | 35 | Lines above it, and the transformers between them, form the transmission network (power flow); the rest form the distribution network (connectivity), which the demand shares also use. Keep it between the two voltages (see "Criticality"). |
| `grid_forming_carriers` | thermal, hydro | Carriers of the plants that can supply a part of the network cut off from the rest (grid-forming plants). |
| `line_circuits` | `Power Transmission/ceb_line_circuits.csv` | Each line's route, design voltage and circuits, for the power flow. Optional. |
| `line_types` | 149-AL1/24-ST1A for lines designed for 66 kV, 243-AL1/39-ST1A for 132 kV | The PyPSA line type of one circuit, which sets a line's default rating and reactance in the power flow. |

## Limitations

- The rule does not model switching: a failed substation cuts off its whole
  service area, and a failed distribution line the nodes downstream of it,
  until the repair, even where an operator could restore supply sooner through
  another path. The energy not supplied after a single failure is therefore an
  upper bound; it overstates less when a hazard also damages the lines that
  could restore supply.
- The build joins each substation to the roads at one point (rarely two), so
  the paths from a substation start on one road segment, as if it had one
  feeder. On Mauritius, at each of the 18 substations, the distribution line
  whose failure leaves the most demand unmet is one of these first segments,
  with 55–100% of the area's peak demand; a real substation divides its area
  between several feeders.
- The unmet demand when a hazard damages several components at once is not
  the sum of the N-1 values: a substation fed by two lines keeps its supply when
  either line fails, but loses it all when both do.
- Every plant, solar and wind included, can produce up to its installed
  capacity, so the analysis may underestimate shortages of generation.
- Where demand is unmet with nothing failed, a failure can free or move that
  shortfall: the unmet demand of a distribution failure is then an upper bound,
  and a failure's areas in `criticality_by_area.csv` can add up to more than its
  value in `criticality.csv`. With nothing failed, the networks of Mauritius and
  Rodrigues meet all demand.
- The service areas and the radial paths follow the roads: each node is
  supplied from the substation nearest along them. Where roads are sparse, that
  substation is less likely to be the one that supplies the node.
- The estimated distribution lines show where lines probably run, not where
  they are. On Mauritius they total 5,942 km, 44% less than the 10,560 km of
  lines at 22 kV and below in CEB's annual report (p. 60); most of the gap can
  come from roads where CEB runs both a medium- and a low-voltage line and the
  estimate draws one. On Rodrigues they total 271 km, against 567 km
  (pp. 98–99).
- On Mauritius, the 66 kV circuits on CEB's map total 440 km, 8% less than the
  479 km in the annual report (p. 60).
- An island without provided network data, such as Rodrigues, has no substation
  or transmission line between its plants; an island with no power asset at all
  gets a placeholder substation on its roads.
- Rooftop solar and plants with no location yet are left out.
- `prepare_energy_assets` reads CEB's files only, so other data needs its own
  reader. `build_inferred_energy_network` adds a line along every road: with
  provided distribution lines, it would have to estimate lines only where the
  data gives none.
- The voltages and ratings in the networks are defaults, which provided values
  would replace.
