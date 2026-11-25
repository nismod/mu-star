"""Unmet demand when one component fails (N-1 criticality): a power flow for the meshed network, connectivity below it.

``max_radial_line_voltage_kv`` (35 kV by default) splits the network. The lines above it are in meshed operation:
each substation, transmission line, transformer and power plant is failed in turn and the network is solved as a
linear power flow (PyPSA, HiGHS) at peak and at average demand, first with nothing failed. The lines at or below it
are distribution lines, in radial operation: each is failed in turn from the connectivity of the network
(``energy.connectivity``), which for one failure without switching gives what a power flow would. The power flow:

- Buses are the points where the lines and transformers above that voltage meet, at the voltage the network gives
  them. A substation's demand sits on its transmission bus: of its buses above that voltage, the one of lowest
  voltage. A plant sits on its substation's transmission bus, on a transmission bus of its own, or on the
  transmission bus that transformers join its bus to. An island without such lines (Rodrigues) is one bus with all
  its plants and demand.
- A line's rating (``s_nom``) and reactance (``x``) are the ones the network gives it where the network marks them as
  given (``s_nom_inferred`` and ``x_inferred`` false). Otherwise they are defaults from the line's PyPSA line type,
  chosen by the voltage the line was built for: the line's number of circuits times the rating of one circuit at the
  line's voltage, and the type's reactance per km times the line's length, divided by its circuits. A line circuits
  table (on Mauritius, ``ceb_line_circuits.csv``) gives each line's route, design voltage and circuits; without one,
  each line has one circuit built for the voltage it runs at. The segments of one route fail together; without a
  table, a route is the run of segments between two substations, transformers or junctions.
- A transformer between two buses above that voltage has the rating and reactance the network gives it, and fails on
  its own. A failed substation takes its transmission bus with it, and the buses that transformers join to that bus.
  Transformers between the transmission and distribution networks are left out: each fails with its substation.
- A supply point's demand is its share of its island's peak or average demand (``energy.demand``).
- Demand that cannot be supplied is shed. A part of the network cut off from the rest keeps supply
  only if it has a plant of an ``island_carriers`` type (thermal, hydro): solar and wind farms
  disconnect when the grid is lost.

Unmet demand is the demand the network cannot supply: demand minus supply, at each supply point. The
unmet demand of a failure is the rise in the total demand shed over that with nothing failed. At each
supply point it is the rise at that point; when demand is shed with nothing failed, a failure can move
that shedding from one point to another, so the points can add up to more than the total. Each failure
gives two quantities: the unmet demand at peak demand (MW), and the unmet energy per day of outage (MWh),
which is the unmet demand at average demand over 24 hours. The per-day value is exact when whole areas
lose supply and too low for shortfalls that occur only near peak. Each failure that leaves demand unmet
at peak is solved again without the ratings of lines and transformers, to give the part due to the ratings. A
distribution line's failure starts from the supply that the power flow gives each area with nothing failed.

``build_criticality`` writes one table, with a row for each component and the ``method`` that gave it. The power
flow is meant for the transmission network in meshed operation, so ``transmission_lines`` stops with an error when
the setting puts lines of the estimated distribution network into it.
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

from energy.connectivity import distribution_failures
from energy.demand import DEFAULT_MAX_RADIAL_LINE_VOLTAGE_KV

logger = logging.getLogger(__name__)

DEFAULT_LINE_TYPES = {66: "149-AL1/24-ST1A 110.0", 132: "243-AL1/39-ST1A 110.0"}
# Plants that keep supply going in a part of the network cut off from the rest. Solar and wind farms disconnect when
# the grid is lost.
DEFAULT_ISLAND_CARRIERS = ("thermal", "hydro")
SHED_COST = 10_000.0  # per MWh; plants cost nothing, so demand is shed only when it cannot be supplied
UNLIMITED_MVA = 1e6
MIN_REACTANCE_OHM = 1e-3  # for line segments of almost no length
SAME_POINT_M = 50.0  # the largest distance between a substation and its transmission bus
TOLERANCE_MW = 1e-6
HOURS_PER_DAY = 24
LEVELS = ("peak", "average")
QUANTITIES = ("unmet_mwh_per_day", "unmet_peak_mw")
ASSET_TYPES = ("substation", "line", "transmission_transformer", "plant", "distribution_line")
# The build's sources for the lines of the estimated distribution network; its anchors end in "_anchor".
ESTIMATED_SOURCES = ("osm", "precomputed")
# Time of one solve of the power flow on one core of an Apple M1 Max laptop, timed on made-up meshed networks: 4 s
# at 1,000 buses, 23 s at 3,000 and 6 minutes at 10,000, so about the 1.9th power of the number of buses.
SECONDS_PER_SOLVE_AT_1000_BUSES = 4.0
SOLVE_TIME_EXPONENT = 1.9
RUN_TIME_WARNING_HOURS = 1.0


@dataclass(frozen=True)
class TransmissionModel:
    """The transmission network solved for each failure.

    ``buses``: index bus; ``island`` and ``v_nom`` (kV). ``lines``: index line_id; ``bus0``, ``bus1``,
    ``route``, ``v_nom`` and ``design_voltage_kv`` (kV), ``circuits``, ``s_nom`` (MVA), ``inferred_rating`` (whether
    ``s_nom`` is a default), ``x`` (ohm). ``transformers``: index transformer; ``bus0``, ``bus1``, ``s_nom`` (MVA),
    ``x`` (per unit of ``s_nom``). ``plants``: index generator; ``bus``, ``p_nom`` (MW), ``carrier``.
    ``supply_points``: index supply point (network bus_id); ``bus`` and ``island``. The linear power flow has no
    losses, so the model has no resistances.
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


