"""Load hourly weather history for Indian cities into the Parquet lake.

    python pipelines/history_load.py --dry-run                      # show the plan, call nothing
    python pipelines/history_load.py --cities 1 --start-year 2024 --end-year 2024    # one real call
    python pipelines/history_load.py                                 # the default backfill

Three properties matter more than speed:
- Resumable and idempotent: a city-year that is already in the lake is skipped. Run it again and again.
- Budgeted: the free API has daily call limits. The run stops before it spends `--budget` units
  (an estimate, see history_client.estimate_units) and says how much work is left.
- Observable: every attempt goes to ops.history_loads, every check to ops.quality_checks, and one
  row per run to ops.pipeline_runs (source = 'history') with the pipeline status and the data status
  kept apart, like the weather and mandi runs.
"""
import argparse
import sys
import time
import uuid
from datetime import date, datetime, timedelta

import duckdb

import history_client as hc
import lake
from cities import city_list
from history_checks import CHECK_NAMES, check_partition

SAFETY = 1.2                # spend the estimate x 1.2 against the budget
MAX_ERRORS_IN_A_ROW = 5     # then the source looks down: stop instead of hammering it


def last_full_year(today=None):
    """Newest year that is complete in the archive. ERA5 is about 5 days behind, so 2026 counts from about 7 Jan 2027."""
    return ((today or date.today()) - timedelta(days=7)).year - 1


def plan(cities, years, lake_dir):
    """Partitions still missing, newest year first."""
    return [(y, c) for y in sorted(years, reverse=True) for c in cities
            if not lake.partition_exists(lake_dir, y, c["slug"])]


def run(client, lake_dir, db_path, cities, years, budget=5000.0, pace=4.0,
        sleep=time.sleep, dry_run=False, out=print):
    run_id = uuid.uuid4().hex[:8]
    started, t0 = datetime.now(), time.time()
    total = len(cities) * len(years)
    todo = plan(cities, years, lake_dir)
    out(f"run {run_id}: {total} partitions in scope, {total - len(todo)} already in the lake, {len(todo)} to load")
    est = sum(hc.estimate_units(hc.days_in_year(y)) * SAFETY for y, _ in todo)
    out(f"estimated cost of the remaining work: {est:,.0f} units; budget per run: {budget:,.0f} units "
        f"(about {max(1, -(-est // budget)):.0f} run(s))")
    if dry_run or not todo:
        return {"run_id": run_id, "todo": len(todo), "loaded": 0, "rejected": 0, "errors": 0, "status": "dry-run" if dry_run else "success"}

    units, loaded, rejected, errors, rows_loaded, in_a_row = 0.0, 0, 0, 0, 0, 0
    stop, first_error = "", ""
    attempts = []                                   # one dict per attempted partition
    check_fail = {name: [] for name in CHECK_NAMES}
    checked = 0
    requested = False
    try:
        for i, (year, city) in enumerate(todo, 1):
            cost = hc.estimate_units(hc.days_in_year(year)) * SAFETY
            if units + cost > budget:
                stop = f"daily budget reached ({budget:,.0f} units); {len(todo) - i + 1} partitions left"
                break
            if requested and pace:
                sleep(pace)
            requested = True
            units += cost
            tag = f"[{i}/{len(todo)}] {year} {city['slug']}"
            try:
                data = client.fetch_year(city["lat"], city["lon"], year)
            except hc.RateLimited as e:
                errors += 1
                first_error = first_error or str(e)
                attempts.append(_attempt(run_id, city, year, "error", 0, "", str(e), cost))
                stop = f"rate limited: {e}"
                out(f"{tag}: STOP, {e}")
                break
            except (hc.UpstreamError, hc.BadResponse) as e:
                errors += 1
                in_a_row += 1
                first_error = first_error or f"{type(e).__name__}: {e}"
                attempts.append(_attempt(run_id, city, year, "error", 0, "", f"{type(e).__name__}: {e}", cost))
                out(f"{tag}: ERROR {type(e).__name__}: {e}")
                if in_a_row >= MAX_ERRORS_IN_A_ROW:
                    stop = f"{in_a_row} errors in a row, the source looks down"
                    break
                continue
            in_a_row = 0

            results = check_partition(data, year, city)
            failed = [name for name, ok, _ in results if not ok]
            checked += 1
            for name, ok, detail in results:
                if not ok:
                    check_fail[name].append(f"{city['slug']} {year} ({detail})")
            n = len(data["time"])
            if failed:
                lake.write_partition(lake_dir, year, city["slug"], data, quarantine=True)
                rejected += 1
                attempts.append(_attempt(run_id, city, year, "rejected", n, ",".join(failed), "", cost))
                out(f"{tag}: REJECTED {n} rows, failed {failed} -> quarantine")
            else:
                lake.write_partition(lake_dir, year, city["slug"], data)
                loaded += 1
                rows_loaded += n
                attempts.append(_attempt(run_id, city, year, "loaded", n, "", "", cost))
                out(f"{tag}: loaded {n} rows")
    except KeyboardInterrupt:
        stop = "interrupted by the user"
    except Exception as e:                           # a bug: record it, then fail loudly
        stop = f"crashed: {type(e).__name__}: {e}"
        errors += 1
        first_error = first_error or stop

    if errors == 0 and not stop:
        status = "success"
    elif loaded + rejected > 0:
        status = "partial"
    else:
        status = "failed"
    data_status = "not_checked" if checked == 0 else ("bad" if rejected else "ok")
    failed_names = sorted(n for n, v in check_fail.items() if v)
    parts = [stop]
    if errors and first_error and first_error not in stop:
        parts.append(f"{errors} errors, first: {first_error}")
    error = "; ".join(x for x in parts if x)[:300]

    _record(db_path, run_id, started, time.time() - t0, status, data_status, failed_names, error,
            attempts, check_fail, checked)
    out(f"run {run_id} done: pipeline={status} data={data_status} loaded={loaded} rejected={rejected} "
        f"errors={errors} rows={rows_loaded:,} units~{units:,.0f} {error}")
    return {"run_id": run_id, "status": status, "data_status": data_status, "loaded": loaded,
            "rejected": rejected, "errors": errors, "rows": rows_loaded, "units": units, "error": error}


