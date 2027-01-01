"""Run the dbt model SQL on a small data set with known answers, without Athena.

dbt needs Athena to run for real. These tests do not. They fill in the two Jinja calls (source, ref) by hand,
translate the SQL from Trino (Athena's dialect) to DuckDB with sqlglot, and run it in memory.
They check the logic of the models and of the data tests. They do not check how Athena behaves.
"""
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
import yaml

sqlglot = pytest.importorskip("sqlglot")

from test_athena_schema import terraform_columns  # noqa: E402

DBT = Path(__file__).resolve().parent.parent / "dbt"

# pune: 10 + hour of day degrees, and 0.1 mm of rain in every hour of each day whose day number ends in 0.
# barmer: 41 degrees all year, no rain. pune has 2023 and 2024 (a leap year), barmer has 2023.
SOURCE = """
create table weather_curated as
with hours as (
    select unnest(generate_series(timestamp '2023-01-01', timestamp '2023-12-31 23:00:00', interval 1 hour)) as ts, 'pune' as city
    union all
    select unnest(generate_series(timestamp '2024-01-01', timestamp '2024-12-31 23:00:00', interval 1 hour)), 'pune'
    union all
    select unnest(generate_series(timestamp '2023-01-01', timestamp '2023-12-31 23:00:00', interval 1 hour)), 'barmer'
)
select city, ts,
       (case when city = 'pune' then 10 + hour(ts) else 41 end)::double                       as temperature_2m,
       50::double                                                                             as relative_humidity_2m,
       (case when city = 'pune' and dayofyear(ts) % 10 = 0 then 0.1 else 0 end)::double       as precipitation,
       1000::double                                                                           as surface_pressure,
       20::double                                                                             as cloud_cover,
       (case when city = 'pune' then 5 + hour(ts) else 12 end)::double                        as wind_speed_10m,
       year(ts)                                                                               as year
from hours
"""


# The recent layer (the Lambda top-up). Two kinds of days:
# - OLD_DAYS are fixed days in 2024. The history has 2024 for pune but not for barmer, so pune's rows must be
#   dropped (history wins) and barmer's rows must be used.
# - fresh days are counted back from today: by default 9, 8 and 7 days old, like a healthy run.
# Each hour of every day: temperature 20 + hour of day, wind 3 + hour, the rest constant. obs_date is text, like the folder name.
OLD_DAYS = [date(2024, 7, 1), date(2024, 7, 2)]
CITIES = ["pune", "barmer"]


def fresh_days(offsets=(9, 8, 7)):
    return [date.today() - timedelta(days=n) for n in offsets]


def recent_source(days):
    parts = [f"select unnest(generate_series(timestamp '{d} 00:00:00', timestamp '{d} 23:00:00', interval 1 hour)) as ts, "
             f"'{c}' as city" for d in days for c in CITIES]
    return ("create table weather_recent as with hours as (" + " union all ".join(parts) + ") "
            "select ts, (20 + hour(ts))::double as temperature_2m, 55::double as relative_humidity_2m, "
            "0::double as precipitation, 990::double as surface_pressure, 30::double as cloud_cover, "
            "(3 + hour(ts))::double as wind_speed_10m, city, strftime(cast(ts as date), '%Y-%m-%d') as obs_date from hours")


def render(path):
    """The models use only source() and ref(). Replace them with plain table names."""
    sql = Path(path).read_text()
    sql = re.sub(r"\{\{\s*source\(\s*'\w+'\s*,\s*'(\w+)'\s*\)\s*\}\}", r"\1", sql)
    sql = re.sub(r"\{\{\s*ref\(\s*'(\w+)'\s*\)\s*\}\}", r"\1", sql)
    sql = re.sub(r"\{\{\s*config\([^)]*\)\s*\}\}", "", sql)          # a test may set its severity: dbt reads that, not the SQL
    assert "{{" not in sql and "{%" not in sql, f"{path} uses Jinja that this test does not know"
    return sql


def duck(path):
    return sqlglot.transpile(render(path), read="trino", write="duckdb")[0]