def is_transmission_line(network: pypsa.Network, max_radial_line_voltage_kv: float) -> pd.Series:
    """Return, for each line of ``network``, whether it is a transmission line: above ``max_radial_line_voltage_kv``
    at either end. The others are distribution lines."""
    voltage = network.buses["v_nom"].astype(float)
    return network.lines["bus0"].map(voltage).gt(max_radial_line_voltage_kv) | network.lines["bus1"].map(voltage).gt(
        max_radial_line_voltage_kv
    )


def transmission_lines(network: pypsa.Network, max_radial_line_voltage_kv: float) -> pd.DataFrame:
    """Return the transmission lines of ``network``, those above ``max_radial_line_voltage_kv``, with their voltage
    (``v_nom``, kV): the lines of the power flow.

    The power flow is meant for the transmission network in meshed operation. Raises ValueError when a line joins
    buses of two voltages, or when the setting, set below the voltage of the distribution lines, puts lines of the
    estimated distribution network into it.
    """
    lines = network.lines[is_transmission_line(network, max_radial_line_voltage_kv)]
    voltage0 = lines["bus0"].map(network.buses["v_nom"]).astype(float)
    voltage1 = lines["bus1"].map(network.buses["v_nom"]).astype(float)
    setting = f"max_radial_line_voltage_kv ({max_radial_line_voltage_kv:g} kV)"
    if not np.allclose(voltage0, voltage1):
        raise ValueError(f"a line above {setting} joins buses of different voltages")
    source = lines["source"].astype(str) if "source" in lines else pd.Series("", index=lines.index)
    estimated = int((source.isin(ESTIMATED_SOURCES) | source.str.endswith("_anchor")).sum())
    if estimated:
        raise ValueError(
            f"{setting} puts {estimated:,} of the estimated distribution network's lines into the power flow, which "
            "would put them in meshed operation, with every line in service. Set it between the voltage of the "
            "distribution lines and that of the transmission lines."
        )
    return lines.assign(v_nom=voltage0)


def transmission_transformers(network: pypsa.Network, max_radial_line_voltage_kv: float) -> pd.DataFrame:
    """Return the transformers of ``network`` between two buses above ``max_radial_line_voltage_kv``: the transformers
    of the power flow.

    Raises ValueError when one of them has no rating (``s_nom``) or no reactance (``x``): the power flow takes both
    from the network.
    """
    voltage = network.buses["v_nom"].astype(float)
    transformers = network.transformers
    above = transformers["bus0"].map(voltage).gt(max_radial_line_voltage_kv) & transformers["bus1"].map(voltage).gt(
        max_radial_line_voltage_kv
    )
    transformers = transformers[above]
    for column, what in (("s_nom", "rating (s_nom, MVA)"), ("x", "reactance (x, per unit)")):
        missing = sorted(transformers.index[transformers[column].astype(float).le(0)])
        if missing:
            raise ValueError(f"transformers of the power flow need a {what} above zero: {missing[:5]}")
    return transformers


