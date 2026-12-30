"""Run the dbt model SQL on a small data set with known answers, without Athena.

dbt needs Athena to run for real. These tests do not. They fill in the two Jinja calls (source, ref) by hand,
translate the SQL from Trino (Athena's dialect) to DuckDB with sqlglot, and run it in memory.
They check the logic of the models and of the data tests. They do not check how Athena behaves.
"""
import re
from datetime import date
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


def render(path):
    """The models use only source() and ref(). Replace them with plain table names."""
    sql = Path(path).read_text()
    sql = re.sub(r"\{\{\s*source\(\s*'\w+'\s*,\s*'(\w+)'\s*\)\s*\}\}", r"\1", sql)
    sql = re.sub(r"\{\{\s*ref\(\s*'(\w+)'\s*\)\s*\}\}", r"\1", sql)
    assert "{{" not in sql and "{%" not in sql, f"{path} uses Jinja that this test does not know"
    return sql


def duck(path):
    return sqlglot.transpile(render(path), read="trino", write="duckdb")[0]


def build(tamper=""):
    con = duckdb.connect()
    con.execute(SOURCE)
    if tamper:
        con.execute(tamper)
    con.execute(f"create view stg_weather_hourly as {duck(DBT / 'models/staging/stg_weather_hourly.sql')}")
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


def test_staging_renames_the_columns_and_adds_the_date(con):
    assert columns(con, "stg_weather_hourly") == [
        "city", "ts", "obs_date", "year", "temperature_c", "humidity_pct", "precipitation_mm",
        "pressure_hpa", "cloud_cover_pct", "wind_kmh"]
    assert con.execute("select count(*) from stg_weather_hourly").fetchone() == (8760 + 8784 + 8760,)


def test_daily_summary_of_a_dry_day(con):
    row = con.execute("select * from daily_city_weather where city = 'pune' and obs_date = date '2023-01-01'").fetchone()
    assert dict(zip(columns(con, "daily_city_weather"), row)) == {
        "city": "pune", "obs_date": date(2023, 1, 1), "year": 2023, "hours": 24,
        "temp_min_c": 10.0, "temp_max_c": 33.0, "temp_avg_c": 21.5, "precipitation_mm": 0.0,
        "humidity_avg_pct": 50.0, "pressure_avg_hpa": 1000.0, "cloud_cover_avg_pct": 20.0,
        "wind_avg_kmh": 16.5, "wind_max_kmh": 28.0}


def test_daily_rain_adds_up_on_a_wet_day(con):
    (rain,) = con.execute("select precipitation_mm from daily_city_weather "
                          "where city = 'pune' and obs_date = date '2023-01-10'").fetchone()
    assert rain == pytest.approx(2.4)


def test_one_row_per_city_and_day(con):
    assert con.execute("select count(*), count(distinct (city, obs_date)) from daily_city_weather").fetchone() == (731 + 365, 731 + 365)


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


@pytest.mark.parametrize("name", ["assert_no_duplicate_city_hours", "assert_24_hours_per_day",
                                  "assert_full_years", "assert_daily_temperatures_in_order"])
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


def test_the_documented_source_columns_are_the_columns_of_the_athena_table():
    doc = yaml.safe_load((DBT / "models/staging/_sources.yml").read_text())
    table = doc["sources"][0]["tables"][0]
    assert {c["name"] for c in table["columns"]} == {n for n, _ in terraform_columns()} | {"city", "year"}
    assert (doc["sources"][0]["schema"], table["name"]) == ("mandimind", "weather_curated")
