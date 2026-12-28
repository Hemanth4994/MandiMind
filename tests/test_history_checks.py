"""The seven partition checks. Each fault must trip exactly the one check meant to catch it."""
import pytest

from fakes import good_year
from history_checks import CHECK_NAMES, check_partition

CITY = {"lat": 12.97, "lon": 77.59}


def failed(data, year=2023):
    return {name for name, ok, _ in check_partition(data, year, CITY) if not ok}


def test_a_healthy_year_passes_all_checks():
    results = check_partition(good_year(2023), 2023, CITY)
    assert [n for n, _, _ in results] == CHECK_NAMES and all(ok for _, ok, _ in results)


def test_a_leap_year_has_one_more_day():
    assert failed(good_year(2024), 2024) == set()
    assert failed(good_year(2023), 2024) == {"row_count", "timestamps_ok"}   # 365 days of data, 366 expected, wrong year


def drop_hour(d):
    for k in ["time", "temperature_2m", "relative_humidity_2m", "precipitation", "surface_pressure", "cloud_cover", "wind_speed_10m"]:
        d[k] = d[k][:100] + d[k][101:]


def repeat_hour(d):
    d["time"][100] = d["time"][99]


def set_value(key, value):
    def f(d):
        d[key][500] = value
    return f


def shift_grid(d):
    d["grid_lat"] += 2.0


@pytest.mark.parametrize("fault, expected", [
    (drop_hour, "row_count"),
    (repeat_hour, "timestamps_ok"),
    (set_value("temperature_2m", None), "no_nulls"),
    (set_value("temperature_2m", 99.0), "temperature_range"),
    (set_value("relative_humidity_2m", 130.0), "percent_range"),
    (set_value("cloud_cover", -5.0), "percent_range"),
    (set_value("precipitation", -1.0), "physical_range"),
    (set_value("surface_pressure", 50.0), "physical_range"),
    (set_value("wind_speed_10m", 500.0), "physical_range"),
    (shift_grid, "grid_near_city"),
])
def test_each_fault_is_caught_by_the_right_check(fault, expected):
    d = good_year(2023)
    fault(d)
    assert failed(d) == {expected}


def test_the_year_must_match():
    assert failed(good_year(2023), 2022) == {"timestamps_ok"}      # same length (365 days), wrong year