def _distance_m(lon0: float, lat0: float, lon1: np.ndarray, lat1: np.ndarray) -> np.ndarray:
    dx = (lon1 - lon0) * 111_320.0 * math.cos(math.radians(lat0))
    dy = (lat1 - lat0) * 110_574.0
    return np.hypot(dx, dy)


def _bus_at_same_point(buses: pd.DataFrame, bus_id: str, candidates: list[str]) -> str:
    """Return the bus of ``candidates`` at the point of ``bus_id``: of those within ``SAME_POINT_M``, the one of
    lowest voltage, then the nearest."""
    distances = _distance_m(
        float(buses.at[bus_id, "x"]),
        float(buses.at[bus_id, "y"]),
        buses.loc[candidates, "x"].to_numpy(dtype=float),
        buses.loc[candidates, "y"].to_numpy(dtype=float),
    )
    if not (distances <= SAME_POINT_M).any():
        raise ValueError(f"{bus_id}: no transmission bus within {SAME_POINT_M:.0f} m (nearest {distances.min():.0f} m)")
    at_point = pd.DataFrame(
        {"v_nom": buses.loc[candidates, "v_nom"].to_numpy(dtype=float), "distance": distances}, index=candidates
    )
    at_point = at_point[at_point["distance"] <= SAME_POINT_M]
    return str(at_point.sort_values(["v_nom", "distance"], kind="stable").index[0])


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


def _transmission_bus_behind(transformer_graph: nx.Graph, bus: str, transmission_buses: pd.Index) -> str | None:
    """Return the transmission bus that transformers (the edges of ``transformer_graph``) join ``bus`` to, through the
    fewest transformers, or None."""
    if bus not in transformer_graph:
        return None
    hops = nx.single_source_shortest_path_length(transformer_graph, bus)
    reached = sorted((count, other) for other, count in hops.items() if other in transmission_buses)
    return reached[0][1] if reached else None


