"""Unmet demand when each component of the network is failed individually in turn (N-1 criticality): a linear optimal
power flow for the meshed network, connectivity below it.

``max_radial_line_voltage_kv`` (35 kV by default) splits the network. The lines above it, and the transformers between
two buses above it, form the transmission network, in meshed operation: each substation, transmission line,
transmission transformer and power plant is failed individually in turn and the network is solved as a linear optimal
power flow (PyPSA, HiGHS) at peak and at average demand, first with nothing failed. The lines and transformers with
neither end above it form the distribution network, in radial operation: each of its lines and transformers is failed
individually in turn from the connectivity of the network (``energy.connectivity``), which without switching gives the
same unmet demand as a power flow. The power flow:

- Buses are the points where the transmission lines and transformers meet, at the voltage the network gives them. A
  supply point's demand, and a plant, sit on the transmission bus that transformers join their bus to: of those
  reached through the fewest transformers, the one of lowest voltage. An island without transmission lines
  (Rodrigues) is one bus with all its plants and demand.
- A line's rating (``s_nom``) and reactance (``x``) are the ones the network gives it where the network marks them as
  given (``s_nom_inferred`` and ``x_inferred`` false). Otherwise they are defaults from the PyPSA line type of the
  line's design voltage: the line's number of circuits times the rating of one circuit at the line's nominal
  voltage, and the type's reactance per km times the line's length, divided by its circuits. A line circuits table
  (on Mauritius, ``ceb_line_circuits.csv``) gives each line's route, design voltage and circuits; without one, each
  line has one circuit, designed for the voltage it runs at. The segments of one route fail together; without a
  table, a route is the run of segments between two supply points, plants, transformers or junctions.
- A transmission transformer has the rating and reactance the network gives it, and is failed individually. A failed
  substation takes its transmission bus with it, and the buses that transformers join to that bus; on an island that
  is one bus, it takes its own demand and plants. The transformers between the transmission and distribution networks
  fail with their substation.
- Lines and transformers the network marks as out of service (``in_service`` false) are open, left out of the power
  flow.
- After a failure, lines and transformers can carry up to their full rating: each failure is modelled, so no margin is
  kept for failures left out.
- A supply point's demand is its share of its island's peak or average demand (``energy.demand``).
- Demand that cannot be supplied is shed. A part of the network cut off from the rest keeps supply only if it has a
  plant of a ``grid_forming_carriers`` type (thermal, hydro): solar and wind farms disconnect when they lose the grid.

Unmet demand is the demand the network cannot supply: demand minus supply, at each supply point. The unmet demand of
a failure is the rise in the total demand shed over that with nothing failed. At each supply point it is the rise at
that point; when demand is shed with nothing failed, a failure can move that shedding from one point to another, so
the points can add up to more than the total. Each failure gives two quantities: the unmet demand at peak demand
(MW), and the unmet energy per day of outage (MWh), which is the unmet demand at average demand over 24 hours. The
per-day value is exact when whole areas lose supply and too low for shortfalls that occur only near peak. Each
failure that leaves demand unmet at peak is solved again without the ratings of lines and transformers, to give the
part due to the ratings. The failure of a line or transformer of the distribution network starts from the supply that
the power flow gives each area with nothing failed.

``criticality.csv`` has a row for each component, with the ``method`` that gave it (``power_flow`` or
``connectivity``) and two markers of what the analysis assumed: ``inferred``, where the network marks the component
as estimated rather than taken from data, and, for a line or transformer, ``inferred_in_service``, where the analysis,
not the network, set whether it is in service. The power flow is meant for the transmission network in meshed
operation, so ``transmission_lines`` stops with an error when ``max_radial_line_voltage_kv`` puts lines of the
estimated distribution network into it.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd
import pypsa

from energy.connectivity import distribution_failures, given_in_service, substation_buses
from energy.demand import DEFAULT_MAX_RADIAL_LINE_VOLTAGE_KV

logger = logging.getLogger(__name__)

DEFAULT_LINE_TYPES = {66: "149-AL1/24-ST1A 110.0", 132: "243-AL1/39-ST1A 110.0"}
# Carriers of the plants that can supply a part of the network cut off from the rest (grid-forming plants). Solar and
# wind farms disconnect when they lose the grid.
DEFAULT_GRID_FORMING_CARRIERS = ("thermal", "hydro")
SHED_COST_PER_MWH = 10_000.0  # plants cost nothing, so demand is shed only when it cannot be supplied
UNLIMITED_MVA = 1e6
MIN_REACTANCE_OHM = 1e-3  # for line segments of almost no length
TOLERANCE_MW = 1e-6
HOURS_PER_DAY = 24
LEVELS = ("peak", "average")
QUANTITIES = ("unmet_mwh_per_day", "unmet_peak_mw")
ASSET_TYPES = (
    "substation",
    "transmission_line",
    "transmission_transformer",
    "plant",
    "distribution_line",
    "distribution_transformer",
)
# Each component of the power flow, its markers and what its failure takes out (see failure_assets).
FAILURE_COLUMNS = (
    "asset_id",
    "asset_type",
    "name",
    "island",
    "inferred",
    "inferred_in_service",
    "lines",
    "transformers",
    "buses",
    "plants",
    "points",
)
CRITICALITY_COLUMNS = (
    "asset_id",
    "asset_type",
    "name",
    "island",
    "inferred",
    "line_ids",
    "unmet_mwh_per_day",
    "unmet_peak_mw",
    "unmet_peak_due_to_ratings_mw",
    "in_service",
    "inferred_in_service",
    "method",
)
# Time of one solve of the power flow on one core of an Apple M1 Max laptop, timed on made-up meshed networks: 4 s
# at 1,000 buses, 23 s at 3,000 and 6 minutes at 10,000, so about the 1.9th power of the number of buses.
SECONDS_PER_SOLVE_AT_1000_BUSES = 4.0
SOLVE_TIME_EXPONENT = 1.9
RUN_TIME_WARNING_HOURS = 1.0


@dataclass(frozen=True)
class TransmissionModel:
    """The transmission network solved for each failure.

    ``buses``: index bus; ``island`` and ``v_nom`` (kV). ``lines``: index line_id; ``bus0``, ``bus1``, ``route``,
    ``v_nom`` (nominal voltage, kV), ``design_voltage_kv``, ``circuits``, ``s_nom`` (MVA), ``inferred_rating``
    (whether ``s_nom`` is a default) and ``x`` (ohm). ``transformers``: index transformer; ``bus0``, ``bus1``,
    ``s_nom`` (MVA) and ``x`` (per unit of ``s_nom``). ``plants``: index generator; ``bus``, ``p_nom`` (MW) and
    ``carrier``. ``supply_points``: index supply point (network bus_id); ``bus`` and ``island``. The linear optimal
    power flow has no losses, so the model has no resistances.
    """

    buses: pd.DataFrame
    lines: pd.DataFrame
    transformers: pd.DataFrame
    plants: pd.DataFrame
    supply_points: pd.DataFrame


@dataclass(frozen=True)
class CriticalityOutputs:
    criticality: Path
    by_area: Path
    line_ratings: Path
    metadata: Path


def read_line_circuits(path: Path) -> pd.DataFrame:
    """Read a line circuits table: ``line_id``, ``route``, ``design_voltage_kv`` and ``circuits``, indexed by line_id.

    An optional ``ends`` column names each route.
    """
    table = pd.read_csv(path, comment="#")
    missing = {"line_id", "route", "design_voltage_kv", "circuits"} - set(table.columns)
    if missing:
        raise ValueError(f"{path}: missing columns {sorted(missing)}")
    if table["line_id"].duplicated().any():
        raise ValueError(f"{path}: line_id appears more than once")
    return table.set_index("line_id")


def _inferred(table: pd.DataFrame) -> pd.Series:
    """Return whether the network marks each row as estimated rather than taken from data (its ``inferred`` column;
    false where it has none)."""
    flags = table["inferred"] if "inferred" in table else pd.Series(False, index=table.index)
    return flags.where(flags.notna(), False).astype(bool)


def _ends_above(
    branches: pd.DataFrame, network: pypsa.Network, max_radial_line_voltage_kv: float
) -> tuple[pd.Series, pd.Series]:
    """Return, for each line or transformer of ``branches``, whether its ``bus0`` and whether its ``bus1`` is above
    ``max_radial_line_voltage_kv``."""
    voltage = network.buses["v_nom"].astype(float)
    return tuple(branches[end].map(voltage).gt(max_radial_line_voltage_kv) for end in ("bus0", "bus1"))


def transmission_lines(network: pypsa.Network, max_radial_line_voltage_kv: float) -> pd.DataFrame:
    """Return the transmission lines, those above ``max_radial_line_voltage_kv``, with their nominal voltage
    (``v_nom``, kV): the lines of the power flow, and those the network marks as out of service.

    The power flow is meant for the transmission network in meshed operation. Raises ValueError when a line joins
    buses of two voltages, or when ``max_radial_line_voltage_kv``, set below the voltage of the distribution lines,
    puts lines of the estimated distribution network (``inferred``) into it.
    """
    above0, above1 = _ends_above(network.lines, network, max_radial_line_voltage_kv)
    lines = network.lines[above0 | above1]
    voltage0 = lines["bus0"].map(network.buses["v_nom"]).astype(float)
    voltage1 = lines["bus1"].map(network.buses["v_nom"]).astype(float)
    setting = f"max_radial_line_voltage_kv ({max_radial_line_voltage_kv:g} kV)"
    if not np.allclose(voltage0, voltage1):
        raise ValueError(f"a line above {setting} joins buses of different voltages")
    estimated = int(_inferred(lines).sum())
    if estimated:
        raise ValueError(
            f"{setting} puts {estimated:,} of the estimated distribution network's lines into the power flow, which "
            "would put them in meshed operation, with every line in service. Set it between the voltage of the "
            "distribution lines and that of the transmission lines."
        )
    return lines.assign(v_nom=voltage0)


def transmission_transformers(network: pypsa.Network, max_radial_line_voltage_kv: float) -> pd.DataFrame:
    """Return the transmission transformers, those between two buses above ``max_radial_line_voltage_kv``: the
    transformers of the power flow, and those the network marks as out of service.

    Raises ValueError when one of them has no rating (``s_nom``) or no reactance (``x``): the power flow takes both
    from the network.
    """
    above0, above1 = _ends_above(network.transformers, network, max_radial_line_voltage_kv)
    transformers = network.transformers[above0 & above1]
    for column, what in (("s_nom", "rating (s_nom, MVA)"), ("x", "reactance (x, per unit)")):
        missing = sorted(transformers.index[transformers[column].astype(float).le(0)])
        if missing:
            raise ValueError(f"transformers of the power flow need a {what} above zero: {missing[:5]}")
    return transformers


def distribution_branches(network: pypsa.Network, max_radial_line_voltage_kv: float) -> pd.DataFrame:
    """Return the lines and transformers of the distribution network: those with neither end above
    ``max_radial_line_voltage_kv``.

    Indexed by their ids, with ``asset_type`` (``distribution_line`` or ``distribution_transformer``), ``name`` (the
    network's, or the id), ``inferred`` (see ``_inferred``), ``bus0``, ``bus1``, ``length`` (km; zero for a
    transformer), ``source`` and ``in_service`` (see ``given_in_service``).
    """
    parts = []
    for table, asset_type in ((network.lines, "distribution_line"), (network.transformers, "distribution_transformer")):
        above0, above1 = _ends_above(table, network, max_radial_line_voltage_kv)
        table = table[~above0 & ~above1]
        parts.append(
            pd.DataFrame(
                {
                    "asset_type": asset_type,
                    "name": _names(table, "name"),
                    "inferred": _inferred(table),
                    "bus0": table["bus0"].astype(str),
                    "bus1": table["bus1"].astype(str),
                    "length": table["length"].astype(float) if "length" in table else 0.0,
                    "source": table["source"].fillna("").astype(str) if "source" in table else "",
                    "in_service": given_in_service(table),
                },
                index=table.index,
            )
        )
    return pd.concat(parts)


def _given(lines: pd.DataFrame, attribute: str, what: str) -> pd.Series:
    """Return each line's ``attribute`` where the network marks it as given (``<attribute>_inferred`` false), and NaN
    where it is to be a default.

    Raises ValueError when a value marked as given is not above zero.
    """
    column = f"{attribute}_inferred"
    flags = lines[column] if column in lines else pd.Series(True, index=lines.index)
    inferred = flags.where(flags.notna(), True).astype(bool)
    given = lines[attribute].astype(float).where(~inferred)
    missing = sorted(lines.index[~inferred & ~given.gt(0)])
    if missing:
        raise ValueError(f"lines whose {column} is false need a {what} above zero: {missing[:5]}")
    return given


def _transmission_bus(transformers: nx.Graph, bus: str, voltage: pd.Series) -> str | None:
    """Return the transmission bus (an index of ``voltage``, which gives its voltage) that transformers (the edges of
    ``transformers``) join ``bus`` to: of those reached through the fewest transformers, the one of lowest voltage.
    A transmission bus is joined to itself; None if transformers join ``bus`` to no transmission bus."""
    if bus not in transformers:
        return None
    hops = nx.single_source_shortest_path_length(transformers, bus)
    reached = sorted((count, voltage[other], other) for other, count in hops.items() if other in voltage.index)
    return reached[0][2] if reached else None


def _routes(lines: pd.DataFrame, ends: set[str]) -> pd.Series:
    """Return the route of each line: the run of segments between buses in ``ends`` or where lines branch.

    Segments join at a bus that only two lines meet and that is not in ``ends``. A route is named after the lowest of
    its segments' line_ids.
    """
    graph = nx.MultiGraph()
    graph.add_edges_from(
        (bus0, bus1, line_id) for line_id, bus0, bus1 in zip(lines.index, lines["bus0"], lines["bus1"])
    )
    segments = nx.Graph()
    segments.add_nodes_from(lines.index)
    for bus in graph.nodes:
        if bus not in ends and graph.degree(bus) == 2:
            segments.add_edge(*(line_id for _, _, line_id in graph.edges(bus, keys=True)))
    route = {line_id: min(part) for part in nx.connected_components(segments) for line_id in part}
    return pd.Series(route).reindex(lines.index)


def _line_parameters(
    network: pypsa.Network,
    lines: pd.DataFrame,
    line_circuits: pd.DataFrame | None,
    line_types: dict[int, str],
    ends: set[str],
) -> pd.DataFrame:
    """Return the route, design voltage, circuits, rating and reactance of each line of the power flow (``lines``,
    from ``transmission_lines``), as ``TransmissionModel.lines``; ``ends`` are the buses where a route ends."""
    voltage = lines["v_nom"].to_numpy()
    if line_circuits is None:
        circuits = pd.DataFrame(
            {"route": _routes(lines, ends), "design_voltage_kv": voltage.round().astype(int), "circuits": 1},
            index=lines.index,
        )
    else:
        unlisted = sorted(set(lines.index) - set(line_circuits.index))
        if unlisted:
            raise ValueError(f"line circuits do not match the network: missing {unlisted[:5]}")
        circuits = line_circuits.reindex(lines.index)
    count = circuits["circuits"].astype(float).to_numpy()
    if (count < 1).any():
        raise ValueError("every transmission line needs at least one circuit")
    design_voltage = circuits["design_voltage_kv"].astype(int)
    no_type = sorted(set(design_voltage) - set(line_types))
    if no_type:
        raise ValueError(f"no line type for the design voltages {no_type} kV")
    types = network.line_types.loc[design_voltage.map(line_types)]
    length = lines["length"].astype(float).to_numpy()
    given_rating = _given(lines, "s_nom", "rating (s_nom, MVA)")
    given_reactance = _given(lines, "x", "reactance (x, ohm)")
    default_rating = math.sqrt(3) * voltage * types["i_nom"].to_numpy() * count
    default_reactance = np.maximum(types["x_per_length"].to_numpy() * length / count, MIN_REACTANCE_OHM)
    return pd.DataFrame(
        {
            "bus0": lines["bus0"],
            "bus1": lines["bus1"],
            "route": circuits["route"].astype(str),
            "v_nom": voltage,
            "design_voltage_kv": design_voltage,
            "circuits": circuits["circuits"].astype(int),
            "s_nom": given_rating.fillna(pd.Series(default_rating, index=lines.index)),
            "inferred_rating": given_rating.isna(),
            "x": given_reactance.fillna(pd.Series(default_reactance, index=lines.index)),
        },
        index=lines.index,
    )


def transmission_model(
    network: pypsa.Network,
    supply_point_islands: pd.Series,
    *,
    line_circuits: pd.DataFrame | None = None,
    line_types: dict[int, str] | None = None,
    max_radial_line_voltage_kv: float = DEFAULT_MAX_RADIAL_LINE_VOLTAGE_KV,
) -> TransmissionModel:
    """Build the transmission model from the lines and transformers of ``network`` above
    ``max_radial_line_voltage_kv``.

    ``supply_point_islands`` maps each supply point (a substation, or a power station on an island with no
    substation) to its island, as in ``service_weights_substations.csv``. ``line_circuits`` (see
    ``read_line_circuits``) gives each line's route, design voltage and circuits; without it, each line has one
    circuit, designed for the voltage it runs at, and a route is the run of segments between two supply points,
    plants, transformers or junctions. ``line_types`` maps a design voltage (kV) to the PyPSA line type of one
    circuit. Raises ValueError when transformers join a supply point or plant to no transmission bus on an island
    that has transmission lines.
    """
    line_types = {int(kv): name for kv, name in (line_types or DEFAULT_LINE_TYPES).items()}
    # Where the network gives a line or transformer by its PyPSA type, as PyPSA-Earth's networks do, PyPSA works out
    # its reactance, and a transformer's rating, from the type.
    network.calculate_dependent_values()
    buses = network.buses
    meshed = transmission_lines(network, max_radial_line_voltage_kv)
    transformers = transmission_transformers(network, max_radial_line_voltage_kv)
    transmission_buses = sorted(
        set(meshed["bus0"]) | set(meshed["bus1"]) | set(transformers["bus0"]) | set(transformers["bus1"])
    )
    model_buses = buses.loc[transmission_buses, ["region", "v_nom"]].rename(columns={"region": "island"})
    model_buses = model_buses.astype({"island": str, "v_nom": float})
    networked = set(model_buses["island"])
    joined = nx.Graph()  # every transformer of the network, and each transmission bus, joined to itself
    joined.add_nodes_from(model_buses.index)
    joined.add_edges_from(zip(network.transformers["bus0"].astype(str), network.transformers["bus1"].astype(str)))

    def model_bus(bus: str, island: str, what: str) -> str:
        if island not in networked:
            return f"island::{island}"
        found = _transmission_bus(joined, bus, model_buses["v_nom"])
        if found is None:
            raise ValueError(f"{what}: transformers join {bus} to no transmission bus")
        return found

    supply_bus = {
        bus: model_bus(bus, island, f"supply point {bus}") for bus, island in supply_point_islands.astype(str).items()
    }
    plant_bus = {
        plant: model_bus(bus, str(buses.at[bus, "region"]), f"plant {plant}")
        for plant, bus in network.generators["bus"].astype(str).items()
    }
    # Lines and transformers the network marks as out of service carry no flow; their buses stay in the model.
    lines_in_service = meshed[~given_in_service(meshed).eq(False)]
    transformers_in_service = transformers[~given_in_service(transformers).eq(False)]
    # An island without lines is one bus, at the voltage of its supply points; with no lines on it, the
    # voltage does not enter the power flow.
    island_buses = sorted({bus for bus in supply_bus.values() if bus.startswith("island::")})
    point_voltage = buses.loc[supply_point_islands.index, "v_nom"].astype(float)
    point_voltage = point_voltage.groupby(supply_point_islands.astype(str).to_numpy()).max()
    island_rows = pd.DataFrame({"island": [bus.removeprefix("island::") for bus in island_buses]}, index=island_buses)
    island_rows["v_nom"] = island_rows["island"].map(point_voltage)

    ends = set(supply_bus.values()) | set(plant_bus.values()) | set(transformers["bus0"]) | set(transformers["bus1"])
    supply_points = pd.DataFrame(
        {"bus": pd.Series(supply_bus), "island": supply_point_islands.astype(str)}
    ).rename_axis("bus_id")
    return TransmissionModel(
        pd.concat([model_buses, island_rows]).rename_axis("bus"),
        _line_parameters(network, lines_in_service, line_circuits, line_types, ends),
        transformers_in_service[["bus0", "bus1", "s_nom", "x"]].astype(
            {"bus0": str, "bus1": str, "s_nom": float, "x": float}
        ),
        network.generators[["p_nom", "carrier"]].assign(bus=pd.Series(plant_bus))[["bus", "p_nom", "carrier"]],
        supply_points,
    )


def estimated_run_hours(buses: int, failures: int) -> float:
    """Return a rough estimate of the hours the power flow takes on one core: two solves, at peak and at average
    demand, for each failure and for the network with nothing failed."""
    seconds_per_solve = SECONDS_PER_SOLVE_AT_1000_BUSES * (buses / 1000) ** SOLVE_TIME_EXPONENT
    return 2 * (failures + 1) * seconds_per_solve / 3600


def island_demand(demand_levels: pd.DataFrame, level: str) -> pd.Series:
    """Return each island's ``level`` demand (MW), from ``demand_levels.csv``."""
    return demand_levels[demand_levels["level"].eq(level)].set_index("island")["demand_mw"].astype(float)


