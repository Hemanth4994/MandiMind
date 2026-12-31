"""Client for the Open-Meteo historical weather API (hourly), one city and one year per call.

Open-Meteo is free for non-commercial use under CC BY 4.0 and has call limits.
This module never loops over cities. It makes one call, and it raises a clear error class:

- UpstreamError: timeout, connection error, HTTP 5xx. Retried here, then raised.
- RateLimited:   HTTP 429 that is not a per-minute limit. The caller must stop the run.
- BadResponse:   HTTP 200 (or another 4xx) with data we cannot use.
"""
import re
import time
from datetime import date

import requests

URL = "https://archive-api.open-meteo.com/v1/archive"
TIMEZONE = "Asia/Kolkata"       # file years are local years: a full year has 8760 (or 8784) rows
TIME_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")   # 2024-01-31T23:00, no offset
# column name in our files == variable name in the API
VARIABLES = [
    "temperature_2m",           # degC
    "relative_humidity_2m",     # %
    "precipitation",            # mm per hour
    "surface_pressure",         # hPa
    "cloud_cover",              # %
    "wind_speed_10m",           # km/h
]


class UpstreamError(Exception):
    pass


class RateLimited(Exception):
    pass


class BadResponse(Exception):
    pass


def estimate_units(days, n_variables=len(VARIABLES)):
    """ESTIMATE of how many API calls one request costs.

    Open-Meteo counts a request as more than one call when it has more than 10 variables
    or more than 14 days. The exact formula is on their pricing page and can change, so this
    is a planning number, not a promise. The run budget uses it with a safety margin.
    """
    return max(1.0, n_variables / 10) * max(1.0, days / 14)


def days_in_year(year):
    return (date(year + 1, 1, 1) - date(year, 1, 1)).days


class ArchiveClient:
    def __init__(self, session=None, sleep=time.sleep, timeout=(10, 60), retries=3, minute_wait=65, model=None):
        self.session = session or requests.Session()
        self.model = model            # None = let Open-Meteo choose; a name like "era5" pins one dataset
        self.sleep = sleep
        self.timeout = timeout
        self.retries = retries
        self.minute_wait = minute_wait

    def fetch_year(self, lat, lon, year):
        """One full local year. Return {"time": [...], <variable>: [...], "grid_lat": x, "grid_lon": y, "elevation_m": z}."""
        return self.fetch_range(lat, lon, f"{year}-01-01", f"{year}-12-31")

    def fetch_range(self, lat, lon, start_date, end_date):
        """The same for any range of local days (strings like 2026-12-10, both days included)."""
        params = {
            "latitude": lat, "longitude": lon,
            "start_date": start_date, "end_date": end_date,
            "hourly": ",".join(VARIABLES),
            "timezone": TIMEZONE, "format": "json",
        }
        if self.model:
            params["models"] = self.model
        minute_waits = 0
        attempt = 0
        while True:
            attempt += 1
            try:
                r = self.session.get(URL, params=params, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as e:
                if attempt < self.retries:
                    self.sleep(2 ** attempt)
                    continue
                raise UpstreamError(f"{type(e).__name__}: {e}"[:300]) from e

            if r.status_code == 429:
                reason = _reason(r)
                if "minut" in reason.lower() and minute_waits < 2:
                    minute_waits += 1
                    self.sleep(self.minute_wait)
                    attempt -= 1            # a wait for the minute limit is not a failed try
                    continue
                raise RateLimited(f"HTTP 429: {reason}"[:300])
            if r.status_code >= 500:
                if attempt < self.retries:
                    self.sleep(2 ** attempt)
                    continue
                raise UpstreamError(f"HTTP {r.status_code}: {_reason(r)}"[:300])
            if r.status_code != 200:
                raise BadResponse(f"HTTP {r.status_code}: {_reason(r)}"[:300])
            return _parse(r)


def _reason(r):
    try:
        return str(r.json().get("reason", ""))[:200]
    except Exception:
        return (r.text or "")[:200]


def _parse(r):
    try:
        body = r.json()
        hourly = body["hourly"]
        out = {"time": list(hourly["time"])}
        for v in VARIABLES:
            out[v] = list(hourly[v])
        out["grid_lat"] = float(body["latitude"])
        out["grid_lon"] = float(body["longitude"])
        out["elevation_m"] = body.get("elevation")
    except Exception as e:
        raise BadResponse(f"unexpected response shape: {type(e).__name__}: {e}"[:300]) from e
    n = len(out["time"])
    if any(len(out[v]) != n for v in VARIABLES):
        raise BadResponse("variable lists have different lengths")
    if not all(isinstance(t, str) and TIME_FORMAT.fullmatch(t) for t in out["time"]):
        raise BadResponse("time values are not local ISO timestamps like 2024-01-31T23:00")
    return out