def _routes(lines: pd.DataFrame, ends: set[str]) -> pd.Series:
    """Return the route of each line: the run of segments between buses in ``ends`` or where lines branch.

    Segments join at a bus that only two lines meet and that is not in ``ends``. A route is named after
    its first segment.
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

    ``supply_point_islands`` maps each supply point (a substation, or a power station on an island
    with no substation) to its island, as in ``service_weights_substations.csv``. ``line_circuits``
    (see ``read_line_circuits``) gives each line's route, design voltage and circuits; without it, each
    line has one circuit built for the voltage it runs at, and a route is the run of segments between
    two substations, transformers or junctions. ``line_types`` maps a design voltage (kV) to the PyPSA line type of
    one circuit. A line keeps the rating and reactance the network gives it where its ``s_nom_inferred`` and
    ``x_inferred`` columns are false.
    """
    line_types = {int(kv): name for kv, name in (line_types or DEFAULT_LINE_TYPES).items()}
    # Where the network gives a line or transformer by its PyPSA type, as PyPSA-Earth's networks do, PyPSA works out
    # its reactance, and a transformer's rating, from the type.
    network.calculate_dependent_values()
    buses = network.buses
    meshed = transmission_lines(network, max_radial_line_voltage_kv)
    transformers = transmission_transformers(network, max_radial_line_voltage_kv)
    voltage = meshed["v_nom"].to_numpy()
    transmission_buses = sorted(
        set(meshed["bus0"]) | set(meshed["bus1"]) | set(transformers["bus0"]) | set(transformers["bus1"])
    )
    model_buses = buses.loc[transmission_buses, ["region", "v_nom"]].rename(columns={"region": "island"})
    model_buses = model_buses.astype({"island": str, "v_nom": float})
    networked = set(model_buses["island"])

    supply_bus = {}
    for bus_id, island in supply_point_islands.astype(str).items():
        supply_bus[bus_id] = (
            _bus_at_same_point(buses, bus_id, transmission_buses) if island in networked else f"island::{island}"
        )
    # An island without lines is one bus, at the voltage of its supply points; with no lines on it, the
    # voltage does not enter the power flow.
    island_buses = sorted({bus for bus in supply_bus.values() if bus.startswith("island::")})
    point_voltage = buses.loc[supply_point_islands.index, "v_nom"].astype(float)
    point_voltage = point_voltage.groupby(supply_point_islands.astype(str).to_numpy()).max()
    island_rows = pd.DataFrame({"island": [bus.removeprefix("island::") for bus in island_buses]}, index=island_buses)
    island_rows["v_nom"] = island_rows["island"].map(point_voltage)
    model_buses = pd.concat([model_buses, island_rows])

    transformer_graph = nx.Graph()
    transformer_graph.add_edges_from(
        zip(network.transformers["bus0"].astype(str), network.transformers["bus1"].astype(str))
    )
    plant_bus = {}
    for generator, bus in network.generators["bus"].astype(str).items():
        island = str(buses.at[bus, "region"])
        if bus in supply_bus:
            plant_bus[generator] = supply_bus[bus]
        elif bus in model_buses.index:
            plant_bus[generator] = bus
        elif (behind := _transmission_bus_behind(transformer_graph, bus, model_buses.index)) is not None:
            plant_bus[generator] = behind
        elif island not in networked:
            plant_bus[generator] = f"island::{island}"
        else:
            raise ValueError(
                f"{generator}: plant on {bus}, which is neither a substation nor a transmission bus, nor joined to one "
                "by transformers"
            )
    plants = network.generators[["p_nom", "carrier"]].assign(bus=pd.Series(plant_bus))

    if line_circuits is None:
        transformer_buses = set(transformers["bus0"]) | set(transformers["bus1"])
        ends = set(supply_bus.values()) | set(plant_bus.values()) | transformer_buses
        circuits = pd.DataFrame(
            {
                "route": _routes(meshed, ends),
                "design_voltage_kv": voltage.round().astype(int),
                "circuits": 1,
            },
            index=meshed.index,
        )
    else:
        unlisted = sorted(set(meshed.index) - set(line_circuits.index))
        unknown = sorted(set(line_circuits.index) - set(meshed.index))
        if unlisted or unknown:
            raise ValueError(
                f"line circuits do not match the network: missing {unlisted[:5]}, not in network {unknown[:5]}"
            )
        circuits = line_circuits.reindex(meshed.index)
    count = circuits["circuits"].astype(float).to_numpy()
    if (count < 1).any():
        raise ValueError("every transmission line needs at least one circuit")
    length = meshed["length"].astype(float).to_numpy()
    no_type = sorted(set(circuits["design_voltage_kv"].astype(int)) - set(line_types))
    if no_type:
        raise ValueError(f"no line type for lines built for {no_type} kV")
    types = network.line_types.loc[circuits["design_voltage_kv"].astype(int).map(line_types)]
    given_rating = _given(meshed, "s_nom", "rating (s_nom, MVA)")
    given_reactance = _given(meshed, "x", "reactance (x, ohm)")
    default_rating = math.sqrt(3) * voltage * types["i_nom"].to_numpy() * count
    default_reactance = np.maximum(types["x_per_length"].to_numpy() * length / count, MIN_REACTANCE_OHM)
    lines = pd.DataFrame(
        {
            "bus0": meshed["bus0"],
            "bus1": meshed["bus1"],
            "route": circuits["route"].astype(str),
            "v_nom": voltage,
            "design_voltage_kv": circuits["design_voltage_kv"].astype(int),
            "circuits": circuits["circuits"].astype(int),
            "s_nom": given_rating.fillna(pd.Series(default_rating, index=meshed.index)),
            "inferred_rating": given_rating.isna(),
            "x": given_reactance.fillna(pd.Series(default_reactance, index=meshed.index)),
        },
        index=meshed.index,
    )
    model_transformers = transformers[["bus0", "bus1", "s_nom", "x"]].astype(
        {"bus0": str, "bus1": str, "s_nom": float, "x": float}
    )
    supply_points = pd.DataFrame(
        {"bus": pd.Series(supply_bus), "island": supply_point_islands.astype(str)}
    ).rename_axis("bus_id")
    return TransmissionModel(
        model_buses.rename_axis("bus"),
        lines,
        model_transformers,
        plants[["bus", "p_nom", "carrier"]],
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
    ratings: bool = True,
    s_max_pu: float = 1.0,
    island_carriers: tuple[str, ...] = DEFAULT_ISLAND_CARRIERS,
) -> pd.Series:
    """Return the unmet demand at each supply point (MW) with ``lines``, ``transformers``, ``buses`` and ``plants``
    failed.

    A failed bus takes its lines, transformers, plants and demand with it. Demand shed at a bus is split between its
    supply points in proportion to their demand. Without ``ratings``, lines and transformers carry any flow.
    """
    failed_buses = set(buses)

    def live(branches: pd.DataFrame, failed: tuple[str, ...]) -> pd.DataFrame:
        branches = branches.drop(index=list(failed))
        return branches[~branches["bus0"].isin(failed_buses) & ~branches["bus1"].isin(failed_buses)]

    live_lines = live(model.lines, lines)
    live_transformers = live(model.transformers, transformers)
    live_plants = model.plants.drop(index=list(plants))
    live_plants = live_plants[~live_plants["bus"].isin(failed_buses)]
    buses = model.buses.index[~model.buses.index.isin(failed_buses)]
    graph = nx.Graph()
    graph.add_nodes_from(buses)
    graph.add_edges_from(zip(live_lines["bus0"], live_lines["bus1"]))
    graph.add_edges_from(zip(live_transformers["bus0"], live_transformers["bus1"]))
    keep = []
    for part in nx.connected_components(graph):
        part_plants = live_plants[live_plants["bus"].isin(part)]
        if part_plants["carrier"].isin(island_carriers).any():
            keep.extend(part_plants.index)
    live_plants = live_plants[live_plants.index.isin(keep)]

    supply = model.supply_points
    load = demand.groupby(supply["bus"].reindex(demand.index)).sum()
    load = load[load.index.isin(buses) & (load > 0)]

    network = pypsa.Network()
    network.madd("Bus", buses, v_nom=model.buses.loc[buses, "v_nom"].to_numpy())
    network.madd(
        "Line",
        live_lines.index,
        bus0=live_lines["bus0"].to_numpy(),
        bus1=live_lines["bus1"].to_numpy(),
        x=live_lines["x"].to_numpy(),
        s_nom=live_lines["s_nom"].to_numpy() if ratings else UNLIMITED_MVA,
        s_max_pu=s_max_pu,
    )
    # A transformer's reactance is per unit of its rating, so it keeps its rating and loses its limit through
    # s_max_pu.
    transformer_s_nom = live_transformers["s_nom"].to_numpy()
    network.madd(
        "Transformer",
        live_transformers.index,
        bus0=live_transformers["bus0"].to_numpy(),
        bus1=live_transformers["bus1"].to_numpy(),
        x=live_transformers["x"].to_numpy(),
        s_nom=transformer_s_nom,
        s_max_pu=s_max_pu if ratings else UNLIMITED_MVA / transformer_s_nom,
    )
    network.madd(
        "Generator",
        live_plants.index,
        bus=live_plants["bus"].to_numpy(),
        p_nom=live_plants["p_nom"].to_numpy(),
        carrier=live_plants["carrier"].to_numpy(),
    )
    network.madd("Load", "load::" + load.index, bus=load.index.to_numpy(), p_set=load.to_numpy())
    network.madd(
        "Generator",
        "shed::" + load.index,
        bus=load.index.to_numpy(),
        p_nom=load.to_numpy(),
        marginal_cost=SHED_COST,
        carrier="shed",
    )
    status, condition = network.optimize(solver_name="highs", log_to_console=False)
    if status != "ok":
        raise RuntimeError(f"power flow failed: {status}, {condition}")
    shed_names = "shed::" + load.index
    shed = pd.Series(network.generators_t.p[shed_names].iloc[0].to_numpy(), index=load.index)

    points = supply.reindex(demand.index)
    at_bus = demand.groupby(points["bus"]).transform("sum")
    share = (demand / at_bus.where(at_bus > 0)).fillna(0.0)
    unmet = points["bus"].map(shed).fillna(0.0) * share
    lost = points["bus"].isin(failed_buses)
    unmet[lost] = demand[lost]
    return unmet.clip(lower=0.0).rename("unmet_mw")