def _attempt(run_id, city, year, status, rows, failed, error, units):
    return dict(run_id=run_id, loaded_at=datetime.now(), city=city["slug"], year=year, status=status,
                rows=rows, failed_checks=failed, error=error[:300], units_est=round(units, 1))


def _record(db_path, run_id, started, secs, status, data_status, failed_names, error, attempts, check_fail, checked):
    con = duckdb.connect(db_path)
    try:
        con.sql("create schema if not exists ops")
        con.sql("""create table if not exists ops.pipeline_runs (
            run_id varchar, started_at timestamp, duration_s double,
            pipeline_status varchar, data_status varchar, failed_checks varchar, error varchar)""")
        con.sql("alter table ops.pipeline_runs add column if not exists source varchar")
        con.sql("""create table if not exists ops.quality_checks (
            checked_at timestamp, check_name varchar, passed boolean, detail varchar)""")
        con.sql("alter table ops.quality_checks add column if not exists run_id varchar")
        con.sql("""create table if not exists ops.history_loads (
            run_id varchar, loaded_at timestamp, city varchar, year integer, status varchar,
            rows bigint, failed_checks varchar, error varchar, units_est double)""")
        for a in attempts:
            con.execute("insert into ops.history_loads values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [a["run_id"], a["loaded_at"], a["city"], a["year"], a["status"], a["rows"],
                         a["failed_checks"], a["error"], a["units_est"]])
        if checked:
            for name in CHECK_NAMES:
                bad = check_fail[name]
                detail = f"{len(bad)} of {checked} partitions failed" + (": " + "; ".join(bad[:3]) if bad else "")
                con.execute("insert into ops.quality_checks (checked_at, check_name, passed, detail, run_id) "
                            "values (current_timestamp, ?, ?, ?, ?)", ["history:" + name, not bad, detail[:300], run_id])
        con.execute(
            "insert into ops.pipeline_runs (run_id, started_at, duration_s, pipeline_status, data_status, "
            "failed_checks, error, source) values (?, ?, ?, ?, ?, ?, ?, ?)",
            [run_id, started, secs, status, data_status, ",".join(failed_names), error, "history"])
    finally:
        con.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    newest = last_full_year()
    p.add_argument("--start-year", type=int, default=2015)
    p.add_argument("--end-year", type=int, default=newest, help="default: the last complete year")
    p.add_argument("--cities", type=int, default=0, help="only the first N cities (0 = all)")
    p.add_argument("--budget", type=float, default=5000.0, help="API units to spend in this run (estimate)")
    p.add_argument("--pace", type=float, default=4.0, help="seconds to wait between calls")
    p.add_argument("--model", default=None, help="pin one dataset, for example era5 (default: let Open-Meteo choose)")
    p.add_argument("--lake", default="lake")
    p.add_argument("--db", default="mandimind_weather.duckdb")
    p.add_argument("--dry-run", action="store_true", help="show the plan and call nothing")
    a = p.parse_args(argv)
    if a.end_year < a.start_year or a.end_year > newest:
        p.error(f"years must satisfy start <= end <= {newest} (only complete years are loaded)")
    result = run(hc.ArchiveClient(model=a.model), a.lake, a.db, city_list(a.cities or None),
                 list(range(a.start_year, a.end_year + 1)), a.budget, a.pace, dry_run=a.dry_run)
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
