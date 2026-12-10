# Island water supply model: decisions for review

The island model (`snakemake -c1 water_island`, see [Water](../infrastructure-water.md#island-water-supply-model))
needed choices the data do not settle. Each is tagged `[D#]` in
[`config/water/island.yaml`](../../../config/water/island.yaml), in the code, or in the
`decision` column of the curated supply network tables. Fill in the reviewer column.

The model is built from data. The configuration holds only model parameters. These are
the period, storage fractions, the zone eligibility threshold, the unlisted intake
capacity and the non-potable land class. The supply system itself is read from three
dated snapshots in `data/incoming/Infrastructure/`. Each has a README listing what was
added and why:

- `Reservoirs and Dams/Reservoirs and Dams 20261210/reservoirs.gpkg` adds published catchment areas, regulated yields and feeder volumes, with sources.
- `Water Treatment Plant 20261210/wtp.gpkg` holds current capacities with sources, Rivière du Poste and proposed capacities.
- `Water Supply Network 20261210/` holds the curated links: zones, plant intakes, plants to zones, transfers and non-potable reservoirs. Every row cites a source.

A choice that belongs to the system changes the data. A choice about modelling changes the
configuration.

| # | Decision | Choice made | Alternatives | Effect on results | Reviewer decision |
|---|---|---|---|---|---|
| D1 | Model period and opening storage | February 2020 to December 2024, opening from January 2020 Digest mean levels. All seven Digest reservoirs, including Bagatelle, have levels from then. | Start 2015 without Bagatelle (no levels before 2020); add Bagatelle when it was commissioned in 2017. | Five years: one SWIO cyclone season dominates (early 2022). | |
| D2 | Zones and potable demand | The six CWA supply zones in `zones.csv`. Demand is each zone's recorded production (Digest Table 40): surface plus borehole. Boreholes supply their recorded volume. | Population-based demand; allow boreholes to flex up to a capacity. | Unserved demand counts against what was actually produced. | |
| D3 | Reservoir inflow | Local catchments are delineated from the LiDAR DEM. Each outlet is the cell draining most area on or beside the reservoir's water surface (WorldCover permanent water). The effective catchment is the larger of the local area and the area whose basin-average SWIO runoff gives the WRU regulated yield. Mare aux Vacoas has no yield, so it takes its local area plus its feeder volumes (Tatamaka about 15, Parc aux Cerfs 1.75 Mm³/yr). La Nicoliere, fed by a modelled transfer, keeps its local area. | Use the WRU local areas; model feeders as transfers. | Delineated against WRU local areas (km²): La Nicoliere 6.7 vs 1.1, La Ferme 20.6 vs 19.6, Mare Longue 3.2 vs 6.5, Mare aux Vacoas 10.0 vs 13.0, Piton du Milieu 7.0 vs 6.3, Midlands 14.4 vs 17.2, Bagatelle 14.7 vs 25.9. Only La Nicoliere and Mare aux Vacoas change their effective areas (6.7 from 1.1; 24.7 from 27.8): elsewhere the yield sets them. Inflow timing is still SWIO's. | |
| D4 | Reservoirs modelled | Every registered reservoir with Digest level records: seven. La Ferme supplies only non-potable demand. Tamarind Falls, Eau Bleue, Valetta, Dagotier, Diamamouve and Solitude are not modelled. | Add irrigation and hydropower reservoirs with their releases. | Their runoff reaches rivers unregulated. | |
| D5 | Plant to zone links | `plant-zones.csv`, from the plant register's "zones served": Pailles to Port Louis; Bagatelle to Port Louis and Lower Plaines Wilhems; La Nicoliere to Port Louis and North; La Marie to Upper and Lower Plaines Wilhems; Piton du Milieu to East and South; Savanne/Mont Blanc, La Flora and Rivière du Poste to South. | Plant service areas from the pipe network (see [future work](#possible-future-work)). | Sets which zones share a plant's outage. | |
| D6 | Which basins a zone draws on | Derived from the CWA zone pipe networks. Each basin is shared between zones by the length of each zone's pipes inside it (`basin-zones.parquet`). A zone may draw unlisted potable supply from a basin's rivers if it holds at least 20% of the basin's pipe length. It draws non-potable supply from the same basins. Service reservoirs' zone codes are reported alongside as a check. | Service reservoir counts (169 points rather than 4,530 km of pipe); hand-picked lists. | Eligible basins: Port Louis V, X; North A, B, Y, Z; East B–F; South F–N, P, Q; Upper Plaines Wilhems E, T, W; Lower Plaines Wilhems Q–S, U–W. Compared with the old hand lists, W now belongs mostly to the Plaines Wilhems zones (68% Upper, 28% Lower) rather than Port Louis. | |
| D7 | Transfers | `transfers.csv`: the La Nicoliere feeder canal (4.25 m³/s), fed by Midlands storage and by Grand River South East flow (basin E) after environmental flows. Feeders into Mare aux Vacoas and La Ferme are folded into D3. | Model each feeder as a transfer. | The canal carries 60 Mm³/yr. The only canal gauge with records, E008A at Bois Clair, averaged 53 Mm³/yr over 1999–2010. Their seasonal cycles correlate at 0.21. | |
| D8 | Outage month | One month, the lowest runoff over the supplying basins (January 2022), for every asset. | Each asset's own worst month; several months; a dry-season month from observations. | With SWIO's reversed seasons, the month chosen is not a realistic dry season. | |
| D9 | Zone positions | The length-weighted centroid of each zone's pipes, used only to draw the system diagram. | Supply-zone polygons, if CWA can provide them. | Diagram only. | |
| D10 | Reservoir reserve and minimum | Below 30% of capacity, stored water is held back from all supply, checked at the start of each month. A hard minimum of 20% stops a reservoir emptying within a month. | Monthly rule curves; rationing in steps; a forward-looking allocation. | Modelled storage bottoms out at 20%. Observed 2020–2024 lows were 19% (La Ferme) to 62% (Mare Longue). | |
| D11 | Reservoir releases to rivers | A reservoir passes downstream at most its own inflow. Stored water goes only to plants, transfers and non-potable demand. | Compensation-flow rules from the Water Resources Unit. | Stops stored water being released to meet environmental flow targets at basin outlets. | |
| D12 | River intakes without a stated basin | `plant-intakes.csv`: Savanne/Mont Blanc takes from basin P; La Flora and Rivière du Poste from basin J. | The basins of the named rivers' intakes, if CWA can locate them. | Small plants (2,000–15,000 m³/day). | |
| D13 | Priorities | Environmental flows, then potable demand (all zones equally), then non-potable demand, then storage. Within potable supply, the model prefers named river intakes, then unlisted intakes, then reservoir storage (`config/water/costs.csv`). | Priority by zone; proportional rationing. | With equal zone priority, a shortage has no single split between zones. Per-zone outage columns can move shortages between zones; totals are unaffected. | |
| D14 | Non-potable demand | Agricultural and industrial surface water from Digest Table 33, spread evenly over each year. Reservoir volumes (about 63 Mm³/yr) go to the reservoirs in `non-potable-reservoirs.csv`, in proportion to their non-potable yield: regulated yield less the annual capacity of the plants they feed (La Nicoliere 46.9, La Ferme 17.0 Mm³/yr). River volumes (about 229 Mm³/yr) are shared between zones by the cropland in their basins (ESA WorldCover 2021, weighted by D6's shares). Groundwater use (about 11 Mm³/yr) is not modelled. | Scheme-level irrigation data from the Irrigation Authority; seasonal irrigation profiles. | North has the largest non-potable demand (105 Mm³/yr); 27% of non-potable demand is unserved overall. | |
| D15 | Plant capacities | The snapshot register's current capacities, cited per plant (see [capacity revisions](#plant-capacity-revisions)). Proposed capacities are recorded but not used. | Keep the original register's values. | La Marie +10,000 m³/day, Bagatelle +3,000 m³/day and Rivière du Poste +15,000 m³/day (new). | |
| D16 | Non-potable access to storage | Non-potable demand draws on a reservoir only above 50% of capacity. Between 30% and 50%, stored water goes to potable supply only. | No tier (irrigation then empties La Nicoliere each month); a seasonal curve. | La Nicoliere WTP runs at 98% of capacity, at capacity in 57 of 59 months. La Nicoliere's non-potable demand is 87% met. | |
| D17 | Unlisted intake capacity | Surface supply that the register doesn't name is capped at 75,000 m³/day in total. It stands in for about 40 mobile pressure filters (CWA 2020–21: 468,400 m³/day installed, about 70,000–80,000 beyond the major plants). The cap is shared between zones by their surface production. | Uncapped (previous runs); a cap per basin. | **The largest change in results.** Unlisted supply falls from 141,000 to 55,000 m³/day on average. Unserved potable demand rises from 17 to 44 Mm³/yr (5.5% to 13.9%), with some shortfall in every month. Worst hit: North 25%, East 21%, Upper Plaines Wilhems 20%. The modelled plants (400,000 m³/day) plus the cap can't deliver the Digest's surface production (about 463,000 m³/day) whenever reservoirs are low. | |

## Plant capacity revisions

The original register's capacities come from the CWA 2018–19 annual report. The CWA 2016–17
and 2020–21 annual reports (in `incoming/Infrastructure/CWA Reports/`) give the following.
Applied values are in the 20261210 plant snapshot with their sources.

| Plant | Original register (m³/day) | Evidence | Status in the model |
|---|---|---|---|
| La Marie | 120,000 | 130,000: old 60,000 and new 70,000 (CWA 2016–17, Table 1) | **Applied: 130,000** |
| Bagatelle | 57,000 | 60,000 rapid gravity filter (CWA 2020–21 projects list) | **Applied: 60,000** |
| Rivière du Poste | Not in register | 15,000 (CWA 2016–17, Table 1), serving DWS South | **Added: 15,000.** Located from the `mstar_wtp_named` layer, 200 m from La Flora: confirm they are two plants. |
| La Nicoliere | 66,000 | 66,000 (2016–17); to be "rehabilitated and its treatment capacity extended to 100,000" (2016–17 plans) | Kept at 66,000; proposed 100,000 recorded. **Proposed scenario.** It runs at capacity in 57 of 59 months, and North is 25% unserved. |
| Piton du Milieu | 37,000 | 27,000 (2016–17); contract C2020/75 to increase it "up to 50,000" | Kept at 37,000; proposed 50,000 recorded. **Proposed scenario** once completion is confirmed. |
| Savanne/Mont Blanc | 10,000 | 10,000 (2016–17); contract C2020/72 to increase it "up to 15,000" | Kept at 10,000; proposed 15,000 recorded. **Proposed scenario.** |
| Pailles | 80,000 | 80,000 (2016–17) | Unchanged |
| Pont Lardier (planned) | Not in register | 15,000 new plant, contracts C2020/65–66 | Not added: location unknown. **Proposed scenario**, if built. |
| Mobile pressure filters | Not in register | About 40 units; 468,400 m³/day installed in total (2020–21), about 70,000–80,000 m³/day beyond the major plants | Represented by unlisted intakes, capped at 75,000 (D17). |

## Open items to verify

These came from `Natural/Rivers/mauritius_water_all_layers.gpkg`, layer
`mstar_georef_river_network`. That graph is too unreliable to model from: it is mostly
duplicated, with misplaced nodes and conflicting labels. Each item needs another source
before it is modelled.

- A Rivière du Rempart feed to the La Nicoliere feeder canal at Bois Clair (HDB E01 sits beside E008a "Nicoliere Feeder @ Bois Clair").
- Beau Champ WTP and its diversion from the Grand River South East (basin E).
- The Deep River canal and its Beau Champ extension (basin E).
- Sans Souci dam (basin E).

## Possible future work

Not planned. Plant service areas could be derived from the CWA pipe network, as a network
Voronoi from each plant. This would replace or check the curated plant-to-zone links (D5).
An exploratory run found the following:

- **Cleaning needed:** the six zone pipe files (about 4,530 km) need splitting at junctions, noding at crossings and bridging gaps of up to 50 m before they form one network.
- **What it gets right:** a plain network Voronoi matches the CWA zones for 73% of pipe length.
- **What it gets wrong:** it ignores capacity. In the South especially, tiny La Flora "serves" most of the zone.
- **Further input needed:** zone valves, missing trunk mains between plants and zones, and a capacity-aware assignment.

Inflows come from SWIO runoff despite its poor validation. That decision is recorded in
[Water](../infrastructure-water.md#catchment-inflow-method).
