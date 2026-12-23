import h3
import pytest

from pebblin_core.config import Settings
from pebblin_core.geo import distance_band, load_cities, snap


@pytest.mark.parametrize(
    "km,band",
    [
        (0, "<2 km"),
        (1.99, "<2 km"),
        (2, "2–5 km"),
        (4.99, "2–5 km"),
        (5, "5–10 km"),
        (9.99, "5–10 km"),
        (10, "10+ km"),
        (4000, "10+ km"),
    ],
)
def test_bands(km, band):
    assert distance_band(km) == band


def test_snap_gives_the_centre_of_the_res_7_cell():
    snapped = snap(12.971598, 77.594566)
    assert h3.get_resolution(snapped.h3_cell) == 7
    assert snapped.h3_cell == h3.latlng_to_cell(12.971598, 77.594566, 7)
    assert (snapped.lat, snapped.lon) == h3.cell_to_latlng(snapped.h3_cell)
    assert (snapped.lat, snapped.lon) != (12.971598, 77.594566)


def test_snapping_is_stable():
    first = snap(12.971598, 77.594566)
    assert snap(first.lat, first.lon) == first


def test_cities():
    cities = load_cities()
    assert len(cities) >= 45
    assert len({city.name for city in cities.values()}) == len(cities)
    for city in cities.values():  # India's bounding box, which also catches swapped values
        assert 6 < city.lat < 36 and 68 < city.lon < 98, city.id
    mumbai = cities["mumbai"]  # the test city (A31)
    assert (mumbai.lat, mumbai.lon) == Settings(_env_file=None).city_center
