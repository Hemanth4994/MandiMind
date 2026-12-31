"""The daily top-up: which days it loads, what it writes, and that a bad run writes NOTHING."""
import json
from datetime import date

import duckdb
import pytest

import history_client as hc
import topup
from cities import city_list
from fakes import FakeRangeClient
from test_athena_schema import file_columns, terraform_columns

TODAY = date(2026, 12, 30)              # window: 2026-12-10 to 2026-12-23 (14 days, ends 7 days back)
CITIES = city_list(3)


def run(tmp_path, client=None, cities=CITIES, today=TODAY, **kw):
    client = client or FakeRangeClient()
    sink = topup.LocalSink(tmp_path / "lake_recent")
    summary = topup.run(client, sink, cities, today=today, pace=0, sleep=lambda s: None, out=lambda s: None, **kw)
    return client, sink, summary


def files(tmp_path):
    return sorted((tmp_path / "lake_recent").rglob("*")) if (tmp_path / "lake_recent").exists() else []


def day_files(tmp_path):
    return sorted((tmp_path / "lake_recent").glob("weather_hourly/obs_date=*/data.parquet"))


def read(path):
    con = duckdb.connect()
    try:
        return con.execute("select * from read_parquet(?, hive_partitioning = false)", [path.as_posix()]).fetchall()
    finally:
        con.close()


# ---- the window ----
def test_the_window_is_14_days_and_ends_7_days_before_today():
    assert topup.window(TODAY) == (date(2026, 12, 10), date(2026, 12, 23))


def test_the_window_can_cross_a_year_end():
    assert topup.window(date(2027, 1, 10)) == (date(2026, 12, 21), date(2027, 1, 3))


def test_the_window_can_cross_a_leap_day():
    assert topup.window(date(2028, 3, 8)) == (date(2028, 2, 17), date(2028, 3, 1))     # 02-29 is inside


# ---- what a good run writes ----
def test_one_api_call_per_city_for_the_whole_window(tmp_path):
    client, _, _ = run(tmp_path)
    assert len(client.calls) == len(CITIES)
    assert {(a, b) for _, _, a, b in client.calls} == {("2026-12-10", "2026-12-23")}


def test_one_file_per_day_with_all_cities(tmp_path):
    _, _, summary = run(tmp_path)
    names = [p.parent.name for p in day_files(tmp_path)]
    assert names == [f"obs_date=2026-12-{d:02d}" for d in range(10, 24)]
    assert all(len(read(p)) == len(CITIES) * 24 for p in day_files(tmp_path))
    assert summary["files"] == 14 and summary["rows"] == 14 * len(CITIES) * 24 and summary["cities"] == 3


def test_a_day_file_holds_only_its_own_day_sorted_by_city_and_time(tmp_path):
    run(tmp_path)
    rows = read(tmp_path / "lake_recent/weather_hourly/obs_date=2026-12-15/data.parquet")
    assert all(r[0].date() == date(2026, 12, 15) for r in rows)
    keys = [(r[-1], r[0]) for r in rows]
    assert keys == sorted(keys)
    assert {r[-1] for r in rows} == {c["slug"] for c in CITIES}


def test_the_recent_files_have_the_same_columns_as_the_athena_tables(tmp_path):
    run(tmp_path)
    expected = terraform_columns() + [("city", "string")]
    assert file_columns(day_files(tmp_path)[0]) == expected


def test_values_are_kept_exactly(tmp_path):
    def mark(d):
        i = d["time"].index("2026-12-15T07:00")
        d["temperature_2m"][i] = 31.25
        d["precipitation"][i] = 4.5
        return d
    run(tmp_path, FakeRangeClient({2: mark}))                      # the 2nd city
    rows = read(tmp_path / "lake_recent/weather_hourly/obs_date=2026-12-15/data.parquet")
    hit = [r for r in rows if r[0].hour == 7 and r[-1] == CITIES[1]["slug"]][0]
    assert hit[1] == 31.25 and hit[3] == 4.5


def test_no_temporary_file_is_left_behind(tmp_path):
    run(tmp_path)
    assert not [p for p in files(tmp_path) if p.name.endswith(".tmp")]


