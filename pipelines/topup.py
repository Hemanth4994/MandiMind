"""Daily top-up: add the newest days of weather to the lake, one small file per day.

    python pipelines/topup.py --dry-run                         # show the window, call nothing
    python pipelines/topup.py --cities 3                        # 3 cities, files go to the folder lake_recent/
    python pipelines/topup.py --bucket <bucket name>            # all cities, files go to S3 (lake_recent/)

The same code runs as an AWS Lambda function (`handler`), started by an EventBridge schedule.

Layout (all cities of one day in one file, so a year is 365 files, not 45,000):
    lake_recent/weather_hourly/obs_date=2026-12-10/data.parquet     columns: ts, 6 variables, city

How it works:
- The API is about 5 days behind. The window is the newest 14 days that end LAG_DAYS (7) before today.
  That is one API call per city. Every run rewrites the whole window, so a missed day heals itself
  and the last days (preliminary values) are refreshed until they leave the window.
- All or nothing: nothing is written unless every city was fetched and passed every check.
  So every day file has the same set of cities. A failure raises TopUpFailed (a Lambda error: an alarm).
  A city that fails for good can be left out with EXCLUDE_CITIES.
- The values of a year are replaced by the history load (final ERA5 values) when that year is complete.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

import history_client as hc
from cities import city_list
from history_checks import check_window

TABLE = "weather_hourly"
PREFIX = "lake_recent"
WINDOW_DAYS = 14
LAG_DAYS = 7
MAX_ERRORS_IN_A_ROW = 5


class TopUpFailed(Exception):
    pass


def window(today=None, days=WINDOW_DAYS, lag=LAG_DAYS):
    """(first day, last day) of the window, both included."""
    end = (today or date.today()) - timedelta(days=lag)
    return end - timedelta(days=days - 1), end


def day_key(day):
    return f"{TABLE}/obs_date={day.isoformat()}/data.parquet"


class LocalSink:
    """Put the files into a folder. A file appears only when it is complete."""
    def __init__(self, root):
        self.root = Path(root)

    def put(self, key, path):
        dest = self.root / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.copyfile(path, tmp)
        os.replace(tmp, dest)

    def where(self):
        return str(self.root)


class S3Sink:
    """Put the files into s3://<bucket>/lake_recent/. An S3 upload is atomic for each object."""
    def __init__(self, client, bucket, prefix=PREFIX):
        self.client, self.bucket, self.prefix = client, bucket, prefix

    def put(self, key, path):
        self.client.upload_file(str(path), self.bucket, f"{self.prefix}/{key}")

    def where(self):
        return f"s3://{self.bucket}/{self.prefix}/"


def fetch_all(client, cities, start, end, pace, sleep):
    """Return ({slug: data}, [error text]). Stop at once on a rate limit, or when the source looks down."""
    got, errors, in_a_row = {}, [], 0
    for i, c in enumerate(cities):
        if i and pace:
            sleep(pace)
        try:
            got[c["slug"]] = client.fetch_range(c["lat"], c["lon"], start.isoformat(), end.isoformat())
            in_a_row = 0
        except hc.RateLimited as e:
            raise TopUpFailed(f"rate limited after {len(got)} of {len(cities)} cities: {e}") from e
        except (hc.UpstreamError, hc.BadResponse) as e:
            errors.append(f"{c['slug']}: {type(e).__name__}: {e}")
            in_a_row += 1
            if in_a_row >= MAX_ERRORS_IN_A_ROW:
                raise TopUpFailed(f"{in_a_row} errors in a row, the source looks down; first: {errors[0]}") from e
    return got, errors


def write_day_file(path, day, got):
    """All cities, one day, sorted by city and time. Columns: ts, the 6 variables, city."""
    import duckdb
    day_text = day.isoformat()
    cities, times, cols = [], [], {v: [] for v in hc.VARIABLES}
    for slug, d in got.items():                 # the order here does not matter: the query below sorts
        for i, t in enumerate(d["time"]):
            if t.startswith(day_text):
                cities.append(slug)
                times.append(t)
                for v in hc.VARIABLES:
                    cols[v].append(d[v][i])
    selects = ", ".join(f"unnest(?::DOUBLE[]) as {v}" for v in hc.VARIABLES)
    con = duckdb.connect()
    try:
        con.execute(f"create temp table t as select unnest(?::TIMESTAMP[]) as ts, {selects}, unnest(?::VARCHAR[]) as city",
                    [times] + [cols[v] for v in hc.VARIABLES] + [cities])
        target = Path(path).as_posix().replace("'", "''")
        con.execute(f"copy (select * from t order by city, ts) to '{target}' (format parquet, compression zstd)")
    finally:
        con.close()
    return len(times)


