"""Plot every climate level and return period from a JBA flood Zarr cube."""

import argparse
import logging
from itertools import product
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import xarray as xr
from matplotlib.colors import BoundaryNorm
from matplotlib.ticker import MultipleLocator

ISLANDS = {
    "Mauritius": (57.256622, -20.572368, 57.856750, -19.916548),
    "Rodrigues": (63.262711, -19.807408, 63.533936, -19.638707),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zarr", help="Path to source-jba.zarr")
    parser.add_argument("--output", type=Path, default=Path("flood-plots"), help="Output directory")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args.output.mkdir(parents=True, exist_ok=True)

    boundaries = np.linspace(0, 2, 21)
    cmap = plt.get_cmap("Blues", len(boundaries) - 1)
    norm = BoundaryNorm(boundaries, cmap.N, clip=True)

    with xr.open_zarr(args.zarr, consolidated=False) as ds:
        depths = ds.inundation_depth
        layer_dims = [dim for dim in depths.dims if dim not in ("x", "y")]
        prefix = ds.attrs.get("subperil", "flood")
        # Proportional widths and equal aspect give both maps the same degrees per inch.
        widths = [east - west for west, south, east, north in ISLANDS.values()]
        for indices in product(*(range(depths.sizes[dim]) for dim in layer_dims)):
            depth = depths.isel(dict(zip(layer_dims, indices, strict=True)))
            labels = {}
            for dim in layer_dims:
                value = depth[dim].item()
                labels[dim] = f"{value:g}" if isinstance(value, (int, float)) else str(value)
            filename = "_".join([prefix, *(f"{dim}-{value}" for dim, value in labels.items())])
            fig, axes = plt.subplots(
                1,
                2,
                figsize=(9, 6),
                constrained_layout=True,
                gridspec_kw={"width_ratios": widths},
            )
            for (name, (west, south, east, north)), ax in zip(ISLANDS.items(), axes, strict=True):
                island = depth.sel(x=slice(west, east), y=slice(north, south))
                image = island.plot(
                    ax=ax,
                    x="x",
                    y="y",
                    cmap=cmap,
                    norm=norm,
                    add_colorbar=False,
                )
                ax.set_title(name)
                ax.set_xlabel("")
                ax.set_ylabel("")
                ax.set_xlim(west, east)
                ax.set_ylim(south, north)
                ax.set_aspect("equal")
                ax.xaxis.set_major_locator(MultipleLocator(0.1))
                ax.yaxis.set_major_locator(MultipleLocator(0.1))
                for spine in ax.spines.values():
                    spine.set_visible(False)
                ax.grid(alpha=0.2)
            fig.supxlabel("Longitude [deg]")
            fig.supylabel("Latitude [deg]")
            fig.colorbar(image, ax=axes, label="Depth (m)", boundaries=boundaries)
            title = ", ".join(f"{dim}={value}" for dim, value in labels.items())
            fig.suptitle(f"JBA {prefix} flood depth: {title}")
            output_path = args.output / f"{filename}.png"
            fig.savefig(output_path, dpi=200, bbox_inches="tight")
            logging.info("Saved %s", output_path)
            plt.close(fig)


if __name__ == "__main__":
    main()