def build(tamper="", offsets=(9, 8, 7)):
    con = duckdb.connect()
    con.execute(SOURCE)
    con.execute(recent_source(OLD_DAYS + fresh_days(offsets)))
    if tamper:
        con.execute(tamper)
    for view in ("stg_weather_history", "stg_weather_recent", "stg_weather_hourly"):
        con.execute(f"create view {view} as {duck(DBT / f'models/staging/{view}.sql')}")
    con.execute(f"create table daily_city_weather as {duck(DBT / 'models/marts/daily_city_weather.sql')}")
    con.execute(f"create table city_year_climate as {duck(DBT / 'models/marts/city_year_climate.sql')}")
    return con


def failures(con, name):
    return con.execute(duck(DBT / "tests" / f"{name}.sql")).fetchall()


def columns(con, table):
    return [c[0] for c in con.execute(f"select * from {table} limit 0").description]


@pytest.fixture(scope="module")
def con():
    return build()


STAGING_COLUMNS = ["city", "ts", "obs_date", "year", "temperature_c", "humidity_pct", "precipitation_mm",
                   "pressure_hpa", "cloud_cover_pct", "wind_kmh", "data_source"]
HISTORY_ROWS = 8760 + 8784 + 8760          # pune 2023, pune 2024, barmer 2023
RECENT_KEPT = 48 + 144                     # barmer's 2 old days, and 3 fresh days for 2 cities. Pune's old days are dropped.


def test_staging_renames_the_columns_and_adds_the_date_and_the_source(con):
    for view in ("stg_weather_history", "stg_weather_recent", "stg_weather_hourly"):
        assert columns(con, view) == STAGING_COLUMNS, view
    assert con.execute("select count(*) from stg_weather_history").fetchone() == (HISTORY_ROWS,)


def test_daily_summary_of_a_dry_day(con):
    row = con.execute("select * from daily_city_weather where city = 'pune' and obs_date = date '2023-01-01'").fetchone()
    assert dict(zip(columns(con, "daily_city_weather"), row)) == {
        "city": "pune", "obs_date": date(2023, 1, 1), "year": 2023, "hours": 24,
        "temp_min_c": 10.0, "temp_max_c": 33.0, "temp_avg_c": 21.5, "precipitation_mm": 0.0,
        "humidity_avg_pct": 50.0, "pressure_avg_hpa": 1000.0, "cloud_cover_avg_pct": 20.0,
        "wind_avg_kmh": 16.5, "wind_max_kmh": 28.0, "data_source": "history"}


def test_daily_rain_adds_up_on_a_wet_day(con):
    (rain,) = con.execute("select precipitation_mm from daily_city_weather "
                          "where city = 'pune' and obs_date = date '2023-01-10'").fetchone()
    assert rain == pytest.approx(2.4)


def test_one_row_per_city_and_day(con):
    days = 731 + 365 + 2 + 6        # history days, barmer's 2 old recent days, 3 fresh days for 2 cities
    assert con.execute("select count(*), count(distinct (city, obs_date)) from daily_city_weather").fetchone() == (days, days)


def test_yearly_climate_of_a_mild_wet_city(con):
    row = con.execute("select * from city_year_climate where city = 'pune' and year = 2023").fetchone()
    assert dict(zip(columns(con, "city_year_climate"), row)) == {
        "city": "pune", "year": 2023, "days": 365, "temp_avg_c": 21.5, "hottest_temp_c": 33.0,
        "coldest_temp_c": 10.0, "precipitation_mm": pytest.approx(86.4), "wet_days": 36, "hot_days_40c": 0}


def test_a_leap_year_has_366_days(con):
    assert con.execute("select days from city_year_climate where city = 'pune' and year = 2024").fetchone() == (366,)


def test_yearly_climate_of_a_hot_dry_city(con):
    row = con.execute("select days, temp_avg_c, hottest_temp_c, precipitation_mm, wet_days, hot_days_40c "
                      "from city_year_climate where city = 'barmer'").fetchone()
    assert row == (365, 41.0, 41.0, 0.0, 0, 365)


