"""The Parquet lake: one file per city and year, in Hive-style folders.

    lake/weather_hourly/year=2024/city=pune/data.parquet
    lake/_quarantine/weather_hourly/year=2024/city=pune/data.parquet     (data that failed a check)

`year=` and `city=` in the folder names are the partitions. They are NOT columns inside the file:
Athena, Spark and DuckDB all read them from the path (DuckDB: hive_partitioning = true).
A reader that filters on year and city opens only the matching folders. That is partition pruning.
"""
import os
from pathlib import Path

import duckdb

from history_client import VARIABLES

TABLE = "weather_hourly"
FILE = "data.parquet"


def partition_dir(lake, year, city, quarantine=False):
    root = Path(lake) / "_quarantine" if quarantine else Path(lake)
    return root / TABLE / f"year={year}" / f"city={city}"


def partition_exists(lake, year, city):
    return (partition_dir(lake, year, city) / FILE).exists()


def write_partition(lake, year, city, data, quarantine=False):
    """Write one partition. The file appears only when it is complete (write to .tmp, then rename)."""
    folder = partition_dir(lake, year, city, quarantine)
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / FILE
    tmp = folder / (FILE + ".tmp")
    cols = ", ".join(f"unnest(?::DOUBLE[]) as {v}" for v in VARIABLES)
    con = duckdb.connect()
    try:
        con.execute(f"create temp table t as select unnest(?::TIMESTAMP[]) as ts, {cols}",
                    [data["time"]] + [data[v] for v in VARIABLES])
        target = tmp.as_posix().replace("'", "''")
        con.execute(f"copy (select * from t order by ts) to '{target}' (format parquet, compression zstd)")
    finally:
        con.close()
    os.replace(tmp, final)
    return final


def glob(lake):
    return (Path(lake) / TABLE / "year=*" / "city=*" / FILE).as_posix()


def stats(lake):
    """Measured facts about the lake: files, rows, size on disk, years, cities."""
    files = sorted((Path(lake) / TABLE).glob(f"year=*/city=*/{FILE}")) if (Path(lake) / TABLE).exists() else []
    if not files:
        return {"files": 0, "rows": 0, "size_mb": 0.0, "years": [], "cities": 0}
    con = duckdb.connect()
    try:
        rows, years, cities = con.execute(
            "select count(*), list(distinct year order by year), count(distinct city) "
            "from read_parquet(?, hive_partitioning = true)", [glob(lake)]).fetchone()
    finally:
        con.close()
    size = sum(f.stat().st_size for f in files)
    return {"files": len(files), "rows": rows, "size_mb": round(size / 1e6, 2),
            "years": years, "cities": cities, "avg_file_kb": round(size / len(files) / 1e3, 1)}
