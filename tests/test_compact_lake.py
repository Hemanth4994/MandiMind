"""The Spark compaction job on a small lake. Needs PySpark and Java: skipped where they are not installed."""
import shutil

import duckdb
import pytest

pytest.importorskip("pyspark")
if shutil.which("java") is None:
    pytest.skip("Java is not installed", allow_module_level=True)

import compact_lake                      # noqa: E402  (imports pyspark, so it comes after the skip checks)
import lake                              # noqa: E402
from fakes import good_year              # noqa: E402


@pytest.fixture(scope="module")
def spark():
    s = compact_lake.build_session(driver_memory="1g", shuffle_partitions=4)
    s.sparkContext.setLogLevel("ERROR")
    yield s
    s.stop()


def raw_lake(folder, years=(2022, 2023), cities=("leh", "pune", "surat")):
    for y in years:
        for c in cities:
            d = good_year(y)
            d["temperature_2m"] = [t + len(c) for t in d["temperature_2m"]]       # make the cities differ
            lake.write_partition(folder, y, c, d)
    return folder


def test_many_small_files_become_one_file_per_year(spark, tmp_path):
    src, dst = raw_lake(tmp_path / "raw"), tmp_path / "curated"
    report = compact_lake.compact(spark, str(src), str(dst))
    assert (report["files_before"], report["files_after"]) == (6, 2)
    assert report["rows"] == 6 * 8760 and report["city_years"] == 6
    files = sorted(p.parent.name for p in (dst / "weather_hourly").rglob("*.parquet"))
    assert files == ["year=2022", "year=2023"]
    assert (dst / "_compaction_report.json").exists()


def test_rows_inside_a_file_are_sorted_by_city_and_time(spark, tmp_path):
    src, dst = raw_lake(tmp_path / "raw"), tmp_path / "curated"
    compact_lake.compact(spark, str(src), str(dst))
    f = next((dst / "weather_hourly" / "year=2023").glob("*.parquet"))
    con = duckdb.connect()
    rows = con.execute("select city, ts from read_parquet(?)", [f.as_posix()]).fetchall()
    assert len(rows) == 3 * 8760 and rows == sorted(rows)
    assert [r[0] for r in rows[::8760]] == ["leh", "pune", "surat"]


def test_other_engines_read_the_curated_lake(spark, tmp_path):
    src, dst = raw_lake(tmp_path / "raw"), tmp_path / "curated"
    compact_lake.compact(spark, str(src), str(dst))
    con = duckdb.connect()
    got = con.execute("select year, count(*), count(distinct city), min(ts)::varchar from "
                      "read_parquet(?, hive_partitioning = true) group by year order by year",
                      [(dst / "weather_hourly" / "*" / "*.parquet").as_posix()]).fetchall()
    assert got == [(2022, 3 * 8760, 3, "2022-01-01 00:00:00"), (2023, 3 * 8760, 3, "2023-01-01 00:00:00")]


def test_no_stray_files_are_left_next_to_the_data(spark, tmp_path):
    src, dst = raw_lake(tmp_path / "raw"), tmp_path / "curated"
    compact_lake.compact(spark, str(src), str(dst))
    names = {p.name for p in dst.rglob("*") if p.is_file()}
    assert not [n for n in names if n.endswith(".crc") or n == "_SUCCESS"]


def test_running_again_gives_the_same_result_and_new_data_is_picked_up(spark, tmp_path):
    src, dst = raw_lake(tmp_path / "raw"), tmp_path / "curated"
    first = compact_lake.compact(spark, str(src), str(dst))
    again = compact_lake.compact(spark, str(src), str(dst))
    assert (again["files_after"], again["rows"]) == (first["files_after"], first["rows"])
    lake.write_partition(src, 2022, "mumbai", good_year(2022))                    # one more city-year arrives
    third = compact_lake.compact(spark, str(src), str(dst))
    assert (third["files_after"], third["rows"], third["city_years"]) == (2, 7 * 8760, 7)


def test_an_empty_lake_is_an_error(spark, tmp_path):
    with pytest.raises(SystemExit, match="no Parquet files"):
        compact_lake.compact(spark, str(tmp_path / "nothing"), str(tmp_path / "out"))


def test_the_self_check_notices_changed_data():
    a = {"rows": 10, "city_years": 2, "temperature_sum": 100.0, "precipitation_sum": 5.0}
    assert compact_lake.same(a, dict(a, temperature_sum=100.0 + 1e-12))
    assert not compact_lake.same(a, dict(a, rows=9))
    assert not compact_lake.same(a, dict(a, temperature_sum=100.5))
