"""Maps of economic output and its relation to utilities (plotting only).

Reads the tables written by ``economy.utilities.econ_utilities`` and draws:

- asset_locations.png: water plants, wastewater plants and substations.
- voronoids.png: catchments of main roads, wastewater plants, water plants and substations.
- <section>_var.png (and total_var.png): output per section, summed over each
  catchment and drawn at the catchment's seed.
"""

import re
from pathlib import Path


def econ_utilities_plots(
    data_directory,
    tables,
    roads_path,
    country_code,
    plot_limits,
    full_plots,
    dpi,
    voronoids_fig,
    econ_utilities_figs,
):
    import contextily as ctx
    import geopandas as gpd
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.colors as matc
    import matplotlib.pyplot as plt
    import numpy as np
    import osmnx as ox
    import pandas as pd
    import reverse_geocoder as rg
    import scalenav.oop as snoo
    import shapely as shp
    from globdata import ISIC_CODES, plotting
    from globdata.catalogue import load_catalogue
    from globdata.parameters import make_long_labels
    from ibis import _
    from matplotlib_scalebar.scalebar import ScaleBar

    data_directory = Path(data_directory)
    voronoids_fig = Path(voronoids_fig)
    econ_utilities_figs = Path(econ_utilities_figs)
    voronoids_fig.parent.mkdir(parents=True, exist_ok=True)
    econ_utilities_figs.mkdir(parents=True, exist_ok=True)
    limits = plot_limits

    voronoi_nodes = gpd.read_parquet(data_directory / tables["voronoi_nodes"])
    assets = gpd.read_parquet(data_directory / tables["assets"])
    main_road_nodes = gpd.read_parquet(data_directory / tables["main_road_nodes"])
    main_roads = gpd.read_parquet(data_directory / tables["main_roads"])
    activity_nodes = pd.read_parquet(data_directory / tables["activity_nodes"])
    wtp, wwtp, substations = (assets[assets["kind"] == kind] for kind in ("wtp", "wwtp", "substation"))

    conn = snoo.connect()
    gadm = (
        conn.read_parquet(load_catalogue()["gadm_gid_0"])
        .filter(_["gid_0"].isin([country_code]))
        .cast({"geometry_simple": "GEOMETRY"})
        .execute()
        .set_crs("epsg:4326")
    )
    roads = conn.read_parquet(roads_path).select("id", "geometry").execute().set_crs("epsg:4326")

    # Preview plot of utility assets locations
    fig, ax = plt.subplots(figsize=(10, 10))
    ax.set_axis_off()
    gadm.plot(ax=ax, linewidth=0.7, facecolor="none")
    wtp.plot(ax=ax, color="darkblue", label="Water TP")
    wwtp.plot(ax=ax, color="orange", label="Waste Water TP")
    substations.plot(ax=ax, color="darkred", label="Power Substations")
    ax.set_xlim(limits[0::2])
    ax.set_ylim(limits[1::2])
    ax.legend()
    try:
        ctx.add_basemap(
            ax=ax,
            source=ctx.providers.Esri.WorldImagery,
            crs="EPSG:4326",
            zoom=11,
            attribution="Basemap: Esri World Imagery",
        )
    except Exception:  # no network: the map is still useful without a basemap
        pass
    ax.set_title("Locations of utility assets")
    plt.savefig(econ_utilities_figs / "asset_locations.png")
    plt.close()

    # Scale bar: metres per degree of longitude at the middle of the map
    bbox_x, bbox_y = np.mean(limits[0::2]), np.mean(limits[1::2])
    dx = (
        gpd.GeoSeries(shp.Point(bbox_x + 0.5, bbox_y), crs="epsg:4326")
        .to_crs("esri:54009")
        .distance(gpd.GeoSeries(shp.Point(bbox_x - 0.5, bbox_y), crs="epsg:4326").to_crs("esri:54009"))[0]
    )

    # Catchments
    voronoids_params = {"linewidth": 0.1, "cmap": "Set2", "markersize": 0.1}
    markersize, color = 5, "darkred"
    fig, axs = plt.subplots(ncols=4, nrows=1, figsize=(20, 5))
    for ax in axs:
        ax.set_xlim(limits[0::2])
        ax.set_ylim(limits[1::2])
        ax.set_axis_off()

    panels = [
        ("voronoi_seed", "Main road access", main_road_nodes, markersize / 4),
        ("wwtp_seed", "Waste Water Treatment Plants", wwtp, markersize),
        ("wtp_seed", "Water Treatment Plants", wtp, markersize),
        ("substat_seed", "Power Substations", substations, markersize),
    ]
    for ax, (seed, title, points, size) in zip(axs, panels):
        if full_plots:
            voronoi_nodes.plot(ax=ax, column=seed, **voronoids_params)
        points.plot(ax=ax, markersize=size, color=color)
        ax.set(title=title)
        gadm.plot(ax=ax, linewidth=0.3, facecolor="none")
    axs[3].add_artist(ScaleBar(dx=dx, location="lower right", scale_loc="bottom"))
    fig.suptitle("Catchment clusters for utilities")
    plt.savefig(voronoids_fig, dpi=dpi)
    plt.close()

    # Output per section, by catchment
    def geocoder_xy(query: str):
        return ox.geocode(query=query)[::-1]

    def geocode_coords(coords):
        return rg.search(coords)[0]["name"]

    map_features = {
        "H": {
            "Airport": geocoder_xy("airport, Mauritius"),
            "Port": geocoder_xy("Port, Port-Louis, Mauritius"),
        },
        "P": {
            "Univ of Technology": geocoder_xy("University of technology, Mauritius"),
            "Uni de Mascaraignes": geocoder_xy("Universite des Mascareignes, Maurice"),
        },
    }

    seed_vars = ["voronoi_seed", "wwtp_seed", "wtp_seed", "substat_seed"]
    seed_full_label = {
        "voronoi_seed": "Road network",
        "wwtp_seed": "Waste Water Treatment",
        "wtp_seed": "Water Treatment",
        "substat_seed": "Power Substations",
    }
    seed_assets = {"wwtp_seed": wwtp, "wtp_seed": wtp, "substat_seed": substations}
    output_cols_list = [c for c in activity_nodes.columns if re.fullmatch(r"osm_[A-U]_var", c)] + ["total_var"]
    top_n_annotate = 3
    annotations_params = dict(
        shift=1,  # 0 = centre, 1 = axes border
        curvature=0.05,
        text_color="dimgray",
        arrow_color="0.35",
        text_size=7,
        line_width=0.3,
        arrowhead_size=9,
        arrowprops=None,
        fontweight="normal",
        alpha=1.0,
    )

    # Output summed over each catchment, at the seed node; one colour scale for all maps
    by_seed = {}
    for seed in seed_vars:
        totals = activity_nodes.groupby(seed)[output_cols_list].sum().reset_index()
        by_seed[seed] = gpd.GeoDataFrame(
            totals.merge(voronoi_nodes[["node_id", "geometry"]], left_on=seed, right_on="node_id"),
            geometry="geometry",
        )
    output_norm = matc.LogNorm(vmin=1, vmax=max(df[output_cols_list].max().max() for df in by_seed.values()))

    print("Plotting per sector")
    for var in output_cols_list:
        section = var.split("_")[1] if var != "total_var" else None
        fig, axs = plt.subplots(nrows=1, ncols=len(seed_vars), figsize=(5 * len(seed_vars), 5))
        fig.suptitle("Total: Sectors C-S" if section is None else "".join(make_long_labels([var], ISIC_CODES)))

        for seed, ax in zip(seed_vars, axs):
            ax.set_xlim(limits[0::2])
            ax.set_ylim(limits[1::2])
            sector_data = by_seed[seed][[var, seed, "geometry"]].sort_values(by=var, ascending=True)
            values = sector_data[var].fillna(0).astype(float)
            sizes = values.clip(lower=0) / np.max(values) * 50 + 10

            gadm.plot(ax=ax, linewidth=0.3, facecolor="none", edgecolor="black")
            roads.plot(ax=ax, linewidth=0.1, color="dimgray", alpha=0.4)

            if seed == "voronoi_seed":
                main_roads.plot(ax=ax, linewidth=0.7, color="red", linestyle="-", label="Main Roads")
                features = map_features.get(section)
                if features:
                    try:
                        plotting.annotate_radially(
                            ax,
                            pd.Series(features, name="coordinates"),
                            shift=0.7,
                            curvature=0.1,
                            text_color="black",
                            arrow_color="0.35",
                            text_size=9,
                            line_width=0.7,
                            arrowhead_size=7,
                            arrowprops=None,
                            fontweight="normal",
                            alpha=1.0,
                            backgroundcolor="white",
                        )
                    except Exception as error:  # labels are a nicety: keep the map
                        print(f"Could not annotate section {section}: {error}")
                settlements = sector_data.tail(3)["geometry"].copy()
                settlements.index = settlements.apply(lambda point: geocode_coords((point.y, point.x)))
                settlements = settlements.loc[~settlements.index.duplicated(keep="first")]
                plotting.annotate_radially(ax, settlements, **annotations_params)
                ax.legend()
            else:
                # Label the assets whose catchments hold the most output
                asset_output = seed_assets[seed].merge(
                    sector_data[[seed, var]], left_on="id", right_on=seed, how="left"
                )
                asset_output.index = seed_assets[seed]["name"]
                top = asset_output.sort_values(by=var, ascending=False)["geometry"].head(top_n_annotate)
                plotting.annotate_radially(ax, top, **annotations_params)

            scatter = ax.scatter(
                sector_data.geometry.x,
                sector_data.geometry.y,
                s=sizes,
                c=values,
                norm=output_norm,
                cmap="viridis_r",
                alpha=1,
                linewidth=0,
                zorder=4,
            )
            ax.set_title(seed_full_label[seed])
            ax.axis("off")

        fig.colorbar(scatter, ax=axs[-1], fraction=0.02, pad=0.04, label="Total Output (USD $)")
        axs[-1].add_artist(ScaleBar(dx=dx, location="lower right", scale_loc="bottom"))
        plt.savefig(econ_utilities_figs / f"{var}.png", dpi=dpi)
        plt.close()
