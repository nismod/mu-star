# Island water supply model: decisions for review

The island model (`snakemake -c1 water_island`, see [Water](../infrastructure-water.md#island-water-supply-model))
needed choices the data do not settle. Each is tagged `[D#]` in
[`config/water/island.yaml`](../../../config/water/island.yaml) or the code. Fill in the
reviewer column. Changes to most rows need only the config.

| # | Decision | Choice made | Alternatives | Effect on results | Reviewer decision |
|---|---|---|---|---|---|
| D1 | Model period and opening storage | February 2020 to December 2024, opening from January 2020 Digest mean levels. All seven Digest reservoirs, including Bagatelle, have levels from then. | Start 2015 without Bagatelle (no levels before 2020); add Bagatelle when it was commissioned in 2017. | Five years: one SWIO cyclone season dominates (early 2022). | |
| D2 | Potable demand | Each zone's recorded production (Digest Table 40): surface plus borehole. Boreholes supply their recorded volume. | Population-based demand; allow boreholes to flex up to a capacity. | Unserved demand counts against what was actually produced, so the baseline should be close to zero with good inflows. | |
| D3 | Reservoir inflow | Effective catchment area, so basin-average SWIO runoff matches each Water Resources Unit regulated yield. Mare aux Vacoas has no yield: local 13 km² plus its feeder volumes (Tatamaka about 15, Parc aux Cerfs 1.75 Mm³/yr). Effective areas: Mare aux Vacoas 27.8, Mare Longue 19.1, Piton du Milieu 6.9, Midlands 33.9, La Nicoliere 1.1, Bagatelle 30.2, La Ferme 45.8 km². | Local areas only (reservoirs then empty within months); delineate catchments from the DEM; model feeders as transfers. | Inflow volumes are scaled to the published yields, but their timing is still SWIO's. | |
| D4 | Reservoirs modelled | The seven Digest reservoirs. La Ferme supplies only non-potable demand. Tamarind Falls, Eau Bleue, Valetta, Dagotier, Diamamouve and Solitude are not modelled. | Add irrigation and hydropower reservoirs with their releases. | Their runoff reaches rivers unregulated. | |
| D5 | Plant to zone links | From the plant register's "zones served": Pailles to Port Louis; Bagatelle to Port Louis and Lower Plaines Wilhems; La Nicoliere to Port Louis and North; La Marie to Upper and Lower Plaines Wilhems; Piton du Milieu to East and South; Savanne/Mont Blanc, La Flora and Rivière du Poste to South. | CWA supply-area maps, if available. | Sets which zones share a plant's outage. | |
| D6 | Unlisted surface supply | Each zone may also draw, uncapped, from nearby basin rivers after environmental flows: Port Louis X; North A, Z, Y; East B, C, D, F; South G, H, I, K–N; Upper Plaines Wilhems T, S; Lower Plaines Wilhems U, V. | **Proposed:** cap the total at about 70,000–80,000 m³/day, the capacity CWA's roughly 40 mobile pressure filters imply (CWA 2020–21: 468,400 m³/day installed, less the 7 major plants). | They supply 141,000 m³/day on average (up to 295,000), about twice the implied capacity. A cap would move about 25 Mm³/yr to unserved, mostly in North, East and Upper Plaines Wilhems. | |
| D7 | Transfers | The La Nicoliere feeder canal (4.25 m³/s), fed by Midlands storage and by Grand River South East flow (basin E) after environmental flows. Feeders into Mare aux Vacoas and La Ferme are folded into D3. | Midlands storage only (then La Nicoliere WTP runs at half capacity); model each feeder as a transfer. | The canal carries 66 Mm³/yr. Midlands mean storage is 72%, against 85% observed. | |
| D8 | Outage month | One month, the lowest runoff over the supplying basins (January 2022), for every asset. | Each asset's own worst month; several months; a dry-season month from observations. | With SWIO's reversed seasons, the month chosen is not a realistic dry season. | |
| D9 | Zone positions | Main town of each zone, used only to draw the system diagram. | Supply-zone polygons, if CWA can provide them. | Diagram only. | |
| D10 | Reservoir reserve and minimum | Below 30% of capacity, stored water is held back from all supply, checked at the start of each month. A hard minimum of 20% stops a reservoir emptying within a month. | Monthly rule curves; rationing in steps; a forward-looking allocation. | Modelled storage bottoms out at 20%. Observed 2020–2024 lows were 19% (La Ferme) to 62% (Mare Longue). | |
| D11 | Reservoir releases to rivers | A reservoir passes downstream at most its own inflow. Stored water goes only to plants, transfers and non-potable demand. | Compensation-flow rules from the Water Resources Unit. | Stops stored water being released to meet environmental flow targets at basin outlets. | |
| D12 | River intakes without a stated basin | Savanne/Mont Blanc takes from basin P; La Flora and Rivière du Poste from basin J. Rivière du Poste is not in the plant register: its position is on the river's course in the named river network. | The basins of the named rivers' intakes, if CWA can locate them. | Small plants (2,000–15,000 m³/day). | |
| D13 | Priorities | Environmental flows, then potable demand (all zones equally), then non-potable demand, then storage. Within potable supply, the model prefers named river intakes, then unlisted intakes, then reservoir storage (`config/water/costs.csv`). | Priority by zone; proportional rationing. | With equal zone priority, a shortage has no single split between zones. Per-zone outage columns can move shortages between zones; totals are unaffected. | |
| D14 | Non-potable demand | Agricultural and industrial surface water from Digest Table 33, spread evenly over each year. Reservoir volumes (about 63 Mm³/yr) go to La Nicoliere (47, its 71 yield less its plant's 24) and La Ferme (17), in proportion. River volumes (about 229 Mm³/yr) are shared between zones by cropland (ESA WorldCover 2021, 389 km²) in each zone's basins. Groundwater use (about 11 Mm³/yr) is not modelled. | Scheme-level irrigation data from the Irrigation Authority; seasonal irrigation profiles. | Cropland is concentrated in the north (basin A holds 18%) and the east and south (C, E, I), so North has the largest non-potable demand (104 Mm³/yr) and 30% of it is unserved. The LULC vector layer is not used: it is WorldCover vectorised with its class labels permuted. | |
| D15 | Plant capacities | The register's, except where a CWA annual report gives a figure (see [proposed revisions](#plant-capacity-revisions)). | Keep the register's values throughout. | La Marie +10,000 m³/day, Bagatelle +3,000 m³/day and Rivière du Poste +15,000 m³/day (new). | |
| D16 | Non-potable access to storage | Non-potable demand draws on a reservoir only above 50% of capacity. Between 30% and 50%, stored water goes to potable supply only. | No tier (irrigation then empties La Nicoliere each month and its plant runs at half capacity); a seasonal curve. | La Nicoliere WTP runs at 92% of capacity, and La Nicoliere's non-potable demand is 96% met. | |

## Plant capacity revisions

The register's capacities come from the CWA 2018–19 annual report. The CWA 2016–17 and 2020–21
annual reports (in `incoming/Infrastructure/CWA Reports/`) give the following.

| Plant | Register (m³/day) | Evidence | Status in the model |
|---|---|---|---|
| La Marie | 120,000 | 130,000: old 60,000 and new 70,000 (CWA 2016–17, Table 1) | **Applied: 130,000** |
| Bagatelle | 57,000 | 60,000 rapid gravity filter (CWA 2020–21 projects list) | **Applied: 60,000** |
| Rivière du Poste | Not in register | 15,000 (CWA 2016–17, Table 1), serving DWS South | **Added: 15,000** |
| La Nicoliere | 66,000 | 66,000 (2016–17); to be "rehabilitated and its treatment capacity extended to 100,000" (2016–17 plans; register's proposed capacity) | Kept at 66,000. **Proposed scenario: 100,000.** It runs at capacity in 52 of 59 months, and North is 14.0% unserved. |
| Piton du Milieu | 37,000 | 27,000 (2016–17); contract C2020/75 to increase it "up to 50,000" | Kept at 37,000. **Proposed scenario: 50,000** once completion is confirmed. |
| Savanne/Mont Blanc | 10,000 | 10,000 (2016–17); contract C2020/72 to increase it "up to 15,000" | Kept at 10,000. **Proposed scenario: 15,000.** |
| Pailles | 80,000 | 80,000 (2016–17) | Unchanged |
| Pont Lardier (planned) | Not in register | 15,000 new plant, contracts C2020/65–66 | **Proposed scenario**, if built |
| Mobile pressure filters | Not in register | About 40 units; 468,400 m³/day installed in total (2020–21), about 70,000–80,000 m³/day beyond the major plants | Represented by uncapped unlisted intakes (D6). **Proposed:** cap. |

Inflows come from SWIO runoff despite its poor validation. That decision is recorded in
[Water](../infrastructure-water.md#catchment-inflow-method).