def demand_by_supply_point(substation_weights: pd.DataFrame, demand_levels: pd.DataFrame, level: str) -> pd.Series:
    """Return each supply point's demand (MW): its ``service_weight`` times its island's ``level`` demand."""
    levels = island_demand(demand_levels, level)
    weights = substation_weights.set_index("bus_id")
    missing = sorted(set(weights["island"]) - set(levels.index))
    if missing:
        raise ValueError(f"no {level} demand for {missing}")
    return (weights["service_weight"] * weights["island"].map(levels)).rename("demand_mw")


def unmet_demand(
    model: TransmissionModel,
    demand: pd.Series,
    *,
    lines: tuple[str, ...] = (),
    transformers: tuple[str, ...] = (),
    buses: tuple[str, ...] = (),
    plants: tuple[str, ...] = (),
    points: tuple[str, ...] = (),
    with_ratings: bool = True,
    grid_forming_carriers: tuple[str, ...] = DEFAULT_GRID_FORMING_CARRIERS,
) -> pd.Series:
    """Return the unmet demand at each supply point (MW) with ``lines``, ``transformers``, ``buses``, ``plants`` and
    supply ``points`` failed.

    A failed bus takes its lines, transformers, plants and supply points with it; a failed supply point loses its
    demand. Demand shed at a bus is split between its supply points in proportion to their demand. Without ratings
    (``with_ratings`` false), lines and transformers carry any flow.
    """
    failed_buses = set(buses)

    def remaining(branches: pd.DataFrame, failed: tuple[str, ...]) -> pd.DataFrame:
        branches = branches.drop(index=list(failed))
        return branches[~branches["bus0"].isin(failed_buses) & ~branches["bus1"].isin(failed_buses)]

    remaining_lines = remaining(model.lines, lines)
    remaining_transformers = remaining(model.transformers, transformers)
    remaining_plants = model.plants.drop(index=list(plants))
    remaining_plants = remaining_plants[~remaining_plants["bus"].isin(failed_buses)]
    remaining_buses = model.buses.index[~model.buses.index.isin(failed_buses)]
    graph = nx.Graph()
    graph.add_nodes_from(remaining_buses)
    graph.add_edges_from(zip(remaining_lines["bus0"], remaining_lines["bus1"]))
    graph.add_edges_from(zip(remaining_transformers["bus0"], remaining_transformers["bus1"]))
    keep = []
    for part in nx.connected_components(graph):
        part_plants = remaining_plants[remaining_plants["bus"].isin(part)]
        if part_plants["carrier"].isin(grid_forming_carriers).any():
            keep.extend(part_plants.index)
    remaining_plants = remaining_plants[remaining_plants.index.isin(keep)]

    point_bus = model.supply_points["bus"].reindex(demand.index)
    lost = point_bus.isin(failed_buses) | demand.index.isin(points)
    supplied_demand = demand.where(~lost, 0.0)
    load = supplied_demand.groupby(point_bus).sum()
    load = load[load > 0]

    network = pypsa.Network()
    network.madd("Bus", remaining_buses, v_nom=model.buses.loc[remaining_buses, "v_nom"].to_numpy())
    network.madd(
        "Line",
        remaining_lines.index,
        bus0=remaining_lines["bus0"].to_numpy(),
        bus1=remaining_lines["bus1"].to_numpy(),
        x=remaining_lines["x"].to_numpy(),
        s_nom=remaining_lines["s_nom"].to_numpy() if with_ratings else UNLIMITED_MVA,
    )
    # A transformer's reactance is per unit of its rating, so without ratings it keeps its rating and loses its
    # limit through s_max_pu.
    transformer_s_nom = remaining_transformers["s_nom"].to_numpy()
    network.madd(
        "Transformer",
        remaining_transformers.index,
        bus0=remaining_transformers["bus0"].to_numpy(),
        bus1=remaining_transformers["bus1"].to_numpy(),
        x=remaining_transformers["x"].to_numpy(),
        s_nom=transformer_s_nom,
        s_max_pu=1.0 if with_ratings else UNLIMITED_MVA / transformer_s_nom,
    )
    # Plants cost nothing, so only their capacity at each bus counts: one generator per bus. This also keeps each bus
    # within the 20 attached components above which PyPSA 0.30 writes a separate nodal balance for a bus and loses the
    # name of the other buses' dimension (a linopy ValueError), as on an island that is one bus with many plants.
    capacity = remaining_plants.groupby("bus")["p_nom"].sum()
    network.madd("Generator", "plants::" + capacity.index, bus=capacity.index.to_numpy(), p_nom=capacity.to_numpy())
    network.madd("Load", "load::" + load.index, bus=load.index.to_numpy(), p_set=load.to_numpy())
    network.madd(
        "Generator",
        "shed::" + load.index,
        bus=load.index.to_numpy(),
        p_nom=load.to_numpy(),
        marginal_cost=SHED_COST_PER_MWH,
        carrier="shed",
    )
    status, condition = network.optimize(solver_name="highs", log_to_console=False)
    if status != "ok":
        raise RuntimeError(f"power flow failed: {status}, {condition}")
    shed = pd.Series(network.generators_t.p["shed::" + load.index].iloc[0].to_numpy(), index=load.index)

    at_bus = supplied_demand.groupby(point_bus).transform("sum")
    share = (supplied_demand / at_bus.where(at_bus > 0)).fillna(0.0)
    unmet = point_bus.map(shed).fillna(0.0) * share
    unmet[lost] = demand[lost]
    return unmet.clip(lower=0.0).rename("unmet_mw")


