"""history_load.run with a fake client: resume, budget, rejection, outages, rate limits, and what gets recorded."""
import duckdb
import pytest

import health
import history_client as hc
import history_load
import lake
from cities import city_list
from conftest import rows, run_script
from fakes import FakeClient

COST = hc.estimate_units(365) * history_load.SAFETY     # what one non-leap year costs against the budget (about 31)


def go(tmp_path, client, cities=2, years=(2022, 2023), budget=5000.0, sleeps=None, **kw):
    sleeps = [] if sleeps is None else sleeps
    return history_load.run(client, str(tmp_path / "lake"), str(tmp_path / "db.duckdb"), city_list(cities),
                            list(years), budget=budget, pace=kw.pop("pace", 0), sleep=sleeps.append,
                            out=lambda *_: None, **kw)


def db(tmp_path, sql):
    return rows(tmp_path / "db.duckdb", sql)


def test_a_clean_load_fills_the_lake_and_records_the_run(tmp_path):
    result = go(tmp_path, FakeClient())
    assert (result["status"], result["data_status"], result["loaded"], result["rows"]) == ("success", "ok", 4, 4 * 8760)
    assert lake.stats(tmp_path / "lake")["files"] == 4
    assert db(tmp_path, "select source, pipeline_status, data_status, failed_checks, error from ops.pipeline_runs") \
        == [("history", "success", "ok", "", "")]
    assert db(tmp_path, "select status, count(*), sum(rows) from ops.history_loads group by status") == [("loaded", 4, 4 * 8760)]
    checks = db(tmp_path, "select check_name, passed from ops.quality_checks order by check_name")
    assert len(checks) == 7 and all(ok for _, ok in checks) and all(n.startswith("history:") for n, _ in checks)


def test_running_again_does_nothing(tmp_path):
    go(tmp_path, FakeClient())
    again = FakeClient()
    result = go(tmp_path, again)
    assert result["todo"] == 0 and again.calls == []
    assert db(tmp_path, "select count(*) from ops.pipeline_runs") == [(1,)]


def test_the_budget_stops_the_run_and_the_next_run_finishes_the_job(tmp_path):
    first = go(tmp_path, FakeClient(), budget=COST * 2 + 1)
    assert (first["status"], first["loaded"]) == ("partial", 2)
    assert "budget reached" in first["error"] and "2 partitions left" in first["error"]
    assert health.classify(first["error"], "") == "budget_reached"
    # newest year first: both cities of 2023 are done, 2022 is not
    assert db(tmp_path, "select year, count(*) from ops.history_loads group by year") == [(2023, 2)]
    second = go(tmp_path, FakeClient(), budget=COST * 2 + 1)
    assert (second["status"], second["loaded"]) == ("success", 2)
    assert lake.stats(tmp_path / "lake")["files"] == 4


def test_pacing_waits_between_calls_but_not_before_the_first(tmp_path):
    sleeps = []
    go(tmp_path, FakeClient(), sleeps=sleeps, pace=4.0)
    assert sleeps == [4.0, 4.0, 4.0]


def test_bad_data_is_quarantined_and_flagged_but_the_run_is_green(tmp_path):
    def spike(d):
        d["temperature_2m"][10] = 99.0
        return d
    result = go(tmp_path, FakeClient({1: spike}))
    assert (result["status"], result["data_status"], result["loaded"], result["rejected"]) == ("success", "bad", 3, 1)
    assert db(tmp_path, "select pipeline_status, data_status, failed_checks from ops.pipeline_runs") \
        == [("success", "bad", "temperature_range")]
    assert lake.stats(tmp_path / "lake")["files"] == 3                          # the bad year is NOT in the lake
    assert len(list((tmp_path / "lake" / "_quarantine").rglob("data.parquet"))) == 1
    bad = db(tmp_path, "select check_name, detail from ops.quality_checks where not passed")
    assert [n for n, _ in bad] == ["history:temperature_range"] and "1 of 4" in bad[0][1]
    # the next run tries the rejected year again
    again = go(tmp_path, FakeClient())
    assert (again["loaded"], again["data_status"]) == (1, "ok")


def test_one_failed_call_does_not_stop_the_others(tmp_path):
    result = go(tmp_path, FakeClient({2: hc.UpstreamError("HTTP 503: busy")}))
    assert (result["status"], result["loaded"], result["errors"]) == ("partial", 3, 1)
    assert "UpstreamError" in result["error"] and health.classify(result["error"], "") == "upstream_unavailable"
    assert db(tmp_path, "select status, count(*) from ops.history_loads group by status order by status") == [("error", 1), ("loaded", 3)]
    assert go(tmp_path, FakeClient())["loaded"] == 1                              # the retry picks up only the missing one


def test_five_errors_in_a_row_mean_the_source_is_down(tmp_path):
    client = FakeClient({i: hc.UpstreamError("ReadTimeout: timed out") for i in range(1, 20)})
    result = go(tmp_path, client, cities=10, years=(2023,))
    assert len(client.calls) == 5
    assert (result["status"], result["loaded"], result["errors"]) == ("failed", 0, 5)
    assert "looks down" in result["error"]
    assert health.classify(result["error"], "") == "upstream_unavailable"
    assert db(tmp_path, "select pipeline_status, data_status from ops.pipeline_runs") == [("failed", "not_checked")]


def test_a_rate_limit_stops_the_run_at_once(tmp_path):
    client = FakeClient({3: hc.RateLimited("HTTP 429: Daily API request limit exceeded.")})
    result = go(tmp_path, client)
    assert len(client.calls) == 3 and (result["status"], result["loaded"]) == ("partial", 2)
    assert health.classify(result["error"], "") == "rate_limited"
    assert result["error"].count("429") == 1                                       # the text is not repeated


def test_a_rate_limit_on_the_first_call_is_a_failed_run(tmp_path):
    result = go(tmp_path, FakeClient({1: hc.RateLimited("HTTP 429: Daily API request limit exceeded.")}))
    assert result["status"] == "failed"


def test_a_bug_is_recorded_not_lost(tmp_path):
    result = go(tmp_path, FakeClient({2: KeyError("boom")}))
    assert result["status"] == "partial" and "crashed: KeyError" in result["error"]
    assert db(tmp_path, "select pipeline_status from ops.pipeline_runs") == [("partial",)]


def test_dry_run_calls_nothing_and_writes_nothing(tmp_path):
    client = FakeClient()
    result = go(tmp_path, client, dry_run=True)
    assert result["status"] == "dry-run" and client.calls == []
    assert not (tmp_path / "db.duckdb").exists() and not (tmp_path / "lake").exists()


def test_the_script_starts_from_the_command_line(tmp_path):
    r = run_script("history_load.py", "--dry-run", "--cities", "2", "--start-year", "2023", "--end-year", "2023", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "2 partitions in scope" in r.stdout and "2 to load" in r.stdout


def test_the_newest_complete_year_waits_for_the_archive_delay():
    from datetime import date
    assert history_load.last_full_year(date(2026, 12, 28)) == 2025
    assert history_load.last_full_year(date(2027, 1, 3)) == 2025       # 2026 ends 31 Dec but ERA5 is ~5 days behind
    assert history_load.last_full_year(date(2027, 1, 8)) == 2026


def test_years_must_be_complete_years(tmp_path):
    with pytest.raises(SystemExit):
        history_load.main(["--start-year", "2015", "--end-year", "2999", "--dry-run"])
    with pytest.raises(SystemExit):
        history_load.main(["--start-year", "2020", "--end-year", "2019", "--dry-run"])
