"""The Athena table definitions (infra/athena.tf) must match the Parquet files the pipeline really writes.

If a column is added to the loader but not to Terraform, Athena would silently not show it.
If a type differs, Athena fails at query time. These tests catch both without any AWS call.
"""
import re
import shutil
from pathlib import Path

import duckdb
import pytest

import lake
from fakes import good_year
from history_client import VARIABLES

TF = (Path(__file__).resolve().parent.parent / "infra" / "athena.tf").read_text()
GLUE_TYPE = {"DOUBLE": "double", "TIMESTAMP": "timestamp", "VARCHAR": "string"}


def terraform_columns():
    block = TF[TF.index("weather_columns = ["):TF.index("]\n", TF.index("weather_columns = ["))]
    return re.findall(r'\{\s*name\s*=\s*"([^"]+)"\s*,\s*type\s*=\s*"([^"]+)"\s*\}', block)


def file_columns(parquet_file):
    con = duckdb.connect()
    try:
        rows = con.execute("describe select * from read_parquet(?, hive_partitioning = false)",
                           [Path(parquet_file).as_posix()]).fetchall()
    finally:
        con.close()
    return [(name, GLUE_TYPE[kind]) for name, kind, *_ in rows]


def test_terraform_columns_are_ts_and_the_loader_variables():
    assert [n for n, _ in terraform_columns()] == ["ts"] + VARIABLES


def test_raw_table_matches_the_files_the_loader_writes(tmp_path):
    f = lake.write_partition(tmp_path, 2024, "pune", good_year(2024))
    assert file_columns(f) == terraform_columns()


def test_the_raw_table_is_partitioned_by_year_and_city_like_the_folders():
    raw = TF[TF.index('resource "aws_glue_catalog_table" "weather_raw"'):TF.index('resource "aws_glue_catalog_table" "weather_curated"')]
    assert re.findall(r'partition_keys \{\s*name = "(\w+)"', raw) == ["year", "city"]
    assert "/lake/weather_hourly/" in raw


def test_the_curated_table_has_city_as_a_column_and_year_as_the_only_partition():
    cur = TF[TF.index('resource "aws_glue_catalog_table" "weather_curated"'):TF.index('resource "aws_glue_catalog_table" "weather_recent"')]
    assert re.findall(r'partition_keys \{\s*name = "(\w+)"', cur) == ["year"]
    assert re.search(r'columns \{\s*name = "city"\s*type = "string"\s*\}', cur)
    assert "/lake_curated/weather_hourly/year=$${year}/" in cur


def test_the_curated_table_matches_the_spark_output(tmp_path):
    pytest.importorskip("pyspark")
    if shutil.which("java") is None:
        pytest.skip("Java is not installed")
    import compact_lake
    for city in ("leh", "pune"):
        lake.write_partition(tmp_path / "raw", 2023, city, good_year(2023))
    spark = compact_lake.build_session(driver_memory="1g", shuffle_partitions=4)
    spark.sparkContext.setLogLevel("ERROR")
    try:
        compact_lake.compact(spark, str(tmp_path / "raw"), str(tmp_path / "curated"))
    finally:
        spark.stop()
    out = next((tmp_path / "curated" / "weather_hourly" / "year=2023").glob("*.parquet"))
    assert file_columns(out) == terraform_columns() + [("city", "string")]
