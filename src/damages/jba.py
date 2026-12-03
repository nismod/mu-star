"""JBA flood delivery inventory and climate parameters."""

import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Parameter:
    name: str
    long_name: str
    levels: tuple
    unit: str


@dataclass
class Subperil:
    name: str
    long_name: str
    unit: str
    code: str
    folder: str
    attribution: str
    citation: str
    parameter: Parameter


_BASELINE_GWL = 0.75  # degrees Celsius above pre-industrial temperature
_BASELINE_SLR = 0  # centimetres of additional global mean sea level rise
_SLR = Parameter(
    name="SLR",
    long_name="Sea level rise above pre-industrial",
    levels=(_BASELINE_SLR, 10, 20, 40, 80),
    unit="cm",
)
_GWL = Parameter(
    name="GWL",
    long_name="Global Warming Level above pre-industrial",
    levels=(_BASELINE_GWL, 2, 3, 4, 5),
    unit="degC",
)
_ATTRIBUTION = "Flood data provided by JBA Risk Management, © JBA Risk Management Limited 2026"
_CITATION = "JBA Risk Management Ltd (2026) Inland and coastal flood hazard maps for Mauritius and Rodrigues."
_FLUVIAL = Subperil(
    name="fluvial",
    long_name="JBA fluvial (riverine) flooding inundation depth",
    unit="m",
    code="FLRF",
    folder="FLRF - River Flood Maps",
    attribution=_ATTRIBUTION,
    citation=_CITATION,
    parameter=_GWL
)
_PLUVIAL = Subperil(
    name="pluvial",
    long_name="JBA pluvial (surface) flooding inundation depth",
    unit="m",
    code="FLSW",
    folder="FLSW - Surface Water Flood Maps",
    attribution=_ATTRIBUTION,
    citation=_CITATION,
    parameter=_GWL
)
_COASTAL = Subperil(
    name="coastal",
    long_name="JBA coastal flooding inundation depth",
    unit="m",
    code="STSU",
    folder="STSU - Coastal Flood Maps",
    attribution=_ATTRIBUTION,
    citation=_CITATION,
    parameter=_SLR
)
_RASTER_FILENAME = re.compile(
    r"MU_(?P<vintage>\d{6})_(?P<code>FLRF|FLSW|STSU)_U"
    r"(?:_(?P<climate_var>GWL\d+(?:[.-]\d+)?|GMSLR\d+cm))?"
    r"_RP(?P<rp>\d+)_RD_30m_4326\.tif"
)
SUBPERILS = {obj.name: obj for obj in (_FLUVIAL, _PLUVIAL, _COASTAL)}
RETURN_PERIODS = (20, 50, 100, 200, 500, 1500)


def discover_rasters(input_dir: Path, subperil_name: str):
    """
    Return the complete (parameter level, return period) -> path inventory.

    Also used by Snakemake so individual source TIFFs are tracked as inputs.
    Unexpected names and climate cases are errors, as are incomplete inventories.
    """
    subperil = SUBPERILS[subperil_name]
    parameter = subperil.parameter
    source_dir = Path(input_dir) / subperil.folder

    paths = sorted(
        Path(parent) / name
        for parent, _, files in os.walk(source_dir)
        for name in files
        if name.endswith(".tif")
    )

    rasters = {}
    for path in paths:
        match = _RASTER_FILENAME.fullmatch(path.name)
        if match is None or match["code"] != subperil.code:
            raise ValueError(f"Unexpected JBA depth raster: {path}")
        climate_var = match["climate_var"]
        if climate_var is None:
            level = parameter.levels[0]
        elif parameter == _SLR and climate_var.startswith("GMSLR"):
            level = int(climate_var.removeprefix("GMSLR").removesuffix("cm"))
        elif parameter == _GWL and climate_var.startswith(parameter.name):
            level = float(climate_var.removeprefix(parameter.name).replace("-", "."))
        else:
            raise ValueError(f"Unexpected {parameter.name} case for {subperil.name}: {path}")
        key = (level, int(match["rp"]))
        rasters[key] = path

    expected = {(level, rp) for level in parameter.levels for rp in RETURN_PERIODS}
    missing, extra = expected - rasters.keys(), rasters.keys() - expected
    if missing or extra:
        raise ValueError(f"Incomplete JBA {subperil.name}: missing {sorted(missing)}, unexpected {sorted(extra)}")

    return {key: rasters[key] for key in sorted(rasters)}