def bus_names(network: pypsa.Network) -> pd.Series:
    """Return each bus's name: its ``name``, or the id of the asset at it, or the bus id."""
    names = pd.Series(network.buses.index, index=network.buses.index)
    for column in ("asset_id", "name"):  # each fills in where it has a value
        if column in network.buses:
            values = network.buses[column].replace("", np.nan)
            names = values.where(values.notna(), names)
    return names.astype(str)


def failure_assets(
    model: TransmissionModel, network: pypsa.Network, line_circuits: pd.DataFrame | None = None
) -> pd.DataFrame:
    """Return the assets to fail in the power flow: substations, lines (one per route), transformers and plants.

    Columns: ``asset_id``, ``asset_type``, ``name``, ``island``, and what each failure takes out: ``lines``,
    ``transformers``, ``buses`` and ``plants``. A substation takes out its transmission bus and the buses that
    transformers join to it. A substation, a transformer and a plant take the ``name`` the network gives them, and a
    line the ``ends`` column of ``line_circuits``; without them, their ids.
    """
    line_circuits = line_circuits if line_circuits is not None else pd.DataFrame()
    kind = network.buses["kind"].astype(str)
    names = bus_names(network)
    plant_names = (
        network.generators["name"].replace("", np.nan).dropna()
        if "name" in network.generators
        else pd.Series(dtype=str)
    )
    takes_out_nothing = {"lines": (), "transformers": (), "buses": (), "plants": ()}  # set per type below
    joined = nx.Graph()
    joined.add_edges_from(zip(model.transformers["bus0"], model.transformers["bus1"]))
    rows = []
    for bus_id, point in model.supply_points.iterrows():
        if kind.get(bus_id) == "substation":
            buses = nx.node_connected_component(joined, point["bus"]) if point["bus"] in joined else {point["bus"]}
            rows.append(
                {
                    **takes_out_nothing,
                    "asset_id": str(network.buses.at[bus_id, "asset_id"]),
                    "asset_type": "substation",
                    "name": names[bus_id],
                    "island": point["island"],
                    "buses": tuple(sorted(buses)),
                }
            )
    ends = line_circuits["ends"] if "ends" in line_circuits else pd.Series(dtype=str)
    for route, block in model.lines.groupby("route", sort=True):
        route_ends = ends.reindex(block.index).dropna()
        name = str(route_ends.iloc[0]) if len(route_ends) else route
        island = model.buses.at[block["bus0"].iloc[0], "island"]
        rows.append(
            {
                **takes_out_nothing,
                "asset_id": route,
                "asset_type": "line",
                "name": name,
                "island": island,
                "lines": tuple(block.index),
            }
        )
    transformer_names = network.transformers["name"] if "name" in network.transformers else pd.Series(dtype=str)
    for transformer, row in model.transformers.iterrows():
        name = transformer_names.get(transformer)
        rows.append(
            {
                **takes_out_nothing,
                "asset_id": transformer,
                "asset_type": "transmission_transformer",
                "name": str(name) if pd.notna(name) and str(name) else transformer,
                "island": model.buses.at[row["bus0"], "island"],
                "transformers": (transformer,),
            }
        )
    for plant, row in model.plants.iterrows():
        island = model.buses.at[row["bus"], "island"]
        rows.append(
            {
                **takes_out_nothing,
                "asset_id": plant,
                "asset_type": "plant",
                "name": str(plant_names.get(plant, plant)),
                "island": island,
                "plants": (plant,),
            }
        )
    columns = ["asset_id", "asset_type", "name", "island", "lines", "transformers", "buses", "plants"]
    return pd.DataFrame(rows, columns=columns)