ALL_TESTS = ["assert_no_duplicate_city_hours", "assert_24_hours_per_day", "assert_full_years",
             "assert_daily_temperatures_in_order", "assert_recent_data_is_fresh",
             "assert_recent_folder_matches_timestamps", "assert_recent_days_have_all_cities"]


@pytest.mark.parametrize("name", ALL_TESTS)
def test_good_data_passes_every_data_test(con, name):
    assert failures(con, name) == []


def test_a_missing_hour_fails_the_24_hours_test():
    con = build("delete from weather_curated where city = 'pune' and ts = timestamp '2023-03-05 03:00:00'")
    assert failures(con, "assert_24_hours_per_day") == [("pune", date(2023, 3, 5), 23)]


def test_a_file_that_is_in_the_lake_twice_fails_the_duplicate_test():
    con = build("insert into weather_curated select * from weather_curated "
                "where city = 'barmer' and ts < timestamp '2023-01-01 03:00:00'")
    rows = failures(con, "assert_no_duplicate_city_hours")
    assert sorted((city, copies) for city, _ts, copies in rows) == [("barmer", 2)] * 3


def test_a_half_year_fails_the_full_years_test():
    con = build("delete from weather_curated where city = 'barmer' and ts >= timestamp '2023-07-01'")
    assert failures(con, "assert_full_years") == [("barmer", 2023, 181)]


def test_a_minimum_above_the_maximum_fails_the_temperature_order_test():
    con = build()
    con.execute("update daily_city_weather set temp_max_c = 0 where city = 'barmer' and obs_date = date '2023-02-01'")
    assert [r[:2] for r in failures(con, "assert_daily_temperatures_in_order")] == [("barmer", date(2023, 2, 1))]


def test_the_documented_model_columns_exist(con):
    doc = yaml.safe_load((DBT / "models/marts/_marts.yml").read_text())
    for model in doc["models"]:
        wanted = {c["name"] for c in model.get("columns", [])}
        assert wanted <= set(columns(con, model["name"])), model["name"]


def test_the_documented_source_columns_are_the_columns_of_the_athena_tables():
    doc = yaml.safe_load((DBT / "models/staging/_sources.yml").read_text())
    source = doc["sources"][0]
    tables = {t["name"]: {c["name"] for c in t["columns"]} for t in source["tables"]}
    base = {n for n, _ in terraform_columns()} | {"city"}
    assert tables == {"weather_curated": base | {"year"}, "weather_recent": base | {"obs_date"}}
    assert source["schema"] == "mandimind"


def test_the_source_tables_of_the_test_data_have_the_same_columns_as_the_documented_ones(con):
    """The synthetic tables must look like the Athena tables, or these tests would prove little."""
    doc = yaml.safe_load((DBT / "models/staging/_sources.yml").read_text())
    for table in doc["sources"][0]["tables"]:
        assert set(columns(con, table["name"])) == {c["name"] for c in table["columns"]}, table["name"]


# ---- the recent layer ----
def test_staging_has_history_rows_and_the_recent_rows_that_are_not_in_the_history(con):
    counts = dict(con.execute("select data_source, count(*) from stg_weather_hourly group by data_source").fetchall())
    assert counts == {"history": HISTORY_ROWS, "recent": RECENT_KEPT}


def test_history_wins_when_both_layers_have_the_same_city_and_year(con):
    assert con.execute("select count(*) from stg_weather_recent where city = 'pune' and year = 2024").fetchone() == (48,)
    assert con.execute("select count(*) from stg_weather_hourly "
                       "where city = 'pune' and year = 2024 and data_source = 'recent'").fetchone() == (0,)


def test_recent_rows_are_used_for_a_city_and_year_that_the_history_does_not_have(con):
    assert con.execute("select count(*) from stg_weather_hourly "
                       "where city = 'barmer' and year = 2024 and data_source = 'recent'").fetchone() == (48,)


def test_no_hour_appears_twice_in_the_combined_view(con):
    assert con.execute("select count(*) - count(distinct (city, ts)) from stg_weather_hourly").fetchone() == (0,)


