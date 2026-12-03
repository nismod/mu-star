# Energy

The energy workflow models the electricity network of Mauritius and Rodrigues.
The Central Electricity Board (CEB) provided its 66 kV transmission network
but no data on its distribution network, so the workflow estimates the
distribution network from roads and night-time lights. It then splits each
island's demand between its substations, and measures the unmet demand when
each substation, transmission line, power plant or distribution line fails.

## Data

The workflow reads its inputs from `data/incoming/Infrastructure/Energy/` and
writes the processed files to `data/processed/energy/<model_data>/`, a folder
named by the `model_data` setting in `config/energy/energy.yaml`. Project
members can use a model-data pack instead of building the processed files: the
processed folder of one build, kept on the project OneDrive and named
`yyyymmdd-model-data` after the date of the build.

The public data in the table is enough to build a network inferred from
OpenStreetMap and night lights. The other networks, the demand shares and the
criticality analysis also need CEB's files, which are shared under licence and
are not public. The folders are in `data/incoming/Infrastructure/Energy/`:

| Data | Source | Folder |
| --- | --- | --- |
| Roads, power features, island outlines | OpenStreetMap, downloaded | `OpenStreetMap/<region>/` |
| Night lights, 12 monthly images for 2024 | VIIRS (Earth Observation Group), downloaded | `Nighttime Lights/` |
| Population, 100 m grid for 2020 | WorldPop, downloaded | `Population/` |
| Substations and 66 kV lines (Mauritius) | CEB | `Substation/`, `Power Transmission/` |
| Circuits and design voltage of each line, substation names | read from CEB's map of power stations and main transmission lines (2025) | `Power Transmission/ceb_line_circuits.csv`, `Substation/ceb_substation_names.csv` |
| Generation sites | CEB | `Generation Source/` |
| Monthly peak demand, annual demand by sector | CEB | `Power Demand/` |
| Distribution network | pending | |
| Power plants and installed capacity | extracted from the CEB Annual Report 2023-24, pp. 50-51 and 97 | `CEB Annual Report/` |
| Plant locations | CEB sites, OpenStreetMap, geocoded villages | `CEB Annual Report/` |
| Peak and average demand of each island | extracted from the annual report, pp. 45, 51, 96 and 98 | `CEB Annual Report/` |

## Methods

The preparation rules build the processed files in four steps, each writing
its own folder in `data/processed/energy/<model_data>/`:

1. **CEB tables** (`provided/`). The substations are moved onto the nearest
   66 kV line so that they connect to it, and the power plants are located
   and, on Mauritius, assigned to the nearest substation. The substations take
   their names from the names table read from CEB's map (`substation_names` in
   `config/energy/energy.yaml`), or keep their ids without it; the networks,
   the demand shares and the criticality tables carry the names.
