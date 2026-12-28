"""The Parquet lake: Hive folders, atomic files, the quarantine, and the stats."""
import duckdb

import lake
from fakes import good_year


def test_a_partition_is_written_to_a_hive_folder(tmp_path):
    assert not lake.partition_exists(tmp_path, 2023, "pune")
    path = lake.write_partition(tmp_path, 2023, "pune", good_year(2023))
    assert path == tmp_path / "weather_hourly" / "year=2023" / "city=pune" / "data.parquet"
    assert lake.partition_exists(tmp_path, 2023, "pune")
    assert list(path.parent.glob("*.tmp")) == []


def test_readers_get_year_and_city_from_the_path_not_from_the_file(tmp_path):
    lake.write_partition(tmp_path, 2023, "pune", good_year(2023))
    lake.write_partition(tmp_path, 2022, "leh", good_year(2022))
    con = duckdb.connect()
    inside = [r[0] for r in con.execute(
        "select column_name from (describe select * from read_parquet(?, hive_partitioning = false))",
        [lake.glob(tmp_path)]).fetchall()]
    assert inside == ["ts", "temperature_2m", "relative_humidity_2m", "precipitation",
                      "surface_pressure", "cloud_cover", "wind_speed_10m"]
    got = con.execute("select year, city, count(*) from read_parquet(?, hive_partitioning = true) "
                      "group by all order by year", [lake.glob(tmp_path)]).fetchall()
    assert got == [(2022, "leh", 8760), (2023, "pune", 8760)]


def test_filtering_on_the_partition_reads_only_that_folder(tmp_path):
    lake.write_partition(tmp_path, 2023, "pune", good_year(2023))
    lake.write_partition(tmp_path, 2022, "leh", good_year(2022))
    con = duckdb.connect()
    n = con.execute("select count(*) from read_parquet(?, hive_partitioning = true) where year = 2023 and city = 'pune'",
                    [lake.glob(tmp_path)]).fetchone()[0]
    assert n == 8760


def test_values_survive_the_round_trip(tmp_path):
    data = good_year(2023)
    data["precipitation"][7] = 3.5
    data["temperature_2m"][8] = None
    path = lake.write_partition(tmp_path, 2023, "pune", data)
    con = duckdb.connect()
    ts, rain = con.execute("select ts::varchar, precipitation from read_parquet(?) order by ts limit 1 offset 7", [path.as_posix()]).fetchone()
    assert (ts, rain) == ("2023-01-01 07:00:00", 3.5)
    assert con.execute("select count(*) from read_parquet(?) where temperature_2m is null", [path.as_posix()]).fetchone()[0] == 1


def test_quarantine_is_a_separate_place_and_does_not_count_as_loaded(tmp_path):
    path = lake.write_partition(tmp_path, 2023, "pune", good_year(2023), quarantine=True)
    assert "_quarantine" in path.parts
    assert not lake.partition_exists(tmp_path, 2023, "pune")
    assert lake.stats(tmp_path)["files"] == 0


def test_stats(tmp_path):
    assert lake.stats(tmp_path)["files"] == 0
    lake.write_partition(tmp_path, 2023, "pune", good_year(2023))
    lake.write_partition(tmp_path, 2022, "leh", good_year(2022))
    s = lake.stats(tmp_path)
    assert (s["files"], s["rows"], s["cities"], s["years"]) == (2, 17520, 2, [2022, 2023])
    assert s["size_mb"] > 0
