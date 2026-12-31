"""ArchiveClient with a fake HTTP session: what it asks for, what it returns, and how each failure is classified."""
import pytest
import requests

import history_client as hc
from fakes import FakeResponse, FakeSession, api_body, good_year


def client(*script):
    sleeps = []
    return hc.ArchiveClient(FakeSession(*script), sleep=sleeps.append), sleeps


def ok():
    return FakeResponse(200, api_body(good_year(2023)))


def test_the_request_asks_for_one_full_local_year():
    c, _ = client(ok())
    c.fetch_year(12.97, 77.59, 2023)
    call = c.session.calls[0]
    assert call["url"] == hc.URL
    p = call["params"]
    assert (p["start_date"], p["end_date"]) == ("2023-01-01", "2023-12-31")
    assert p["hourly"] == ",".join(hc.VARIABLES) and p["timezone"] == "Asia/Kolkata"
    assert "models" not in p                                  # not sent unless asked for
    assert (p["latitude"], p["longitude"]) == (12.97, 77.59)


def test_a_dataset_can_be_pinned():
    c = hc.ArchiveClient(FakeSession(ok()), model="era5")
    c.fetch_year(1, 1, 2023)
    assert c.session.calls[0]["params"]["models"] == "era5"


def test_timestamps_with_an_offset_are_refused_with_a_clear_message():
    body = api_body(good_year(2023))
    body["hourly"]["time"] = [t + "+05:30" for t in body["hourly"]["time"]]
    c, _ = client(FakeResponse(200, body))
    with pytest.raises(hc.BadResponse, match="local ISO"):
        c.fetch_year(1, 1, 2023)


def test_the_response_is_turned_into_lists_plus_grid_facts():
    c, _ = client(ok())
    d = c.fetch_year(12.97, 77.59, 2023)
    assert len(d["time"]) == 8760 and set(hc.VARIABLES) <= set(d)
    assert (d["grid_lat"], d["grid_lon"], d["elevation_m"]) == (12.97, 77.59, 900.0)


def test_a_server_error_is_retried():
    c, sleeps = client(FakeResponse(503, {"reason": "busy"}), ok())
    assert len(c.fetch_year(1, 1, 2023)["time"]) == 8760
    assert sleeps == [2]


def test_server_errors_every_time_raise_upstream_error():
    c, _ = client(*[FakeResponse(502, text="Bad Gateway")] * 3)
    with pytest.raises(hc.UpstreamError, match="502"):
        c.fetch_year(1, 1, 2023)
    assert len(c.session.calls) == 3


def test_timeouts_raise_upstream_error_after_the_retries():
    c, _ = client(*[requests.Timeout("read timed out")] * 3)
    with pytest.raises(hc.UpstreamError, match="Timeout"):
        c.fetch_year(1, 1, 2023)


def test_a_daily_limit_stops_at_once():
    c, sleeps = client(FakeResponse(429, {"error": True, "reason": "Daily API request limit exceeded."}))
    with pytest.raises(hc.RateLimited, match="Daily"):
        c.fetch_year(1, 1, 2023)
    assert sleeps == [] and len(c.session.calls) == 1


def test_a_minute_limit_waits_and_tries_again():
    c, sleeps = client(FakeResponse(429, {"reason": "Minutely API request limit exceeded. Try again in one minute."}), ok())
    assert len(c.fetch_year(1, 1, 2023)["time"]) == 8760
    assert sleeps == [65]


def test_other_client_errors_are_a_bad_response():
    c, _ = client(FakeResponse(400, {"error": True, "reason": "Parameter 'models' is invalid"}))
    with pytest.raises(hc.BadResponse, match="models"):
        c.fetch_year(1, 1, 2023)


def test_a_body_with_the_wrong_shape_is_a_bad_response():
    c, _ = client(FakeResponse(200, {"hourly": {"time": ["2023-01-01T00:00"]}}))
    with pytest.raises(hc.BadResponse, match="shape"):
        c.fetch_year(1, 1, 2023)


def test_lists_of_different_length_are_a_bad_response():
    body = api_body(good_year(2023))
    body["hourly"]["cloud_cover"] = body["hourly"]["cloud_cover"][:-1]
    c, _ = client(FakeResponse(200, body))
    with pytest.raises(hc.BadResponse, match="different lengths"):
        c.fetch_year(1, 1, 2023)


def test_estimated_cost():
    assert hc.estimate_units(10) == 1.0                       # short and small: one call
    assert hc.estimate_units(365) == pytest.approx(365 / 14)  # a year of 6 variables
    assert hc.estimate_units(14, n_variables=20) == pytest.approx(2.0)
    assert hc.days_in_year(2024) == 366 and hc.days_in_year(2023) == 365


def test_a_range_asks_for_exactly_those_days_and_returns_their_hours():
    from fakes import good_range, api_body as body
    c, _ = client(FakeResponse(200, body(good_range("2026-12-10", "2026-12-23"))))
    d = c.fetch_range(12.97, 77.59, "2026-12-10", "2026-12-23")
    p = c.session.calls[0]["params"]
    assert (p["start_date"], p["end_date"]) == ("2026-12-10", "2026-12-23")
    assert len(d["time"]) == 14 * 24 and d["time"][0] == "2026-12-10T00:00" and d["time"][-1] == "2026-12-23T23:00"