def _names(table: pd.DataFrame, *columns: str) -> pd.Series:
    """Return each row's name: the value of the last of ``columns`` that has one, or the row's id."""
    names = pd.Series(table.index, index=table.index)
    for column in columns:
        if column in table:
            values = table[column].replace("", np.nan)
            names = values.where(values.notna(), names)
    return names.astype(str)


def bus_names(network: pypsa.Network) -> pd.Series:
    """Return each bus's name: its ``name``, or the id of the asset at it, or the bus id."""
    return _names(network.buses, "asset_id", "name")


def _failure(
    asset_id: str,
    asset_type: str,
    name: str,
    island: str,
    inferred: bool,
    *,
    inferred_in_service: bool | None = None,
    lines: tuple[str, ...] = (),
    transformers: tuple[str, ...] = (),
    buses: tuple[str, ...] = (),
    plants: tuple[str, ...] = (),
    points: tuple[str, ...] = (),
) -> dict:
    """Return one row of ``failure_assets``."""
    values = (asset_id, asset_type, name, island, inferred, inferred_in_service, lines, transformers, buses, plants)
    return dict(zip(FAILURE_COLUMNS, (*values, points)))


def failure_assets(
    model: TransmissionModel, network: pypsa.Network, line_circuits: pd.DataFrame | None = None
) -> pd.DataFrame:
    """Return the components to fail in the power flow: substations, transmission lines (one per route),
    transmission transformers and plants.

    Columns: ``asset_id``, ``asset_type``, ``name``, ``island``; the markers ``inferred`` (the network marks the
    component, or a segment of the line, as estimated) and, for a transmission line or transformer,
    ``inferred_in_service`` (the network does not give its ``in_service``, or that of every segment); and what each
    failure takes out: ``lines``, ``transformers``, ``buses``, ``plants`` and supply ``points``. A substation takes out
    its transmission bus and the buses that transformers join to it; on an island that is one bus, it takes out its own
    demand and plants. A substation, a transformer and a plant take the ``name`` the network gives them, and a
    transmission line the ``ends`` column of ``line_circuits``; without them, their ids.
    """
    kind = network.buses["kind"].astype(str)
    names = bus_names(network)
    bus_inferred = _inferred(network.buses)
    line_inferred = _inferred(network.lines)
    state_given = given_in_service(network.lines).notna()
    plant_bus = network.generators["bus"].astype(str)
    joined = nx.Graph()
    joined.add_edges_from(zip(model.transformers["bus0"], model.transformers["bus1"]))
    rows = []
    for bus_id, point in model.supply_points.iterrows():
        if kind.get(bus_id) != "substation":
            continue
        if point["bus"].startswith("island::"):
            takes_out = {"points": (bus_id,), "plants": tuple(plant_bus.index[plant_bus.eq(bus_id)])}
        else:
            buses = nx.node_connected_component(joined, point["bus"]) if point["bus"] in joined else {point["bus"]}
            takes_out = {"buses": tuple(sorted(buses))}
        asset_id = str(network.buses.at[bus_id, "asset_id"])
        rows.append(_failure(asset_id, "substation", names[bus_id], point["island"], bus_inferred[bus_id], **takes_out))
    ends = line_circuits["ends"] if line_circuits is not None and "ends" in line_circuits else pd.Series(dtype=str)
    for route, block in model.lines.groupby("route", sort=True):
        route_ends = ends.reindex(block.index).dropna()
        name = str(route_ends.iloc[0]) if len(route_ends) else route
        island = model.buses.at[block["bus0"].iloc[0], "island"]
        inferred = line_inferred[block.index].any()
        inferred_in_service = not state_given[block.index].all()
        rows.append(
            _failure(
                route,
                "transmission_line",
                name,
                island,
                inferred,
                inferred_in_service=inferred_in_service,
                lines=tuple(block.index),
            )
        )
    transformer_names = _names(network.transformers, "name")
    transformer_inferred = _inferred(network.transformers)
    transformer_state_given = given_in_service(network.transformers).notna()
    for transformer, row in model.transformers.iterrows():
        rows.append(
            _failure(
                transformer,
                "transmission_transformer",
                transformer_names[transformer],
                model.buses.at[row["bus0"], "island"],
                transformer_inferred[transformer],
                inferred_in_service=not transformer_state_given[transformer],
                transformers=(transformer,),
            )
        )
    plant_names = _names(network.generators, "name")
    plant_inferred = _inferred(network.generators)
    for plant, row in model.plants.iterrows():
        island = model.buses.at[row["bus"], "island"]
        rows.append(_failure(plant, "plant", plant_names[plant], island, plant_inferred[plant], plants=(plant,)))
    return pd.DataFrame(rows, columns=list(FAILURE_COLUMNS))


