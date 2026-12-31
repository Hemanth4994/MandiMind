"""Checks on one city-year of hourly data, run BEFORE the file goes into the lake.

Each check returns (name, passed, detail). Same idea as quality.py for the weather table:
a fault should trip the one check meant to catch it. A year that fails any check goes to
the quarantine folder, not the lake.
"""
from datetime import datetime, timedelta

from history_client import days_in_year

TEMP_RANGE = (-50.0, 60.0)          # degC
PERCENT_RANGE = (0.0, 100.5)        # humidity and cloud cover; 0.5 margin for rounding
PRECIP_RANGE = (0.0, 300.0)         # mm per hour
PRESSURE_RANGE = (300.0, 1100.0)    # hPa at the surface (Leh and Gangtok are high up)
WIND_RANGE = (0.0, 200.0)           # km/h
GRID_TOLERANCE = 0.5                # degrees between the city and the grid cell the API used


def _bad(values, lo, hi):
    return sum(1 for v in values if v is not None and not lo <= v <= hi)


def check_partition(data, year, city):
    """`city` is a dict with lat and lon. Returns a list of (name, passed, detail)."""
    out = []
    n = len(data["time"])
    expected = days_in_year(year) * 24
    out.append(("row_count", n == expected, f"{n} rows, expected {expected}"))

    t = data["time"]
    in_year = all(s.startswith(f"{year}-") for s in t)
    increasing = all(a < b for a, b in zip(t, t[1:]))
    out.append(("timestamps_ok", in_year and increasing,
                f"all in {year}: {in_year}, strictly increasing: {increasing}"))
    return out + _value_checks(data, city)


def check_window(data, start, end, city):
    """The same checks for a range of days (`start` and `end` are dates, both included). For the daily top-up."""
    out = []
    n = len(data["time"])
    expected = ((end - start).days + 1) * 24
    out.append(("row_count", n == expected, f"{n} rows, expected {expected}"))

    t = data["time"]
    first, last = f"{start.isoformat()}T00:00", f"{end.isoformat()}T23:00"
    in_window = bool(t) and t[0] == first and t[-1] == last
    increasing = all(a < b for a, b in zip(t, t[1:]))
    out.append(("timestamps_ok", in_window and increasing,
                f"first {t[0] if t else None}, last {t[-1] if t else None}, expected {first} to {last}; "
                f"strictly increasing: {increasing}"))
    return out + _value_checks(data, city)


def _value_checks(data, city):
    out = []
    cols = [k for k in data if k not in ("time", "grid_lat", "grid_lon", "elevation_m")]
    nulls = sum(1 for k in cols for v in data[k] if v is None)
    out.append(("no_nulls", nulls == 0, f"{nulls} null values"))

    b = _bad(data["temperature_2m"], *TEMP_RANGE)
    out.append(("temperature_range", b == 0, f"{b} values outside {TEMP_RANGE}"))

    b = _bad(data["relative_humidity_2m"], *PERCENT_RANGE) + _bad(data["cloud_cover"], *PERCENT_RANGE)
    out.append(("percent_range", b == 0, f"{b} humidity or cloud values outside {PERCENT_RANGE}"))

    b = (_bad(data["precipitation"], *PRECIP_RANGE) + _bad(data["surface_pressure"], *PRESSURE_RANGE)
         + _bad(data["wind_speed_10m"], *WIND_RANGE))
    out.append(("physical_range", b == 0, f"{b} rain, pressure or wind values outside their range"))

    dlat, dlon = abs(data["grid_lat"] - city["lat"]), abs(data["grid_lon"] - city["lon"])
    out.append(("grid_near_city", dlat <= GRID_TOLERANCE and dlon <= GRID_TOLERANCE,
                f"grid cell is {dlat:.2f} deg lat and {dlon:.2f} deg lon from the city"))
    return out


CHECK_NAMES = ["row_count", "timestamps_ok", "no_nulls", "temperature_range",
               "percent_range", "physical_range", "grid_near_city"]


def expected_times(year):
    """The hourly timestamps a complete year must have (used by tests and by the fake API)."""
    t0 = datetime(year, 1, 1)
    return [(t0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(days_in_year(year) * 24)]
