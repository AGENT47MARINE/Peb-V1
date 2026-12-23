"""Places. An exact position is snapped to its H3 cell before it is stored or shown."""

from dataclasses import dataclass
from functools import cache
from pathlib import Path

import h3
import yaml

CITIES_PATH = Path(__file__).resolve().parents[3] / "data" / "cities.yaml"


@dataclass(frozen=True)
class SnappedLocation:
    h3_cell: str
    lat: float  # the cell's centre, like `lon`
    lon: float


@dataclass(frozen=True)
class City:
    id: str
    name: str
    lat: float
    lon: float


def snap(lat: float, lon: float, res: int = 7) -> SnappedLocation:
    cell = h3.latlng_to_cell(lat, lon, res)
    return SnappedLocation(cell, *h3.cell_to_latlng(cell))


def distance_band(km: float) -> str:
    if km < 2:
        return "<2 km"
    if km < 5:
        return "2–5 km"
    if km < 10:
        return "5–10 km"
    return "10+ km"


@cache
def load_cities() -> dict[str, City]:
    """The cities of `data/cities.yaml` by id, in file order."""
    entries = yaml.safe_load(CITIES_PATH.read_text(encoding="utf-8"))
    return {entry["id"]: City(**entry) for entry in entries}