def _failures(
    model: TransmissionModel,
    assets: pd.DataFrame,
    demand: pd.Series,
    *,
    grid_forming_carriers: tuple[str, ...],
    with_ratings: bool = True,
) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Return the unmet demand (MW) of each failure, at each supply point (rows: failures, columns: supply points) and
    in total, and the unmet demand at each supply point with nothing failed.

    A failure's total is the rise in the network's total unmet demand, and its value at a supply point the rise at
    that point.
    """
    settings = {"with_ratings": with_ratings, "grid_forming_carriers": grid_forming_carriers}
    nothing_failed = unmet_demand(model, demand, **settings)
    at_points, totals = {}, {}
    for asset in assets.itertuples(index=False):
        unmet = unmet_demand(
            model,
            demand,
            lines=asset.lines,
            transformers=asset.transformers,
            buses=asset.buses,
            plants=asset.plants,
            points=asset.points,
            **settings,
        )
        at_points[asset.asset_id] = (unmet - nothing_failed).clip(lower=0.0)
        totals[asset.asset_id] = max(0.0, float(unmet.sum() - nothing_failed.sum()))
    return pd.DataFrame(at_points).T, pd.Series(totals, dtype=float), nothing_failed


def _by_area(frame: pd.DataFrame, name: str) -> pd.DataFrame:
    """Return a failures-by-supply-points table as rows of ``asset_id``, ``area_bus_id`` and ``name``."""
    frame = frame.rename_axis(index="asset_id", columns="area_bus_id").reset_index()
    return frame.melt(id_vars="asset_id", var_name="area_bus_id", value_name=name)


def _leaves_demand_unmet(frame: pd.DataFrame) -> pd.Series:
    """Return whether each row of ``frame`` has unmet demand, at peak or per day."""
    return frame["unmet_peak_mw"].gt(TOLERANCE_MW) | frame["unmet_mwh_per_day"].gt(HOURS_PER_DAY * TOLERANCE_MW)


def _sorted(summary: pd.DataFrame) -> pd.DataFrame:
    """Return ``summary`` in the order of ``ASSET_TYPES``, each type from the most unmet demand to the least."""
    order = {asset_type: position for position, asset_type in enumerate(ASSET_TYPES)}
    return summary.sort_values(
        ["asset_type", "unmet_mwh_per_day", "unmet_peak_mw", "asset_id"],
        key=lambda column: column.map(order) if column.name == "asset_type" else column,
        ascending=[True, False, False, True],
    ).reset_index(drop=True)


def power_flow_failures(
    model: TransmissionModel,
    assets: pd.DataFrame,
    peak: pd.Series,
    average: pd.Series,
    *,
    grid_forming_carriers: tuple[str, ...] = DEFAULT_GRID_FORMING_CARRIERS,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, pd.Series]]:
    """Fail each component of the power flow (``assets``, from ``failure_assets``) at peak and at average demand (MW
    per supply point).

    Returns one row per component with the markers of ``failure_assets``, ``line_ids``, ``unmet_mwh_per_day`` (the unmet
    demand at average demand over 24 hours), ``unmet_peak_mw`` and ``unmet_peak_due_to_ratings_mw`` (the part of
    ``unmet_peak_mw`` due to the ratings of lines and transformers); the two unmet quantities by component and service
    area (``area_bus_id``), where either is above zero; and the unmet demand at each supply point with nothing failed,
    by level (MW). When demand is unmet with nothing failed, a component's areas can add up to more than its total,
    since a failure can move the shortfall from one area to another.
    """
    carriers = {"grid_forming_carriers": grid_forming_carriers}
    at_peak, peak_totals, nothing_failed_peak = _failures(model, assets, peak, **carriers)
    at_average, average_totals, nothing_failed_average = _failures(model, assets, average, **carriers)
    # The part due to the ratings: each failure that leaves demand unmet at peak, solved again without ratings.
    leaving_unmet = assets[assets["asset_id"].map(peak_totals).gt(TOLERANCE_MW)]
    _, unrated_totals, _ = _failures(model, leaving_unmet, peak, with_ratings=False, **carriers)

    summary = assets[["asset_id", "asset_type", "name", "island", "inferred", "inferred_in_service"]].copy()
    summary["line_ids"] = assets["lines"].map(" ".join)
    summary["unmet_mwh_per_day"] = summary["asset_id"].map(HOURS_PER_DAY * average_totals)
    summary["unmet_peak_mw"] = summary["asset_id"].map(peak_totals)
    due_to_ratings = (peak_totals - unrated_totals).clip(lower=0.0)
    summary["unmet_peak_due_to_ratings_mw"] = summary["asset_id"].map(due_to_ratings).fillna(0.0)

    by_area = _by_area(HOURS_PER_DAY * at_average, "unmet_mwh_per_day").merge(
        _by_area(at_peak, "unmet_peak_mw"), on=["asset_id", "area_bus_id"]
    )
    by_area = by_area[_leaves_demand_unmet(by_area)].sort_values(["asset_id", "area_bus_id"]).reset_index(drop=True)
    return summary, by_area, {"peak": nothing_failed_peak, "average": nothing_failed_average}


def all_failures(
    network: pypsa.Network,
    model: TransmissionModel,
    assets: pd.DataFrame,
    substation_weights: pd.DataFrame,
    node_weights: pd.DataFrame,
    demand_levels: pd.DataFrame,
    *,
    max_radial_line_voltage_kv: float = DEFAULT_MAX_RADIAL_LINE_VOLTAGE_KV,
    grid_forming_carriers: tuple[str, ...] = DEFAULT_GRID_FORMING_CARRIERS,
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Fail each component at peak and at average demand: by power flow for the components of the power flow
    (``assets``: substations, transmission lines, transmission transformers and plants), and by connectivity for the
    lines and transformers of the distribution network.

    ``substation_weights`` and ``node_weights`` are ``service_weights_substations.csv`` and
    ``service_weights_nodes.csv``. Returns the rows of ``criticality.csv`` (``CRITICALITY_COLUMNS``), one per
    component, with ``method`` (``power_flow`` or ``connectivity``), ``in_service`` (false for a line or transformer of
    the distribution network left open) and ``unmet_peak_due_to_ratings_mw`` (empty for the distribution network, which
    the power flow does not include); the rows of ``criticality_by_area.csv``, the two unmet quantities by component
    and service area (``area_bus_id`` and ``area_name``) where either is above zero; and the totals for
    ``metadata.json``.
    """
    demand = {level: demand_by_supply_point(substation_weights, demand_levels, level) for level in LEVELS}
    power_flow_rows, power_flow_by_area, nothing_failed = power_flow_failures(
        model, assets, demand["peak"], demand["average"], grid_forming_carriers=grid_forming_carriers
    )
    # The failure of a line or transformer of the distribution network starts from the supply the power flow gives its
    # area with nothing failed.
    supplied_share = {
        level: (1.0 - nothing_failed[level] / demand[level].where(demand[level] > 0)).fillna(1.0).clip(0.0, 1.0)
        for level in LEVELS
    }
    branches = distribution_branches(network, max_radial_line_voltage_kv)
    distribution_buses = network.buses.index[network.buses["v_nom"].astype(float).le(max_radial_line_voltage_kv)]
    failed, not_joined, counts = distribution_failures(
        branches,
        network.generators,
        node_weights,
        {level: island_demand(demand_levels, level) for level in LEVELS},
        grid_forming_carriers=grid_forming_carriers,
        substations=substation_buses(network.transformers, model.supply_points.index, distribution_buses),
        supplied_share=supplied_share,
    )

    power_flow_rows = power_flow_rows.assign(in_service=True, method="power_flow")
    branches = branches.loc[failed.index]
    distribution_rows = pd.DataFrame(
        {
            "asset_id": failed.index,
            "asset_type": branches["asset_type"].to_numpy(),
            "name": branches["name"].to_numpy(),
            "island": failed["island"].to_numpy(),
            "inferred": branches["inferred"].to_numpy(dtype=bool),
            "line_ids": np.where(branches["asset_type"].eq("distribution_line"), failed.index, ""),
            "unmet_mwh_per_day": HOURS_PER_DAY * failed["unmet_average_mw"].to_numpy(),
            "unmet_peak_mw": failed["unmet_peak_mw"].to_numpy(),
            "unmet_peak_due_to_ratings_mw": np.nan,
            "in_service": failed["in_service"].to_numpy(dtype=bool),
            "inferred_in_service": failed["inferred_in_service"].to_numpy(dtype=bool),
            "method": "connectivity",
        }
    )
    summary = _sorted(pd.concat([power_flow_rows, distribution_rows], ignore_index=True))[list(CRITICALITY_COLUMNS)]

    distribution_by_area = distribution_rows[["asset_id", *QUANTITIES]].assign(
        area_bus_id=failed["area_bus_id"].to_numpy()
    )
    distribution_by_area = distribution_by_area[_leaves_demand_unmet(distribution_by_area)]
    by_area = pd.concat([power_flow_by_area, distribution_by_area], ignore_index=True)[
        ["asset_id", "area_bus_id", *QUANTITIES]
    ]
    by_area = by_area.sort_values(["asset_id", "area_bus_id"]).reset_index(drop=True)
    by_area.insert(2, "area_name", by_area["area_bus_id"].map(bus_names(network)))

    totals = {
        "demand_mw": {level: round(float(demand[level].sum()), 3) for level in LEVELS},
        "unmet_with_nothing_failed": {
            "unmet_mwh_per_day": round(
                HOURS_PER_DAY * (float(nothing_failed["average"].sum()) + not_joined["average"]), 3
            ),
            "unmet_peak_mw": round(float(nothing_failed["peak"].sum()) + not_joined["peak"], 3),
        },
        "distribution_network": counts,
    }
    return summary, by_area, totals


