"""Measure what partitioning does for a query on the Parquet lake.

    python pipelines/lake_bench.py [lake folder]

Runs the same aggregate three times, with a wider or narrower filter, and prints for each:
how many files the engine has to open, how many MB those files hold, how many rows match, and the time.
A filter on `year` and `city` matches folder names, so the engine never opens the other folders.
That is partition pruning. "MB in opened files" is an upper bound on the data read: Parquet is columnar,
so the engine reads only the columns the query uses from those files.
"""
import statistics
import sys
import time
from pathlib import Path

import duckdb

import lake

SOURCE = "read_parquet(?, hive_partitioning = true, filename = true)"


def _files(con, where, glob):
    return [r[0] for r in con.execute(f"select distinct filename from {SOURCE} {where}", [glob]).fetchall()]


def _timed(con, sql, glob, repeats=3):
    runs = []
    for _ in range(repeats):
        t = time.perf_counter()
        result = con.execute(sql, [glob]).fetchone()
        runs.append(time.perf_counter() - t)
    return result, statistics.median(runs)


def bench(lake_dir, repeats=3):
    """Return one dict per query: name, files, mb, rows, avg_temp, seconds. Empty list if the lake is empty."""
    glob = lake.glob(lake_dir)
    if lake.stats(lake_dir)["files"] == 0:
        return []
    con = duckdb.connect()
    try:
        year, city = con.execute(f"select max(year), min(city) from {SOURCE} "
                                 "where year = (select max(year) from " + SOURCE + ")", [glob, glob]).fetchone()
        cases = [
            ("all data", ""),
            (f"one year ({year})", f"where year = {year}"),
            (f"one city and year ({city}, {year})", f"where year = {year} and city = '{city}'"),
        ]
        out = []
        for name, where in cases:
            files = _files(con, where, glob)
            mb = sum(Path(f).stat().st_size for f in files) / 1e6
            (rows, avg), secs = _timed(con, f"select count(*), avg(temperature_2m) from {SOURCE} {where}", glob, repeats)
            out.append({"name": name, "files": len(files), "mb": round(mb, 2), "rows": rows,
                        "avg_temp": round(avg, 2) if avg is not None else None, "seconds": round(secs, 3)})
        return out
    finally:
        con.close()


def render(results):
    total = results[0]
    lines = [f"{'query':<42}{'files opened':>13}{'MB in files':>13}{'rows':>12}{'seconds':>9}"]
    for r in results:
        share = f"{r['files'] / total['files']:.1%}" if total["files"] else "-"
        lines.append(f"{r['name']:<42}{r['files']:>6} ({share:>5}){r['mb']:>13}{r['rows']:>12,}{r['seconds']:>9}")
    return "\n".join(lines)


if __name__ == "__main__":
    res = bench(sys.argv[1] if len(sys.argv) > 1 else "lake")
    print(render(res) if res else "the lake is empty")