def run(client, sink, cities, today=None, pace=1.0, sleep=time.sleep, exclude=(), out=print):
    t0 = time.time()
    cities = [c for c in cities if c["slug"] not in set(exclude)]
    start, end = window(today)
    out(f"window {start} to {end}: {len(cities)} cities, {len(cities)} API calls, files go to {sink.where()}")

    got, errors = fetch_all(client, cities, start, end, pace, sleep)
    problems = list(errors)
    for c in cities:
        if c["slug"] in got:
            failed = [f"{name} ({detail})" for name, ok, detail in check_window(got[c["slug"]], start, end, c) if not ok]
            if failed:
                problems.append(f"{c['slug']}: failed {'; '.join(failed)}")
    if problems:
        raise TopUpFailed(f"nothing written. {len(problems)} of {len(cities)} cities have a problem: " + " | ".join(problems[:5]))

    rows, files = 0, 0
    with tempfile.TemporaryDirectory() as tmp:
        for k in range((end - start).days + 1):
            day = start + timedelta(days=k)
            path = Path(tmp) / f"{day.isoformat()}.parquet"
            rows += write_day_file(path, day, got)
            sink.put(day_key(day), path)
            files += 1
    summary = {"status": "ok", "window_start": start.isoformat(), "window_end": end.isoformat(),
               "cities": len(cities), "files": files, "rows": rows, "seconds": round(time.time() - t0, 1)}
    out(json.dumps(summary))
    return summary


def handler(event, context=None, _s3=None):
    """AWS Lambda entry point. Settings come from environment variables:
    LAKE_BUCKET (required), EXCLUDE_CITIES (slugs, comma separated), PACE_SECONDS (default 1).
    A test or a manual run may pass {"today": "2026-12-30"} in the event."""
    os.environ.setdefault("HOME", "/tmp")           # Lambda can write only below /tmp
    event = event or {}
    s3 = _s3
    if s3 is None:
        import boto3
        s3 = boto3.client("s3")
    exclude = [x.strip() for x in os.environ.get("EXCLUDE_CITIES", "").split(",") if x.strip()]
    today = date.fromisoformat(event["today"]) if event.get("today") else None
    return run(hc.ArchiveClient(), S3Sink(s3, os.environ["LAKE_BUCKET"]), city_list(), today=today,
               pace=float(os.environ.get("PACE_SECONDS", "1")), exclude=exclude)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--bucket", help="write to s3://<bucket>/lake_recent/ (uses your AWS login). Default: a local folder")
    p.add_argument("--lake-recent", default=PREFIX, help="local folder when no bucket is given")
    p.add_argument("--cities", type=int, default=0, help="only the first N cities (0 = all)")
    p.add_argument("--exclude", default="", help="city slugs to leave out, comma separated")
    p.add_argument("--today", help="pretend today is this date (YYYY-MM-DD)")
    p.add_argument("--pace", type=float, default=1.0, help="seconds to wait between calls")
    p.add_argument("--dry-run", action="store_true", help="show the window and call nothing")
    a = p.parse_args(argv)
    cities = city_list(a.cities or None)
    today = date.fromisoformat(a.today) if a.today else None
    if a.dry_run:
        start, end = window(today)
        print(f"window {start} to {end}: {len(cities)} cities = {len(cities)} API calls (14 days, 6 variables: about 1 unit each)")
        return 0
    if a.bucket:
        import boto3
        sink = S3Sink(boto3.client("s3"), a.bucket)
    else:
        sink = LocalSink(a.lake_recent)
    try:
        run(hc.ArchiveClient(), sink, cities, today=today, pace=a.pace,
            exclude=[x for x in a.exclude.split(",") if x])
    except TopUpFailed as e:
        print(f"FAILED: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