2. **Lit areas** (`nightlight/`). The median of the twelve monthly night-light
   images is filtered as in [GridFinder](https://github.com/carderne/gridfinder)
   into *targets*: lit places that the network must reach.
3. **Networks** (`networks/<network>/`). Three networks are built, where
   `<region>` is the `region` setting in `config/energy/energy.yaml`:
   - `provided-mauritius`: the CEB network alone, which covers Mauritius only.
   - `inferred-osm-<region>`: public data only. The OpenStreetMap power assets
     are connected through the drivable roads within 1 km of a target or an
     asset, and these roads form the estimated distribution network: one line
     along each road, representing the medium- and low-voltage lines together.
   - `inferred-provided-<region>`: the CEB network with the estimated
     distribution network added.

   The same file sets the default voltages and capacities of the networks.
4. **Demand shares** (`demand/`). Each supply point serves its service area:
   the nodes nearer to it along the lines and transformers of the distribution
   network than to any other supply point, and the land nearer to those nodes
   than to any other node. The supply points are the substations that
   transformers join to the transmission network; on an island without one,
   every substation, and on Rodrigues, which has no substations, the power
   stations. Nodes that the distribution network does not join to a supply
   point, such as the bends of 66 kV lines, get no demand. An area's
   share of its island's demand is 0.6 times its share of the island's
   night-light radiance plus 0.4 times its share of the population, each grid
   cell counting towards the nearest node. This is PyPSA-Earth's method, with
   night lights in place of GDP, whose grids are too coarse for these islands.
   The same weights split each area's demand between the nodes of its
   distribution network. Each island's demand comes from the annual report:
   525.7 MW at peak and 346.8 MW on average on Mauritius, and 8.52 MW and
   5.75 MW on Rodrigues.

### Criticality

The criticality analysis systematically fails one component of a network at a
time (a substation, line, transformer or power plant), without assuming any
specific hazard, and measures the unmet demand after each failure: an N-1
analysis. Whether a hazard event damages a component depends on the hazard
intensity at the component and on the component's vulnerability curve; the
analysis gives the consequence for supply if it does.

It analyses the network set by `criticality.network` in
`config/energy/energy.yaml`, `inferred-provided-<region>` by default, and runs
the same way on any network: where the network gives a value the analysis
needs, such as a line's rating or whether a line is in service, the analysis
uses it, and where it does not, a default fills the gap. The outputs mark the
components that the network marks as estimated (`inferred`) and the values that
are defaults (`inferred_rating` and `inferred_in_service`).

The rule `compute_energy_criticality` uses two methods, one for each part of
the network:

- a linear optimal power flow for each failure of a substation, transmission
  line, transmission transformer or power plant, on the lines above
  `max_radial_line_voltage_kv` and the transformers between them, so that their
  ratings count;
- the connectivity of the network for each failure of a line or transformer of
  the distribution network, at or below that voltage at both ends.

Without switching, a power flow would give the same unmet demand as
connectivity for the failure of a line or transformer of the distribution
network: in radial operation, the failure cuts off the nodes downstream of it
and can only reduce the flows on the lines and transformers that remain in
service. A power flow for each failure would also take about 60,000 to 120,000
core-hours (see the run times below).

Lines above `max_radial_line_voltage_kv` in `config/energy/energy.yaml` are
transmission lines, in meshed operation: in `inferred-provided`, the CEB 66 kV
network. Lines at or below it are distribution lines, in radial operation, each
fed from one substation. No single voltage separates transmission from
distribution: 132 kV lines are transmission in Scotland but distribution in
England and Wales. The default of 35 kV follows IEC 60038, the international
standard of system voltages, which lists the systems up to 35 kV (such as 11,
22 and 33 kV) apart from those above it. CEB runs its transmission at 66 kV and
its distribution at 22 and 6.6 kV. A transformer belongs to the network of its
two buses: one between two buses above the setting to the transmission network,
one with both buses at or below it, such as CEB's 22/6.6 kV transformers, to
the distribution network. Those between the two, at the substations, fail with
their substation.

Keep the setting between the voltage of the distribution lines and that of the
transmission lines. Lowered below the distribution lines (11 kV in the
estimated network), it would move them into the power flow, which would put
every one of them in service, in meshed operation. The rule therefore stops
with an error, before it builds the model, when lines of the estimated
distribution network would enter the power flow. It warns when no line is above
the setting, and `metadata.json` keeps the warning. The demand step, which
finds the service areas along the lines and transformers at or below the
setting, warns when they join fewer than 90% of the nodes to a supply point.

The rule also warns, before it starts, when the power flow would take more than
an hour on one core, as estimated from its numbers of buses and failures
(`estimated_run_hours` in `src/energy/criticality.py`).

#### Power flow

For each failure, a linear optimal power flow (PyPSA) on the transmission lines
and the transformers between them supplies as much demand as the remaining
network allows. A transmission line or transformer that the network marks as out
of service (`in_service` false) carries no flow. The distribution network is
left out: the demand of each substation's service area, from the demand shares
above, sits on the substation's 66 kV bus, as do the plants assigned to the
substation. Rodrigues, which has no CEB lines, is a single bus with all its
plants and demand. The demand the power flow cannot supply is the unmet demand:
demand minus supply, at each substation. On Rodrigues, the unmet demand of the
single bus is split between the power stations' areas in proportion to their
demand.

A failed substation takes its buses out of the network, at every voltage, with
the lines, transformers and plants connected to them, so the demand of its whole
area is unmet. A transmission transformer fails on its own. Lines and plants
carry no demand, so the unmet demand when one of them fails lies in the areas of
the substations that the remaining network cannot fully supply. A transmission
line made of several segments fails as a whole. A part of the network cut off
from the rest keeps supply only if it has a thermal or hydro plant, because
solar and wind farms disconnect when they lose the grid.

A line keeps the rating and reactance the network gives it where the network
marks them as given (`s_nom_inferred` and `x_inferred` false), as a network
built from CEB's data would. The networks the workflow builds mark neither, so
each line takes the defaults of the standard PyPSA line type of its design
voltage: its number of circuits, read from CEB's map, times the rating of one
circuit at the line's nominal voltage, 66 kV (53.7 MVA for lines designed for
66 kV and 73.7 MVA for lines designed for 132 kV), and the type's reactance per
km times the line's length, divided by its circuits. A transformer's rating and
reactance come from the network. After a failure, lines and transformers can
carry up to their full rating: PyPSA-Earth keeps 30% of each rating as a margin
for failures it does not model, and here each failure is modelled. Each failure
that leaves demand unmet at peak is solved a second time without the ratings of
lines and transformers; the difference is `unmet_peak_due_to_ratings_mw`, the
part of the unmet demand due to the ratings.

