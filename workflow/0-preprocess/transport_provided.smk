"""Road and metro inputs from the provided data, and a system diagram of the built networks.

The provided data are a dated snapshot under incoming/ (transport_land.provided
in config/transport/transport.yaml; README.md in the snapshot folder). These
rules turn them into the island inputs (transport-data items 11 and 15-17)
under processed/transport/{island}/provided/, which transport_road_network
and transport_metro_network read.

    snapshot roads ──> transport_provided_roads ──> transport_road_network ──┐
    snapshot metro ──> transport_provided_metro ──> transport_metro_network ─┼─> transport_system_diagram
    bus (transport_open_bus) ──────────────────────> transport_bus_network ──┘
"""

TL_PROVIDED = TL["provided"]


rule transport_provided_roads:
    """
    An island's road network from the provided road lines: drivable classes
    (M-numbered trunk roads as motorway), split at shared vertices, node ids,
    largest connected component. Writes layer "edges" (item 11 schema) and a
    summary JSON.

    Test with:
    snakemake -c1 data/processed/transport/mauritius/provided/roads.gpkg
    """
    wildcard_constraints:
        island="mauritius|rodrigues",
    input:
        roads=lambda wc: f"{wc.data}/{TL_PROVIDED['roads'][wc.island]}",
        code="src/transport/provided.py",
        script=f"{TL_SCRIPTS}/transport_provided_roads.py",
    output:
        roads=f"{TL_ISLAND}/provided/roads.gpkg",
        summary=f"{TL_ISLAND}/provided/roads-summary.json",
    params:
        crs=TL["crs_metric"],
    shell:
        """
        python {input.script} --roads {input.roads:q} --crs-metric {params.crs} \
            --output {output.roads} --summary {output.summary}
        """


rule transport_provided_metro:
    """
    Metro Express stations, lines and station order (items 15-17) from the
    provided track sections, station points and the curated station order.
    Fails if a station is missing, over 100 m from its line or out of order.

    Test with:
    snakemake -c1 data/processed/transport/mauritius/provided/metro_line_stations.csv
    """
    input:
        sections=f"{{data}}/{TL_PROVIDED['metro']['sections']}",
        stations=f"{{data}}/{TL_PROVIDED['metro']['stations']}",
        line_stations=f"{{data}}/{TL_PROVIDED['metro']['line_stations']}",
        code="src/transport/provided.py",
        script=f"{TL_SCRIPTS}/transport_provided_metro.py",
    output:
        stations="{data}/processed/transport/mauritius/provided/metro_stations.gpkg",
        lines="{data}/processed/transport/mauritius/provided/metro_lines.gpkg",
        line_stations="{data}/processed/transport/mauritius/provided/metro_line_stations.csv",
    params:
        crs=TL["crs_metric"],
    shell:
        """
        python {input.script} --sections {input.sections:q} --stations {input.stations:q} \
            --line-stations {input.line_stations:q} --crs-metric {params.crs} \
            --output-stations {output.stations} --output-lines {output.lines} \
            --output-line-stations {output.line_stations}
        """


rule transport_system_diagram:
    """
    Map of an island's built road network by class, buses per hour on each
    road, and its metro lines and stations (no buses or metro on Rodrigues).

    Test with:
    snakemake -c1 data/processed/transport/mauritius/figures/system-diagram.png
    """
    input:
        road_edges=rules.transport_road_network.output.edges,
        metro_stations=rules.transport_metro_network.output.stations,
        metro_segments=rules.transport_metro_network.output.segments,
        bus_segments=rules.transport_bus_network.output.segments,
        bus_stops=rules.transport_bus_network.output.stops,
        code="src/transport/plots.py",
        script=f"{TL_SCRIPTS}/transport_system_diagram.py",
    output:
        f"{TL_ISLAND}/figures/system-diagram.png",
    shell:
        """
        python {input.script} --island {wildcards.island} --road-edges {input.road_edges} \
            --metro-stations {input.metro_stations} --metro-segments {input.metro_segments} \
            --bus-segments {input.bus_segments} --bus-stops {input.bus_stops} --output {output}
        """