def test_the_runs_waits_between_calls_but_not_before_the_first(tmp_path):
    sleeps = []
    topup.run(FakeRangeClient(), topup.LocalSink(tmp_path / "x"), CITIES, today=TODAY, pace=1.5,
              sleep=sleeps.append, out=lambda s: None)
    assert sleeps == [1.5, 1.5]


# ---- a rerun and a new day ----
def test_a_rerun_gives_the_same_files(tmp_path):
    run(tmp_path)
    first = {p: read(p) for p in day_files(tmp_path)}
    run(tmp_path)
    assert {p: read(p) for p in day_files(tmp_path)} == first


def test_a_new_day_adds_one_file_and_refreshes_the_days_still_in_the_window(tmp_path):
    run(tmp_path)

    def warmer(d):
        d["temperature_2m"] = [t + 1.0 for t in d["temperature_2m"]]
        return d
    run(tmp_path, FakeRangeClient({i: warmer for i in (1, 2, 3)}), today=date(2026, 12, 31))
    assert len(day_files(tmp_path)) == 15                                  # 12-10 stays, 12-24 is new
    old = read(tmp_path / "lake_recent/weather_hourly/obs_date=2026-12-10/data.parquet")
    new = read(tmp_path / "lake_recent/weather_hourly/obs_date=2026-12-20/data.parquet")
    # 12-10 left the window: untouched. 12-20 is still in it: refreshed with the new (warmer) values.
    assert max(r[1] for r in old) < 31 and min(r[1] for r in new) > 20 and max(r[1] for r in new) > 30


# ---- all or nothing ----
def test_an_upstream_error_for_one_city_writes_nothing(tmp_path):
    with pytest.raises(topup.TopUpFailed, match="nothing written"):
        run(tmp_path, FakeRangeClient({2: hc.UpstreamError("HTTP 503: busy")}))
    assert files(tmp_path) == []


def test_a_rate_limit_stops_at_once_and_writes_nothing(tmp_path):
    client = FakeRangeClient({2: hc.RateLimited("HTTP 429: Daily API request limit exceeded")})
    with pytest.raises(topup.TopUpFailed, match="rate limited after 1 of 3"):
        run(tmp_path, client)
    assert len(client.calls) == 2 and files(tmp_path) == []


def test_five_errors_in_a_row_stop_the_run(tmp_path):
    many = city_list(20)
    client = FakeRangeClient({i: hc.UpstreamError("down") for i in range(1, 6)})
    with pytest.raises(topup.TopUpFailed, match="5 errors in a row"):
        run(tmp_path, client, cities=many)
    assert len(client.calls) == 5 and files(tmp_path) == []


def test_errors_that_are_not_in_a_row_are_all_reported(tmp_path):
    many = city_list(6)
    client = FakeRangeClient({2: hc.UpstreamError("a"), 4: hc.BadResponse("b")})
    with pytest.raises(topup.TopUpFailed, match="2 of 6 cities") as e:
        run(tmp_path, client, cities=many)
    assert len(client.calls) == 6 and many[1]["slug"] in str(e.value) and many[3]["slug"] in str(e.value)
    assert files(tmp_path) == []


def test_a_null_value_in_one_city_writes_nothing(tmp_path):
    def null(d):
        d["temperature_2m"][5] = None
        return d
    with pytest.raises(topup.TopUpFailed, match="no_nulls"):
        run(tmp_path, FakeRangeClient({3: null}))
    assert files(tmp_path) == []


def test_missing_newest_day_writes_nothing(tmp_path):
    """If the API has not got the newest day yet it may return fewer hours. That must not become a short file."""
    def short(d):
        for k in ["time", "temperature_2m", "relative_humidity_2m", "precipitation",
                  "surface_pressure", "cloud_cover", "wind_speed_10m"]:
            d[k] = d[k][:-24]
        return d
    with pytest.raises(topup.TopUpFailed, match="row_count"):
        run(tmp_path, FakeRangeClient({1: short}))
    assert files(tmp_path) == []


def test_a_failed_run_does_not_damage_files_from_an_earlier_good_run(tmp_path):
    run(tmp_path)
    before = {p: read(p) for p in day_files(tmp_path)}
    with pytest.raises(topup.TopUpFailed):
        run(tmp_path, FakeRangeClient({1: hc.UpstreamError("x")}), today=date(2026, 12, 31))
    assert {p: read(p) for p in day_files(tmp_path)} == before