The two tables read from CEB's map are optional: `line_circuits` under
`criticality` in `config/energy/energy.yaml`, and `substation_names` at the top
of the file, which names the substations from the first step on. Without the
line circuits table, each run of segments between two substations or junctions
is one line, with one circuit, designed for the voltage it runs at. Without the
names table, substations keep their ids.

#### Connectivity

The rule fails each line and transformer of the distribution network, in
radial operation, the normal operation of distribution networks: each
substation feeds its service area along the shortest paths through the area's
lines and transformers, so that each node has one path to its substation, and
the area's other lines and transformers, and those between areas, are open, as
are those the network marks as out of service, such as a utility's normally
open points. On Mauritius, 4,116 km of
the estimated network's 5,942 km are in service. Built along every road, the
estimated network has 11,929 independent loops on Mauritius, about one for each
block of streets: radial operation opens one line in each loop, and 17 more to
split the network into the island's 18 service areas. A failed line or
transformer cuts off the nodes downstream of it until it is repaired, and the
demand the power flow
supplies to them with nothing failed is unmet, less what a thermal or hydro
plant among them can supply. Switching, by which an operator can restore supply
to some of those nodes through another path before the repair, is not modelled.
The transformers within a substation, between its buses of the distribution
network (such as its 22 kV and 6.6 kV buses), are not failed separately: they
fail with the substation, as the connections that the build adds between a
substation or plant and the nearest road fail with their substation or plant.
The nodes of the distribution network are not failed either: each node
is fed by one line in service, and the node's failure would cut off the same
nodes as that line's failure.

#### Results

Each failure is solved at peak and at average demand, which gives two
quantities, each the rise in unmet demand over that with nothing failed:

- `unmet_peak_mw`: the unmet demand in the worst hour (MW);
- `unmet_mwh_per_day`: the unmet energy per day of outage (MWh), which is the
  unmet demand at average demand over 24 hours. Multiplied by a restoration
  time in days, it gives the energy not supplied.

The per-day value is exact when whole areas lose supply. It is too low for
shortfalls that occur only near peak: on Rodrigues, losing a power station
leaves demand unmet at peak but not at average demand.

The run times show why the power flow stops at the transmission network. On
one core of an Apple M1 Max laptop, with the networks of Mauritius and
Rodrigues, the rule takes about 70 s:

| Method | Components failed | Run time |
| --- | --- | --- |
| power flow | 85 substations, transmission lines and plants | about 62 s |
| connectivity | 50,358 distribution lines | under 1 s |

One power flow on a part of the Mauritius distribution network with 10,000
buses took 203 s. Extrapolated to the whole distribution network, one would
take 0.75 to 1.6 h, so a power flow for each of the 38,262 distribution lines
in service, at peak and at average demand, would take about 60,000 to 120,000
core-hours; the failure of an open line changes nothing. By connectivity, all
the radial failures of a road-like network of 1,000,000 buses take 1.4 s.

## Running the model

Run the commands below from the repository root, in the `mu-star` conda
environment (see the [Developer's README](./dev-introduction.md)).

### Setting up the data

The workflow downloads the public data itself, which is enough to build
`inferred-osm-<region>`. The other networks, the demand shares and the
criticality analysis also need the CEB files. Project members get these by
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

The links are enough to run the workflow as it is: with an up-to-date pack,
Snakemake has nothing to rebuild in the shared folders. It writes through the
links only when it rebuilds files: after you change the code of an energy
rule, or when you force a rerun with `-F` or `-R`. The rebuilt files then
replace the shared ones for everyone, and `-F` also reruns the downloads of
the public data. Before changing the energy code or forcing a rerun, replace
the links with local copies:

```shell
rm data/incoming/Infrastructure/Energy "data/processed/energy/$MODEL_DATA"  # removes the links, not the shared folders
cp -Rp "$SHARED/Incoming Data/Infrastructure/Energy" data/incoming/Infrastructure/
cp -Rp "$SHARED/Processed Data/Infrastructure/Energy/$MODEL_DATA" data/processed/energy/
```

The `-p` flag keeps each file's modification time. Snakemake compares these
times to decide what is out of date, so without `-p` it would rebuild every
file whose inputs were copied after it.

### Commands

Snakemake runs the rules needed to make what a command asks for: a file, or a
target rule, which only lists files. A rule can be named in a command only if
its paths have no wildcards. Like the other rules in mu-star, the energy rules
that do the work have the data folder in their paths as a wildcard, `{data}`,
so the usual runs have target rules. These take the model-data pack and the
region from `config/energy/energy.yaml`, and the data folder from `data_root`
in `config/config.yaml` (`data` by default):

```shell
# the three networks
snakemake -c1 build_energy_networks
# the criticality of the network set by criticality.network, in a results folder with the pack's date
snakemake -c1 build_energy_criticality
```

To make one file, ask for it by its path, as the [Developer's
README](./dev-introduction.md) describes:

```shell
MODEL_DATA=$(sed -n 's/^ *model_data: *//p' config/energy/energy.yaml)
# the network from public data alone; downloads the public data it needs if missing
snakemake -c1 "data/processed/energy/$MODEL_DATA/networks/inferred-osm-mauritius-rodrigues/inferred-osm-mauritius-rodrigues.nc"
# the CEB network alone
snakemake -c1 "data/processed/energy/$MODEL_DATA/networks/provided-mauritius/provided-mauritius.nc"
# the combined network, then its demand shares
snakemake -c1 "data/processed/energy/$MODEL_DATA/networks/inferred-provided-mauritius-rodrigues/inferred-provided-mauritius-rodrigues.nc"
snakemake -c1 "data/processed/energy/$MODEL_DATA/demand/inferred-provided-mauritius-rodrigues/service_weights_nodes.csv"
```

To analyse another network, set `criticality.network`, or ask for the
network's results by path. The rule first builds the network's demand shares
in the pack's folder, so replace a linked pack with a copy first (see "Setting
up the data"):

```shell
# the results folder takes the pack's date: 20261012-model-data gives 20261012-results
snakemake -c1 "data/results/energy/${MODEL_DATA%-model-data}-results/criticality/inferred-osm-mauritius-rodrigues/criticality.csv"
```

Add `-n` to a command to list the jobs it would run without running them.
With the pack in place, the network commands have nothing to do, while the
demand and criticality commands also need the incoming folder.

Snakemake does not notice a change to `src/energy/`. To rerun a rule after
one, add `-R` and the name of the rule that does the work after the target,
since `-R` takes every word after it as a rule name. The criticality rule
writes only to `data/results/`, so the links to the shared folders can stay:

```shell
snakemake -c1 build_energy_criticality -R compute_energy_criticality
```

### Criticality settings

The criticality rule reads its settings from `criticality` in
`config/energy/energy.yaml`:

| Setting | Default | Effect |
| --- | --- | --- |
| `network` | inferred-provided | The network that `build_energy_criticality` analyses, with the region added: `inferred-provided` or `inferred-osm`. |
| `max_radial_line_voltage_kv` | 35 | Lines above it, and the transformers between them, form the transmission network, in meshed operation (power flow); the lines and transformers at or below it form the distribution network, in radial operation (connectivity). The demand shares use it too. Keep it between the two voltages (see "Criticality" above). |
| `grid_forming_carriers` | thermal, hydro | Carriers of the plants that can supply a part of the network cut off from the rest (grid-forming plants). |
| `line_circuits` | `Power Transmission/ceb_line_circuits.csv` | Each CEB line's route, design voltage and circuits, for the power flow. Optional. |
| `line_types` | 149-AL1/24-ST1A for lines designed for 66 kV, 243-AL1/39-ST1A for 132 kV | The PyPSA line type of one circuit, which sets a line's default rating and reactance in the power flow. |

The components and service areas take their names from the network, which has
them from `substation_names` at the top of the file. `criticality.csv` has a
row for every component, the distribution network included, so it is the table
to map. `unmet_peak_due_to_ratings_mw` gives the unmet demand that the ratings of
lines and transformers add to a failure solved by the power flow; it is zero
for every failure with the default ratings.

## Outputs

- `data/processed/energy/<model_data>/networks/<network>/`, one folder per
  network:
  - `<network>.nc`: the [PyPSA](https://pypsa.org/) network, with its
    metadata (inputs, settings, checksums) in `<network>_metadata.json`;
  - `geoparquet/`: the nodes (buses, with their voltages) and edges (lines and
    transformers, told apart by `component_type`) for GIS;
  - `inferred_distribution/`: for the inferred networks, the road network as
    CSV tables;
  - `generators.csv`, `lines.csv` and `validation.json`, for review;
    `validation.json` compares the network with CEB's published line length
    (479 km of 66 kV lines; 10,492 km of all lines) and installed capacity.
- `data/processed/energy/<model_data>/demand/<network>/`:
  - `service_areas.geoparquet`: the service area of each supply point, with
    its name;
  - `service_weights_substations.csv` and `service_weights_nodes.csv`: each
    area's and each node's share of its island's demand, with each area's
    name in the first;
  - `demand_levels.csv`: each island's peak and average demand, with its
    source.
- `data/results/energy/<date>-results/criticality/<network>/`, where `<date>`
  is the date of the pack:
  - `criticality.csv`: one row per substation, transmission line,
    transmission transformer, plant, distribution line and distribution
    transformer (`asset_type`), with `unmet_mwh_per_day` and `unmet_peak_mw`
    when that component fails; `unmet_peak_due_to_ratings_mw`, the part of
    `unmet_peak_mw` due to the ratings of lines and transformers, empty for the
    distribution network; `in_service`, false for a line or transformer of the
    distribution network that radial operation leaves open; `method`,
    `power_flow` or `connectivity`; `line_ids`, the network's lines that make
    up a transmission line, or the distribution line itself; `inferred`, true
    where the network marks the component as estimated, as it marks the
    distribution lines of the inferred networks; and, for a line or
    transformer, `inferred_in_service`, true where the analysis, not the
    network, set whether it is in service. The `asset_id` of a distribution
    line or transformer is its `asset_id` in the network's edges layer;
  - `criticality_by_area.csv`: one row for each failure and each service
    area left with unmet demand, with the same two quantities; a line or
    transformer of the distribution network has one row, for its own area, and
    neither table lists the nodes it cuts off. `area_bus_id` names the area by the bus of its substation (or
    power station, on Rodrigues), which `service_weights_nodes.csv` links to
    the nodes of the distribution network, and `area_name` by the substation's
    name. When demand is unmet with nothing failed, a failure can move that
    shortfall from one area to another, so a failure's areas can add up to
    more than its value in `criticality.csv`;
  - `line_ratings.csv`: the rating of each transmission line segment
    (`rating_mva`), with its line (`asset_id`), its design voltage
    (`design_voltage_kv`), its circuits, its nominal voltage
    (`nominal_voltage_kv`), and `inferred_rating`, true where the rating is a
    default rather than the network's own;
  - `metadata.json`: the inputs and settings, the unmet demand with nothing
    failed, counts of components, and any warning about
    `max_radial_line_voltage_kv`.

The notebooks in `notebooks/energy/` show the inputs, the networks and the
criticality results.

## Limitations

- The estimated distribution lines show where lines probably run, not where
  they are. On Mauritius they follow 5,942 km of the 6,091 km of drivable
  roads, 4,618 km (44%) less than the 10,560 km of lines at 22 kV and below in
  the annual report (p. 60): 4,100 km at 22 and 6.6 kV and 6,460 km at 400 and
  230 V. CEB's lengths count every line built, open or closed, so they compare
  with all the estimated lines, not only those in service. The low-voltage
  lines alone are about as long as all the drivable roads, so most
  medium-voltage lines must share roads with them: CEB counts both lines on
  such a road, where the estimate has one. Shared roads can explain at most
  4,100 km of the gap; the other 500 km or more are lines away from the
  drivable roads or several circuits along one road. On Rodrigues, the
  estimate has 271 km of lines, 52% less than the 567 km in the annual report
  (pp. 98–99).
- The 66 kV lines of the network run along 305 km of routes and carry 440 km
  of circuits on CEB's map, 8% less than the 479 km in the annual report
  (p. 60): 442 km overhead and 37 km underground.
- Rodrigues has no CEB network data, so there is no substation or 66 kV line
  between its plants. An island with no power asset at all gets a placeholder
  substation on its roads.
- Rooftop solar and plants with no location yet are left out.
- The voltages and capacities in the networks are defaults, which data from
  CEB would replace. The power flow, the only part that rates lines, rates
  them by standard line types until CEB provides its ratings.
- The rule does not model switching: a failed substation cuts off its whole
  service area, and a failed distribution line the nodes downstream of it,
  until the repair, even where an operator could restore supply sooner through
  another path. The energy not supplied after a single failure is therefore an
  upper bound; it overstates less when a hazard also damages the lines that
  could restore supply. In 2024, an interruption to CEB's customers lasted 1.8
  to 3.2 hours on average, by region (annual report, p. 66).
- The service areas and the radial paths follow the roads: each node is
  supplied from the substation nearest along them. Where roads are sparse, in
  less populated places, that substation is less likely to be the one that
  supplies the node; the rule is the same everywhere, so the error is of the
  same kind across the islands.
- The build joins each substation to the roads at one point (Champagne at
  two, one through the power station next to it), so the paths from a
  substation start on one or two road segments, as if it had one or two
  feeders. At each of the 18 substations on Mauritius, the distribution line
  whose failure leaves the most demand unmet is one of these first segments,
  with 55–100% of the area's peak demand; a real substation divides its area
  between several feeders.
- The criticality analysis fails one component at a time. The unmet demand
  when a hazard damages several components at once is not the sum of the
  single-failure values: a substation fed by two lines keeps its supply when
  either line fails, but loses it all when both do.
- Every plant, solar and wind included, can produce up to its installed
  capacity, so the criticality analysis may underestimate shortages of
  generation.
- The CTSAV plant is connected to Combo, the nearest substation; CEB's map
  connects it to Union Vale.