def build_criticality(
    *,
    network_path: Path,
    substation_weights_path: Path,
    node_weights_path: Path,
    demand_levels_path: Path,
    output_dir: Path,
    line_circuits_path: Path | None = None,
    line_types: dict[int, str] | None = None,
    max_radial_line_voltage_kv: float = DEFAULT_MAX_RADIAL_LINE_VOLTAGE_KV,
    grid_forming_carriers: tuple[str, ...] = DEFAULT_GRID_FORMING_CARRIERS,
) -> CriticalityOutputs:
    """Write ``criticality.csv``, ``criticality_by_area.csv``, ``line_ratings.csv`` and ``metadata.json``.

    ``line_circuits_path`` is optional (see ``transmission_model``). Components and service areas take their names
    from the network. A setting that leaves the power flow with no lines, and a power flow estimated to take more
    than ``RUN_TIME_WARNING_HOURS`` on one core, are logged as warnings and kept in ``metadata.json``.
    """
    line_types = line_types or DEFAULT_LINE_TYPES
    grid_forming_carriers = tuple(grid_forming_carriers)
    network = pypsa.Network(str(network_path))
    line_circuits = read_line_circuits(line_circuits_path) if line_circuits_path else None
    weights = pd.read_csv(substation_weights_path)
    node_weights = pd.read_csv(node_weights_path)
    levels = pd.read_csv(demand_levels_path, comment="#")
    model = transmission_model(
        network,
        weights.set_index("bus_id")["island"],
        line_circuits=line_circuits,
        line_types=line_types,
        max_radial_line_voltage_kv=max_radial_line_voltage_kv,
    )
    warnings = []
    if model.lines.empty:
        warnings.append(
            f"No line is above max_radial_line_voltage_kv ({max_radial_line_voltage_kv:g} kV), so the power flow has "
            "no lines: each island is one bus, and every line, transmission lines included, is run radially."
        )
        logger.warning(warnings[-1])
    assets = failure_assets(model, network, line_circuits)
    hours = estimated_run_hours(len(model.buses), len(assets))
    if hours > RUN_TIME_WARNING_HOURS:
        warnings.append(
            f"The power flow has {len(model.buses):,} buses and {len(assets):,} components to fail: about "
            f"{hours:,.0f} hours on one core."
        )
        logger.warning(warnings[-1])
    summary, by_area, totals = all_failures(
        network,
        model,
        assets,
        weights,
        node_weights,
        levels,
        max_radial_line_voltage_kv=max_radial_line_voltage_kv,
        grid_forming_carriers=grid_forming_carriers,
    )

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs = CriticalityOutputs(
        criticality=output_dir / "criticality.csv",
        by_area=output_dir / "criticality_by_area.csv",
        line_ratings=output_dir / "line_ratings.csv",
        metadata=output_dir / "metadata.json",
    )
    summary.round(3).to_csv(outputs.criticality, index=False)
    by_area.round(3).to_csv(outputs.by_area, index=False)
    ratings = model.lines[["route", "design_voltage_kv", "circuits", "v_nom", "s_nom", "inferred_rating"]].rename(
        columns={"route": "asset_id", "v_nom": "nominal_voltage_kv", "s_nom": "rating_mva"}
    )
    ratings.rename_axis("line_id").round(3).to_csv(outputs.line_ratings)
    metadata = {
        "network": str(network_path),
        "line_circuits": str(line_circuits_path) if line_circuits_path else None,
        "substation_weights": str(substation_weights_path),
        "node_weights": str(node_weights_path),
        "demand_levels": str(demand_levels_path),
        "line_types": {str(kv): name for kv, name in line_types.items()},
        "max_radial_line_voltage_kv": max_radial_line_voltage_kv,
        "grid_forming_carriers": list(grid_forming_carriers),
        **totals,
        "power_flow": {
            "buses": len(model.buses),
            "line_segments": len(model.lines),
            "transformers": len(model.transformers),
        },
        "failures_by_asset_type": summary["asset_type"].value_counts().to_dict(),
        "warnings": warnings,
    }
    outputs.metadata.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    return outputs