def test_the_recent_layer_reads_the_day_from_the_folder_name_as_a_date(con):
    assert con.execute("select typeof(obs_date), typeof(year) from stg_weather_recent limit 1").fetchone() == ("DATE", "INTEGER")


def test_the_daily_table_says_where_each_day_comes_from(con):
    counts = dict(con.execute("select data_source, count(*) from daily_city_weather group by data_source").fetchall())
    assert counts == {"history": 731 + 365, "recent": 2 + 6}


def test_a_recent_day_is_summed_like_any_other_day(con):
    day = fresh_days()[0]
    row = con.execute("select hours, temp_min_c, temp_max_c, temp_avg_c, precipitation_mm, humidity_avg_pct, "
                      "pressure_avg_hpa, cloud_cover_avg_pct, wind_avg_kmh, wind_max_kmh, data_source "
                      "from daily_city_weather where city = 'pune' and obs_date = ?", [day]).fetchone()
    assert row == (24, 20.0, 43.0, 31.5, 0.0, 55.0, 990.0, 30.0, 14.5, 26.0, "recent")


def test_the_yearly_table_leaves_out_the_recent_days(con):
    rows = con.execute("select city, year, days from city_year_climate order by city, year").fetchall()
    assert rows == [("barmer", 2023, 365), ("pune", 2023, 365), ("pune", 2024, 366)]


def test_a_day_file_in_two_folders_fails_the_duplicate_test():
    day = fresh_days()[0]
    con = build(f"insert into weather_recent select * from weather_recent "
                f"where city = 'pune' and ts < timestamp '{day} 02:00:00' and ts >= timestamp '{day} 00:00:00'")
    rows = failures(con, "assert_no_duplicate_city_hours")
    assert sorted((city, copies) for city, _ts, copies in rows) == [("pune", 2)] * 2


def test_the_freshness_test_passes_on_a_healthy_newest_day_and_at_the_limit():
    assert failures(build(offsets=(7,)), "assert_recent_data_is_fresh") == []
    assert failures(build(offsets=(9,)), "assert_recent_data_is_fresh") == []          # 9 days old: one missed run is allowed


def test_a_newest_day_that_is_10_days_old_fails_the_freshness_test():
    day = fresh_days((10,))[0]
    assert failures(build(offsets=(10,)), "assert_recent_data_is_fresh") == [(day,)]


def test_a_newest_day_that_is_months_old_fails_the_freshness_test():
    today = date.today().isoformat()
    con = build(f"delete from weather_recent where ts >= timestamp '{today}' - interval 20 day")
    assert failures(con, "assert_recent_data_is_fresh") == [(OLD_DAYS[-1],)]


def test_no_recent_days_at_all_fails_the_freshness_test():
    assert failures(build("delete from weather_recent"), "assert_recent_data_is_fresh") == [(None,)]


def test_a_row_in_the_wrong_folder_fails_the_folder_test():
    day = fresh_days()[0]
    con = build(f"update weather_recent set obs_date = '2020-01-01' where city = 'pune' and ts = timestamp '{day} 05:00:00'")
    assert failures(con, "assert_recent_folder_matches_timestamps") == [("pune", datetime(day.year, day.month, day.day, 5), date(2020, 1, 1))]


def test_a_city_missing_on_a_recent_day_is_reported_by_the_all_cities_test():
    day = fresh_days()[1]
    con = build(f"delete from weather_recent where city = 'barmer' and cast(ts as date) = date '{day}'")
    assert failures(con, "assert_recent_days_have_all_cities") == [(day, 1, 2)]


def test_only_the_all_cities_test_is_a_warning_and_all_others_fail_the_build():
    for path in sorted((DBT / "tests").glob("*.sql")):
        is_warning = "severity='warn'" in path.read_text().replace(" ", "").replace('"', "'")
        assert is_warning == (path.stem == "assert_recent_days_have_all_cities"), path.name


def test_every_singular_test_is_in_the_list_of_tests_that_run_here():
    assert sorted(p.stem for p in (DBT / "tests").glob("*.sql")) == sorted(ALL_TESTS)
