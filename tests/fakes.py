"""A fake Open-Meteo archive: the response body has the shape the real API documents, nothing else."""
import math
from datetime import date, datetime, timedelta

from history_checks import expected_times
from history_client import VARIABLES


def good_year(year, lat=12.97, lon=77.59):
    """One complete, healthy city-year in the shape ArchiveClient returns."""
    times = expected_times(year)
    n = len(times)
    return {
        "time": times,
        "temperature_2m": [25 + 5 * math.sin(i / 24 * 2 * math.pi) for i in range(n)],
        "relative_humidity_2m": [60.0] * n, "precipitation": [0.0] * n,
        "surface_pressure": [950.0] * n, "cloud_cover": [40.0] * n, "wind_speed_10m": [10.0] * n,
        "grid_lat": lat, "grid_lon": lon, "elevation_m": 900.0,
    }


def api_body(data):
    """The JSON body of a successful archive call."""
    return {"latitude": data["grid_lat"], "longitude": data["grid_lon"], "elevation": data["elevation_m"],
            "hourly": {k: data[k] for k in ["time"] + VARIABLES}}


class FakeResponse:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    """Returns the scripted responses in order (an Exception in the list is raised). Remembers every call."""
    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    """Stands in for ArchiveClient in run-level tests. `plan` maps call number (1, 2, ...) to an exception or a function(data)->data."""
    def __init__(self, plan=None):
        self.plan, self.calls = plan or {}, []

    def fetch_year(self, lat, lon, year):
        self.calls.append((lat, lon, year))
        step = self.plan.get(len(self.calls))
        if isinstance(step, Exception):
            raise step
        data = good_year(year, lat, lon)
        return step(data) if step else data


def good_range(start, end, lat=12.97, lon=77.59):
    """A healthy city, every hour from `start` to `end` (date strings, both days included)."""
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    t0 = datetime(d0.year, d0.month, d0.day)
    n = ((d1 - d0).days + 1) * 24
    return {
        "time": [(t0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(n)],
        "temperature_2m": [25 + 5 * math.sin(i / 24 * 2 * math.pi) for i in range(n)],
        "relative_humidity_2m": [60.0] * n, "precipitation": [0.0] * n,
        "surface_pressure": [950.0] * n, "cloud_cover": [40.0] * n, "wind_speed_10m": [10.0] * n,
        "grid_lat": lat, "grid_lon": lon, "elevation_m": 900.0,
    }


class FakeRangeClient:
    """Stands in for ArchiveClient in the top-up tests. `plan` maps call number (1, 2, ...) to an exception or a function(data)->data."""
    def __init__(self, plan=None):
        self.plan, self.calls = plan or {}, []

    def fetch_range(self, lat, lon, start_date, end_date):
        self.calls.append((lat, lon, start_date, end_date))
        step = self.plan.get(len(self.calls))
        if isinstance(step, Exception):
            raise step
        data = good_range(start_date, end_date, lat, lon)
        return step(data) if step else data