def test_an_operator_can_leave_out_a_broken_city(tmp_path):
    client, _, summary = run(tmp_path, FakeRangeClient({}), exclude=[CITIES[1]["slug"]])
    assert len(client.calls) == 2 and summary["cities"] == 2
    rows = read(day_files(tmp_path)[0])
    assert {r[-1] for r in rows} == {CITIES[0]["slug"], CITIES[2]["slug"]}


# ---- the Lambda handler ----
class FakeS3:
    """Remembers what was uploaded. It reads the file at once: the run deletes its temporary folder later."""
    def __init__(self):
        self.objects = {}

    def upload_file(self, path, bucket, key):
        with open(path, "rb") as f:
            self.objects[(bucket, key)] = f.read()


@pytest.fixture
def lambda_env(monkeypatch):
    monkeypatch.setenv("LAKE_BUCKET", "test-bucket")
    monkeypatch.setenv("PACE_SECONDS", "0")
    monkeypatch.delenv("EXCLUDE_CITIES", raising=False)
    client = FakeRangeClient()
    monkeypatch.setattr(topup.hc, "ArchiveClient", lambda: client)
    return client


def test_the_handler_uploads_14_files_under_lake_recent(lambda_env):
    s3 = FakeS3()
    summary = topup.handler({"today": "2026-12-30"}, None, _s3=s3)
    keys = sorted(k for _, k in s3.objects)
    assert {b for b, _ in s3.objects} == {"test-bucket"}
    assert keys[0] == "lake_recent/weather_hourly/obs_date=2026-12-10/data.parquet"
    assert keys[-1] == "lake_recent/weather_hourly/obs_date=2026-12-23/data.parquet"
    assert len(keys) == 14 and summary["files"] == 14
    assert summary["cities"] == len(city_list()) == len(lambda_env.calls)        # one call per city, all cities


def test_the_handler_leaves_out_the_cities_in_exclude_cities(lambda_env, monkeypatch):
    monkeypatch.setenv("EXCLUDE_CITIES", "pune, jaipur")
    summary = topup.handler({"today": "2026-12-30"}, None, _s3=FakeS3())
    assert summary["cities"] == len(city_list()) - 2


def test_the_handler_raises_on_a_bad_run_and_uploads_nothing(lambda_env):
    lambda_env.plan = {7: hc.UpstreamError("HTTP 500")}
    s3 = FakeS3()
    with pytest.raises(topup.TopUpFailed):                  # a raised error is what makes the Lambda call fail, and the alarm fire
        topup.handler({"today": "2026-12-30"}, None, _s3=s3)
    assert s3.objects == {}


def test_the_handler_needs_the_bucket_name(lambda_env, monkeypatch):
    monkeypatch.delenv("LAKE_BUCKET")
    with pytest.raises(KeyError):
        topup.handler({}, None, _s3=FakeS3())


# ---- the command line ----
def test_dry_run_calls_nothing_and_shows_the_window(monkeypatch, capsys):
    def boom():
        raise AssertionError("a dry run must not make an API client")
    monkeypatch.setattr(topup.hc, "ArchiveClient", boom)
    assert topup.main(["--dry-run", "--today", "2026-12-30", "--cities", "5"]) == 0
    out = capsys.readouterr().out
    assert "2026-12-10 to 2026-12-23" in out and "5 cities" in out and "5 API calls" in out


def test_the_command_line_writes_a_folder_and_returns_0(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(topup.hc, "ArchiveClient", lambda: FakeRangeClient())
    code = topup.main(["--today", "2026-12-30", "--cities", "2", "--pace", "0", "--lake-recent", str(tmp_path / "out")])
    assert code == 0 and len(list((tmp_path / "out").glob("weather_hourly/obs_date=*/data.parquet"))) == 14
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert json.loads(last)["status"] == "ok"


def test_the_command_line_returns_1_and_says_why_when_the_run_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(topup.hc, "ArchiveClient", lambda: FakeRangeClient({1: hc.UpstreamError("down")}))
    code = topup.main(["--today", "2026-12-30", "--cities", "2", "--pace", "0", "--lake-recent", str(tmp_path / "out")])
    assert code == 1 and "FAILED" in capsys.readouterr().out and not (tmp_path / "out").exists()
