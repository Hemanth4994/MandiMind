"""Merge the many small Parquet files of the raw lake into a few big ones (the curated lake).

    python spark/compact_lake.py --src lake --dst lake_curated

Raw lake:      lake/weather_hourly/year=2024/city=pune/data.parquet        (one small file per city and year)
Curated lake:  lake_curated/weather_hourly/year=2024/part-....parquet      (one big file per year)

Why: every file costs the query engine a request (S3) and a footer read. 1,353 files of 80 KB are slow and
costly to query; a few files of 10 MB are not. Inside each big file the rows are sorted by city and time, so
Parquet's min/max statistics let an engine skip the row groups of other cities (a filter on `city` is cheap).

The job checks itself: it compares the row count, the number of city-years and two column sums before and
after, and fails if they differ. It is safe to run again: it replaces only the years it finds in the raw lake.
"""
import argparse
import json
import math
import time
from pathlib import Path

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

TABLE = "weather_hourly"


def build_session(driver_memory="2g", shuffle_partitions=16):
    return (
        SparkSession.builder.appName("mandimind-compact-lake").master("local[*]")
        .config("spark.driver.memory", driver_memory)
        .config("spark.ui.enabled", "false")
        .config("spark.ui.showConsoleProgress", "false")
        .config("spark.sql.shuffle.partitions", str(shuffle_partitions))
        # replace only the year folders we write, keep the others
        .config("spark.sql.sources.partitionOverwriteMode", "dynamic")
        .config("spark.sql.parquet.outputTimestampType", "TIMESTAMP_MICROS")
        # no .crc checksum files next to the data, no _SUCCESS marker: fewer stray files to upload
        .config("spark.hadoop.fs.file.impl", "org.apache.hadoop.fs.RawLocalFileSystem")
        .config("spark.hadoop.mapreduce.fileoutputcommitter.marksuccessfuljobs", "false")
        .getOrCreate()
    )


def parquet_files(root):
    return sorted(Path(root).rglob("*.parquet"))


def fingerprint(df):
    row = df.agg(
        F.count(F.lit(1)).alias("rows"),
        F.countDistinct("year", "city").alias("city_years"),
        F.sum("temperature_2m").alias("temperature_sum"),
        F.sum("precipitation").alias("precipitation_sum"),
    ).first()
    return row.asDict()


def same(a, b):
    """Equal counts and sums that agree to 9 digits (adding floats in another order changes the last digits)."""
    return (a["rows"] == b["rows"] and a["city_years"] == b["city_years"]
            and math.isclose(a["temperature_sum"], b["temperature_sum"], rel_tol=1e-9)
            and math.isclose(a["precipitation_sum"], b["precipitation_sum"], rel_tol=1e-9, abs_tol=1e-6))


def compact(spark, src, dst, max_records_per_file=2_000_000):
    t0 = time.time()
    src_table, dst_table = Path(src) / TABLE, Path(dst) / TABLE
    before = parquet_files(src_table)
    if not before:
        raise SystemExit(f"no Parquet files under {src_table}")

    df = spark.read.parquet(str(src_table))            # `year` and `city` come from the folder names
    expected = fingerprint(df)

    (df.repartition("year")                            # all rows of one year go to one task: one file per year
       .sortWithinPartitions("year", "city", "ts")     # year first: the writer needs it, and it keeps city, ts order
       .write.mode("overwrite").partitionBy("year")
       .option("compression", "zstd")
       .option("maxRecordsPerFile", max_records_per_file)
       .parquet(str(dst_table)))

    got = fingerprint(spark.read.parquet(str(dst_table)))
    if not same(expected, got):
        raise RuntimeError(f"compaction changed the data: before {expected}, after {got}")

    after = parquet_files(dst_table)
    mb = lambda files: round(sum(f.stat().st_size for f in files) / 1e6, 2)
    report = {
        "rows": expected["rows"], "city_years": expected["city_years"],
        "files_before": len(before), "mb_before": mb(before), "avg_kb_before": round(mb(before) * 1e3 / len(before), 1),
        "files_after": len(after), "mb_after": mb(after), "avg_kb_after": round(mb(after) * 1e3 / len(after), 1),
        "seconds": round(time.time() - t0, 1), "spark": spark.version,
    }
    (Path(dst) / "_compaction_report.json").write_text(json.dumps(report, indent=2))
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--src", default="lake")
    p.add_argument("--dst", default="lake_curated")
    p.add_argument("--driver-memory", default="2g")
    p.add_argument("--max-records-per-file", type=int, default=2_000_000)
    a = p.parse_args(argv)
    spark = build_session(a.driver_memory)
    spark.sparkContext.setLogLevel("WARN")
    try:
        r = compact(spark, a.src, a.dst, a.max_records_per_file)
    finally:
        spark.stop()
    print(f"rows:   {r['rows']:,} in {r['city_years']:,} city-years (checked: same before and after)")
    print(f"before: {r['files_before']:,} files, {r['mb_before']} MB, {r['avg_kb_before']} KB per file")
    print(f"after:  {r['files_after']:,} files, {r['mb_after']} MB, {r['avg_kb_after']} KB per file")
    print(f"took {r['seconds']} s with Spark {r['spark']}")


if __name__ == "__main__":
    main()