def _failures(
    model: TransmissionModel, assets: pd.DataFrame, demand: pd.Series, settings: dict, *, ratings: bool = True
) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Return the unmet demand (MW) of each failure, at each supply point (rows: failures, columns: supply points) and
    in total, and the unmet demand at each supply point with nothing failed.

    A failure's total is the rise in the network's total unmet demand, and its value at a supply point the rise at
    that point.
    """
    nothing_failed = unmet_demand(model, demand, ratings=ratings, **settings)
    at_points, totals = {}, {}
    for asset in assets.itertuples(index=False):
        failure = {
            "lines": asset.lines,
            "transformers": asset.transformers,
            "buses": asset.buses,
            "plants": asset.plants,
        }
        unmet = unmet_demand(model, demand, **failure, ratings=ratings, **settings)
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
    s_max_pu: float = 1.0,
    island_carriers: tuple[str, ...] = DEFAULT_ISLAND_CARRIERS,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, pd.Series]]:
    """Fail each asset of the power flow at peak and at average demand (MW per supply point).

    Returns one row per asset with ``unmet_mwh_per_day`` (the unmet demand at average demand over 24 hours),
    ``unmet_peak_mw`` and ``line_limits_peak_mw`` (the part of ``unmet_peak_mw`` due to the ratings of lines and
    transformers); the two unmet quantities by asset and substation area (``area_bus_id``), where either is above
    zero; and the unmet demand at each supply point with nothing failed, by level (MW). When demand is unmet with
    nothing failed, an asset's areas can add up to more than its total, since a failure can move the shortfall from
    one area to another.
    """
    settings = {"s_max_pu": s_max_pu, "island_carriers": island_carriers}
    at_peak, peak_totals, nothing_failed_peak = _failures(model, assets, peak, settings)
    at_average, average_totals, nothing_failed_average = _failures(model, assets, average, settings)
    # The part due to the ratings: each failure that leaves demand unmet at peak, solved again without ratings.
    leaving_unmet = assets[assets["asset_id"].map(peak_totals).gt(TOLERANCE_MW)]
    _, unrated_totals, _ = _failures(model, leaving_unmet, peak, settings, ratings=False)

    summary = assets[["asset_id", "asset_type", "name", "island"]].copy()
    summary["lines"] = assets["lines"].map(" ".join)
    summary["unmet_mwh_per_day"] = summary["asset_id"].map(HOURS_PER_DAY * average_totals)
    summary["unmet_peak_mw"] = summary["asset_id"].map(peak_totals)
    summary["line_limits_peak_mw"] = summary["asset_id"].map((peak_totals - unrated_totals).clip(lower=0.0)).fillna(0.0)

    by_area = _by_area(HOURS_PER_DAY * at_average, "unmet_mwh_per_day").merge(
        _by_area(at_peak, "unmet_peak_mw"), on=["asset_id", "area_bus_id"]
    )
    by_area = by_area[_leaves_demand_unmet(by_area)].sort_values(["asset_id", "area_bus_id"]).reset_index(drop=True)
    return _sorted(summary), by_area, {"peak": nothing_failed_peak, "average": nothing_failed_average}


def all_failures(
    network: pypsa.Network,
    model: TransmissionModel,
    assets: pd.DataFrame,
    substation_weights: pd.DataFrame,
    node_weights: pd.DataFrame,
    demand_levels: pd.DataFrame,
    *,
    max_radial_line_voltage_kv: float = DEFAULT_MAX_RADIAL_LINE_VOLTAGE_KV,
    s_max_pu: float = 1.0,
    island_carriers: tuple[str, ...] = DEFAULT_ISLAND_CARRIERS,
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Fail each component at peak and at average demand: by power flow for the substations, transmission lines and
    plants (``assets``), and by connectivity for the distribution lines.

    ``substation_weights`` and ``node_weights`` are ``service_weights_substations.csv`` and
    ``service_weights_nodes.csv``. Returns one row per component with ``unmet_mwh_per_day``, ``unmet_peak_mw``,
    ``line_limits_peak_mw`` (empty for a distribution line, which the power flow does not include), ``in_service``
    (false for a distribution line left open) and ``method`` (``power_flow`` or ``connectivity``); the two unmet
    quantities by component and service area (``area_bus_id`` and ``area_name``), where either is above zero; and a
    summary with the demand, the unmet demand with nothing failed and counts of distribution lines.
    """
    demand = {level: demand_by_supply_point(substation_weights, demand_levels, level) for level in LEVELS}
    power_flow_rows, power_flow_by_area, nothing_failed = power_flow_failures(
        model, assets, demand["peak"], demand["average"], s_max_pu=s_max_pu, island_carriers=island_carriers
    )
    # Each distribution line's failure starts from the supply the power flow gives its area with nothing failed.
    supplied_share = {
        level: (1.0 - nothing_failed[level] / demand[level].where(demand[level] > 0)).fillna(1.0).clip(0.0, 1.0)
        for level in LEVELS
    }
    lines, not_joined, counts = distribution_failures(
        network.lines[~is_transmission_line(network, max_radial_line_voltage_kv)],
        network.generators,
        node_weights,
        {level: island_demand(demand_levels, level) for level in LEVELS},
        island_carriers=island_carriers,
        supplied_share=supplied_share,
    )

    power_flow_rows = power_flow_rows.assign(in_service=True, method="power_flow")
    distribution_rows = pd.DataFrame(
        {
            "asset_id": lines.index,
            "asset_type": "distribution_line",
            "name": lines.index,
            "island": lines["island"].to_numpy(),
            "lines": lines.index,
            "unmet_mwh_per_day": HOURS_PER_DAY * lines["unmet_average_mw"].to_numpy(),
            "unmet_peak_mw": lines["unmet_peak_mw"].to_numpy(),
            "line_limits_peak_mw": np.nan,
            "in_service": lines["in_service"].to_numpy(dtype=bool),
            "method": "connectivity",
        }
    )
    summary = _sorted(pd.concat([power_flow_rows, distribution_rows], ignore_index=True))

    distribution_by_area = distribution_rows[["asset_id", *QUANTITIES]].assign(
        area_bus_id=lines["area_bus_id"].to_numpy()
    )
    distribution_by_area = distribution_by_area[
        distribution_by_area["area_bus_id"].ne("") & _leaves_demand_unmet(distribution_by_area)
    ]
    by_area = pd.concat([power_flow_by_area, distribution_by_area], ignore_index=True)[
        ["asset_id", "area_bus_id", *QUANTITIES]
    ]
    by_area = by_area.sort_values(["asset_id", "area_bus_id"]).reset_index(drop=True)
    by_area.insert(2, "area_name", by_area["area_bus_id"].map(bus_names(network)))

    notes = {
        "demand_mw": {level: round(float(demand[level].sum()), 3) for level in LEVELS},
        "unmet_with_nothing_failed": {
            "unmet_mwh_per_day": HOURS_PER_DAY * (float(nothing_failed["average"].sum()) + not_joined["average"]),
            "unmet_peak_mw": float(nothing_failed["peak"].sum()) + not_joined["peak"],
        },
        "distribution_lines": counts,
    }
    return summary, by_area, notes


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
    s_max_pu: float = 1.0,
    island_carriers: tuple[str, ...] = DEFAULT_ISLAND_CARRIERS,
) -> CriticalityOutputs:
    """Write ``criticality.csv``, ``criticality_by_area.csv``, ``line_ratings.csv`` and ``metadata.json``.

    ``line_circuits_path`` is optional (see ``transmission_model``). Components and service areas take their names
    from the network. A setting that leaves the power flow with no lines, and a power flow estimated to take more
    than ``RUN_TIME_WARNING_HOURS`` on one core, are logged as warnings and kept in ``metadata.json``.
    """
    line_types = line_types or DEFAULT_LINE_TYPES
    island_carriers = tuple(island_carriers)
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
    summary, by_area, notes = all_failures(
        network,
        model,
        assets,
        weights,
        node_weights,
        levels,
        max_radial_line_voltage_kv=max_radial_line_voltage_kv,
        s_max_pu=s_max_pu,
        island_carriers=island_carriers,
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
        "s_max_pu": s_max_pu,
        "island_carriers": list(island_carriers),
        "demand_mw": notes["demand_mw"],
        "unmet_with_nothing_failed": {
            name: round(value, 3) for name, value in notes["unmet_with_nothing_failed"].items()
        },
        "power_flow": {
            "buses": len(model.buses),
            "lines": len(model.lines),
            "transformers": len(model.transformers),
            "failures": len(assets),
        },
        "distribution_lines": notes["distribution_lines"],
        "assets": summary["asset_type"].value_counts().to_dict(),
        "warnings": warnings,
    }
    outputs.metadata.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    return outputs
