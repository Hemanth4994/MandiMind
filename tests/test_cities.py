"""The city list: unique, inside India, safe to use in a folder name."""
import re

from cities import CITIES, city_list, slugify


def test_slug_is_safe_for_folders_and_athena():
    assert slugify("Port Blair") == "port_blair"
    assert all(re.fullmatch(r"[a-z0-9_]+", c["slug"]) for c in city_list())


def test_no_duplicates():
    cities = city_list()
    assert len({c["slug"] for c in cities}) == len(cities)
    assert len({(c["lat"], c["lon"]) for c in cities}) == len(cities)


def test_all_inside_the_india_bounding_box():
    for name, _state, lat, lon in CITIES:
        assert 6.0 <= lat <= 37.0 and 68.0 <= lon <= 98.0, name


def test_enough_cities_and_limit_keeps_the_first_ones():
    assert len(CITIES) >= 100
    assert [c["slug"] for c in city_list(2)] == ["mumbai", "delhi"]
