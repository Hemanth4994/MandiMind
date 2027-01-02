# MandiMind

[![ci](https://github.com/Hemanth4994/MandiMind/actions/workflows/ci.yml/badge.svg)](https://github.com/Hemanth4994/MandiMind/actions/workflows/ci.yml)

A small data platform that watches itself. Two feeds (weather for Bengaluru, and commodity prices from Indian mandis) are loaded into DuckDB with dlt. After each load, quality checks look at the stored data, and every run is recorded with two separate statuses: did the pipeline run, and is the data good? An MCP server lets an AI client ask questions such as "which checks failed?" and "why did this run go wrong?". The data is only the workload; the point is the monitoring around it.

## How it fits together

```mermaid
flowchart LR
    K["Kestra flow<br/>daily 07:00 IST"] --> R["run_all.py"]
    OM["Open-Meteo<br/>(reliable)"] --> W["weather_pipeline.py<br/>dlt, merge on date"]
    MD["data.gov.in mandi prices<br/>(often down)"] --> M["mandi_pipeline.py<br/>dlt, append"]
    R --> W
    R --> M
    subgraph DB["One DuckDB file"]
        D1[("raw_weather")]
        D2[("raw_mandi")]
        D3[("ops.quality_checks")]
        D4[("ops.pipeline_runs<br/>pipeline status + data status")]
    end
    W --> D1
    M --> D2
    D1 --> Q["quality.py<br/>5 checks on weather"]
    Q --> D3
    R --> D4
    D3 --> H["health.py<br/>read-only queries"]
    D4 --> H
    D1 --> H
    H --> S["mcp_server.py<br/>4 tools"]
    S --> C["Any MCP client"]
```

`run_all.py` loads weather, then mandi (each in its own try/except, so one failing feed does not stop the other), checks the weather data, and writes one row per source to `ops.pipeline_runs`. Error text is cut to 300 characters and the API key is scrubbed out of it before it is stored.

## Two statuses, on purpose

A job can finish successfully and still load bad data. So each row in `ops.pipeline_runs` has both:

| pipeline_status | data_status | Meaning |
|---|---|---|
| success | ok | Loaded, and every check passed |
| success | bad | Loaded, but a check failed ("green but wrong"); `failed_checks` names which |
| failed | not_checked | The source failed (for example HTTP 502 or a timeout); the error is stored |
| skipped | ok / bad | Ingestion was skipped (`--no-ingest`); the stored data was still checked |
| partial | ok / bad | History load only: some partitions loaded, then the run stopped (daily budget, rate limit or source errors); the error says why |

The weather checks (`pipelines/quality.py`): **freshness** (latest day is today), **completeness** (all of the last 8 days exist), **valid_temperature** (max at most 55, min at least -10, min not above max), **valid_rain** (0 to 500 mm) and **no_nulls**. The mandi feed is not checked yet.

## Breaking the data on purpose

`python pipelines/inject_fault.py gap|spike|nulls` damages the stored weather (deletes yesterday / sets today's maximum to 99 / nulls today's rain). Each fault should trip exactly one check: `gap` trips completeness, `spike` trips valid_temperature, `nulls` trips no_nulls. The tests assert exactly that. Setting `FAULT_MODE=spike` or `nulls` injects the same faults at the source, before loading.

## History load: the cloud and scale track

The weather and mandi feeds above are small. This part loads **hourly weather history for about 120 Indian cities** (from the Open-Meteo historical archive, which is built on ERA5 reanalysis; 6 variables, 2015 onward) into a partitioned Parquet lake. About 8,760 rows per city and year, so the default scope (123 cities, 2015 to 2025) is about 11.9 million rows in 1,353 files. The backfill is done, and `lake_stats.py` measured it: 1,353 files (83.6 KB each), 11,861,136 rows, 113.07 MB on disk, 123 cities, 2015 to 2025.

```
lake/weather_hourly/year=2024/city=pune/data.parquet      <- one file per city and year
lake/_quarantine/weather_hourly/year=.../city=.../        <- a year that failed a check
```

`year=` and `city=` are Hive-style partitions: Athena, Spark and DuckDB read them from the folder names, so a query that filters on them opens only those folders. The files are written as zstd-compressed Parquet by DuckDB, to a temporary name first and renamed when complete, so a half-written file never counts as loaded.

```bash
python pipelines/history_load.py --dry-run                                       # plan and cost estimate, calls nothing
python pipelines/history_load.py --cities 1 --start-year 2024 --end-year 2024    # one real call
python pipelines/history_load.py                                                 # the default backfill, up to the daily budget
python pipelines/lake_stats.py                                                   # files, rows, size on disk
python pipelines/lake_bench.py                                                   # files opened, MB and time for a wide and a narrow filter
```

- **Resumable.** A city-year already in the lake is skipped, so a stopped run continues where it stopped. Newest years load first.
- **Budgeted.** The free API has daily call limits. `--budget` (default 5,000 units, an *estimate* of the API's own count) stops the run early and records how much is left. A rate-limit answer (HTTP 429) stops it at once; five errors in a row stop it too.
- **Checked before it lands.** Seven checks run on every city-year (row count, timestamps, nulls, temperature range, percent range, physical range, grid cell near the city). A year that fails goes to the quarantine folder and the run is recorded with `data_status = bad`, even though the job itself succeeded.
- **Recorded.** `ops.history_loads` has one row per attempted city-year, `ops.quality_checks` has the seven checks per run (names start with `history:`), and `ops.pipeline_runs` has one row per run with `source = 'history'`.

The loader does not pin a dataset by default: the Open-Meteo page I checked does not list a `models` parameter. `--model era5` is there to pin one once that is verified against a real call.

Weather data: [Open-Meteo.com](https://open-meteo.com/) (CC BY 4.0), based on ERA5 from Copernicus / ECMWF. Free use is non-commercial.

## MCP server

`python pipelines/mcp_server.py` serves four read-only tools over stdio (the connection is opened read-only, so a tool cannot change the data):

- `get_recent_runs(limit)`: recent runs with both statuses
- `get_failed_checks(limit)`: recent failed quality checks
- `get_weather(days)`: stored weather rows
- `diagnose_run(run_id)`: statuses, error text, checks and a failure class (`upstream_unavailable`, `rate_limited`, `data_quality`, `budget_reached`, `pipeline_error` or `healthy`)

It reads `data/mandimind_weather.duckdb` by default, which is where the Kestra runs write. For a database somewhere else, such as a local run in the project folder, set `MANDIMIND_DB` to its path.

## Run it

```bash
python -m venv .venv && .venv\Scripts\activate          # Windows (use source .venv/bin/activate on Linux or macOS)
pip install -r requirements-run.txt "mcp[cli]>=2,<3"
python pipelines/run_all.py                              # load, check, record
python pipelines/show_runs.py                            # the last 10 recorded runs
```

The weather feed needs no key. The mandi feed needs `DATA_GOV_API_KEY` and `MANDI_RESOURCE_ID` in a git-ignored `.env`; without them that source simply fails and the failure is recorded.

### Compaction with Spark

The loader writes one small file per city and year (about 80 KB each). That is good for loading and bad for querying: an engine like Athena pays a request and a footer read for every file, and it likes files of 128 MB or more. `spark/compact_lake.py` merges the small files into one file per year and writes them to a second lake, `lake_curated/`.

```
lake/weather_hourly/year=2024/city=pune/data.parquet          <- raw: 1,353 small files
lake_curated/weather_hourly/year=2024/part-....parquet        <- curated: one file per year, rows sorted by city and time
```

```bash
docker build -t mandimind-spark spark
docker run --rm -v "${PWD}:/work" -w /work mandimind-spark python spark/compact_lake.py --src lake --dst lake_curated
```

(That is PowerShell. In bash use `$(pwd)` in place of `${PWD}`.) Spark runs in Docker because it needs Java, and on Windows it also needs extra Hadoop files. The image has Java 17 and PySpark 4.0.5 and nothing else.

- **Checks itself.** Before and after, the job compares the row count, the number of city-years and the sum of two columns. It stops with an error if they differ.
- **Safe to run again.** It replaces only the year folders it writes (dynamic partition overwrite), so a second run gives the same files.
- **Leaves no stray files.** No `.crc` checksum files and no `_SUCCESS` marker, so a folder sync to S3 uploads data files only.
- **Reports.** `lake_curated/_compaction_report.json` has files, MB and seconds before and after. Those are the numbers to quote, not estimates.

Measured on the full lake: 1,353 files (113.07 MB) became 11 files (71.8 MB) in 109.6 seconds with Spark 4.0.5, and the job checked that the 11,861,136 rows are the same before and after. The whole lake is about 110 MB, so DuckDB could do this merge alone. Spark is used here because this is the step that scales: the same job runs on a cluster (for example EMR Serverless) when the data is 1,000 times larger.

### Athena and dbt

`infra/athena.tf` creates the Glue database `mandimind`, three Athena tables and a workgroup that stops any query scanning more than 1 GB: `weather_raw` is the raw lake (partitions `year` and `city`), `weather_curated` is the Spark output (partition `year`) and `weather_recent` holds the newest days from the daily top-up (partition `obs_date`). `sql/athena/compare.sql` asks both tables the same three questions, so that "Data scanned" and "Run time" can be compared. `python pipelines/athena_compare.py` runs them (3 times each, through the AWS CLI), keeps the middle value, checks that both tables give the same answer and writes `sql/athena/compare_results.md`.

**Measured on 2 January 2027** (full lake, 3 runs per query, the middle value; all numbers are in `sql/athena/compare_results.md`):

| Question | Data scanned, raw to curated | Engine time, raw to curated | Same answer |
|---|---|---|---|
| All data (per year) | 14.01 to 13.76 MB (-2%) | 2,234 to 726 ms (-68%) | yes |
| One year | 1.26 to 1.24 MB (-2%) | 716 to 497 ms (-31%) | yes |
| One city and year | 0.01 to 0.03 MB | 575 to 489 ms (-15%) | yes |

What the numbers say, and what they do not say:
- **Compaction made the queries faster: a full scan about 3 times, a one-year query about 30%.** The cause is the small-files effect: Athena opens 11 files instead of 1,353.
- **It did not reduce the data scanned.** Parquet is columnar, and these queries read only two columns. The raw layout also had `year` and `city` as folders, so Athena could skip folders in both tables. So "Data scanned" is nearly the same (for one city, the curated table reads about 20 KB more: it has to read the part of the year file that holds that city).
- **For one city and one year I claim no difference.** The runs overlap (raw 529 to 633 ms, curated 471 to 545 ms).
- Athena bills a minimum of 10 MB per query, so at this data size the price of all six queries is the same. The gain is time, not money, and it grows with the number of small files.

`dbt/` is a dbt project for Athena (adapter `dbt-athena`). It builds on `weather_curated` (final values, full years) and `weather_recent` (preliminary values of the newest days):

| Model | What it holds |
|---|---|
| `stg_weather_history` (view) | the hourly rows of `weather_curated` with readable names and units |
| `stg_weather_recent` (view) | the same columns for `weather_recent` |
| `stg_weather_hourly` (view) | both layers together. History wins: a recent row is used only when the history has no data for that city and year. So an hour never appears twice, and when a year is loaded into the history later, its recent rows drop out by themselves |
| `daily_city_weather` (table) | one row per city and day: minimum, maximum and mean temperature, rain, humidity, pressure, cloud, wind, and `data_source` (`history` or `recent`) |
| `city_year_climate` (table) | one row per city and year, from full history years only (a year with 20 days is not a climate year): mean temperature, hottest and coldest value, rain, wet days (at least 1 mm), days at or over 40 degrees C |

Seven data tests guard the result. Six fail the build: no city and hour twice in a layer (this catches a file that sits in S3 two times), 24 hours in every day, only full years, minimum not above average not above maximum, the day in a recent folder name equals the day of its hours, and **freshness** (the newest recent day is at most 9 days old, so the build fails when the daily top-up has stopped for two runs). The seventh only warns: every recent day has all the cities of the history. The models and tests also run in the unit tests on a small data set with known answers, including the failure cases (DuckDB, no AWS). Before the recent layer existed, a first `dbt build` on Athena passed all 22 checks (3 models and 19 tests) in about a minute. The version with the recent layer also passes on Athena: 38 of 38 (5 models and 33 data tests).

```bash
pip install -r requirements-dbt.txt
cd dbt
$env:LAKE_BUCKET = "<bucket name>"      # PowerShell; the name is in `terraform output lake_bucket`
dbt debug                                # checks the connection (an `aws login` session needs botocore[crt], which the requirements file installs)
dbt build                                # builds the models, then runs the tests
```

### Local scheduling with Kestra

`kestra/docker-compose.yml` starts Kestra and Postgres on http://localhost:8081 (development settings: default passwords, never expose it to the internet). Start it with `docker compose -f kestra/docker-compose.yml up -d --pull never`. `kestra/flows/mandimind_run.yml` is a copy of the flow: it clones this repo, installs `requirements-run.txt` in a Python container and runs `run_all.py` against a mounted `data/` folder, with a daily 07:00 India-time trigger. Kestra's clock is UTC, so the trigger sets the timezone.

### Daily top-up

The history load gives final values, but the newest days are missing from it. `pipelines/topup.py` adds them. It runs the same way on a laptop and as an AWS Lambda function (`handler`).

```
lake_recent/weather_hourly/obs_date=2026-12-10/data.parquet     <- one file per day, all cities, same columns as lake_curated
```

```bash
python pipelines/topup.py --dry-run                  # shows the window, calls nothing
python pipelines/topup.py --cities 3                 # 3 cities, writes the folder lake_recent/
python pipelines/topup.py --bucket <bucket name>     # all cities, writes s3://<bucket>/lake_recent/
```

- **A moving window.** Open-Meteo says its ERA5 archive is about 5 days behind. Each run loads the newest 14 days that end 7 days before today, with one API call per city (about 123 calls). It rewrites the whole window every time, so a missed day is filled the next day and the last days are refreshed until they leave the window.
- **All or nothing.** The run writes nothing unless every city was fetched and passed every check (row count, timestamps from the first to the last hour, no nulls, value ranges, grid cell near the city). So all files of one day always hold the same cities. On any failure it raises an error. In Lambda this makes the invocation fail, which is what an alarm can watch. It stops at once on an API rate limit, and after five errors in a row.
- **One day, one file.** A year of top-up files is 365 files, not 45,000, so the small-files problem of the raw lake does not come back. Athena reads them through a date partition (`obs_date`).
- **A way out.** `EXCLUDE_CITIES` (a list of city names for the Lambda settings, or `--exclude`) leaves out a city that keeps failing, so one bad city does not stop the other 122.

Tests (27 for the top-up, 10 for the window checks and the range request) cover the dates, the file layout and schema, an unchanged result on a rerun, the refresh of days that stay in the window, and each failure case with a check that nothing was written. Eight deliberate mistakes in `topup.py` were each caught by at least one test.

The top-up has run once against the real API (2 cities, 14 files, 672 rows, 3.4 seconds). The values looked right. Still unverified: what the API returns for the newest days when they are not ready (an error or empty values). The checks refuse both cases, so such a run fails and writes nothing.

**In the cloud.** `infra/topup.tf` runs the same code as a Lambda function, started every day by EventBridge Scheduler. If a run fails, a CloudWatch alarm sends an email. `python infra/build_lambda.py` makes the zip (duckdb and requests built for Linux, about 26 MB). See `infra/README.md`. It is applied. A run started by hand loaded 123 cities and 14 days (41,328 rows) in 187 seconds, using 179 MB of the 512 MB. The next run started by the schedule, on its own, and moved the window one day forward: Athena then showed 15 recent days for 123 cities (1,845 city-days), up to 25 December 2026.

### Daily dbt run in GitHub Actions

`.github/workflows/dbt-daily.yml` runs `dbt build` every day at 07:00 India time (01:30 UTC), one hour after the top-up, and it can also be started by hand. It has no AWS key. GitHub gives the job a short-lived token, and AWS (OIDC, `infra/github_oidc.tf`) swaps it for a role that lasts one hour. The role can be taken only by a job of this repository on the `main` branch. The repository is pinned by the numeric owner and repository IDs in the token, which never change, so a new repository with the same name cannot take the role. It can run queries in the `mandimind` workgroup, read the curated and recent files, and write only into the Glue database `mandimind_dbt` and the S3 folders `dbt/` and `athena-results/`. It cannot write into the raw lake or the source tables. The workflow needs two repository secrets, `AWS_DBT_ROLE_ARN` and `LAKE_BUCKET`; the setup steps are in `infra/README.md`. A red run means a failed model or a failed data test, so a silent stop of the top-up shows up here through the freshness test.

## Tests

```bash
pip install -r requirements-run.txt "mcp[cli]>=2,<3" pytest
python -m pytest -q
```

The 237 tests need no network and no API key. They cover each quality check and each injected fault, the run recorder (using `--no-ingest`), the failure classes, that the queries cannot write, and the MCP server itself, started as a separate process and called over stdio. Eight of them run the Spark job and are skipped when PySpark or Java is not installed; GitHub Actions runs them in a separate `spark` job. Five tests check that the Athena table definitions in `infra/athena.tf` match the real Parquet files (one of the five is among the eight). Thirty-eight tests run the dbt model SQL in DuckDB and check the exact numbers, the history-wins rule and each failure case of the data tests; a separate `dbt` job also runs `dbt parse`. Twenty-seven tests run the daily top-up with a fake API and a fake S3 client. Twelve tests cover the build of the Lambda zip, and sixteen read `infra/topup.tf` and the `weather_recent` table and compare them with the code (environment variable names, handler name, permissions, retry settings, table path). Twenty-one tests read `infra/github_oidc.tf` and the dbt workflow: who may take the role (the exact token text, with the numeric IDs, that GitHub really sends), that it can write only where dbt writes, that the workflow has no pull-request trigger and uploads no files, and that the schedule starts after the top-up. Sixteen tests run the Athena comparison script against a fake AWS (the middle run is used, raw and curated take turns, different answers fail the run, an account number is never printed). They do not cover the live loads from the two APIs or the Kestra flow. GitHub Actions runs them on every push.

## What is not built yet

- The history backfill is complete (1,353 city-years, 11,861,136 rows). The S3 bucket and a cost alert are applied with Terraform (`infra/`). The Spark compaction job has run on the full lake. The Athena tables are applied. The raw and the curated table are measured in Athena (see above): the same answers, a full scan about 3 times faster, no change in the data scanned. The dbt models run on Athena (`dbt build` passes). The daily top-up runs in AWS (Lambda, started every day by EventBridge Scheduler, with an alarm): a first run loaded 123 cities and 14 days in 187 seconds, and Athena reads the result through `weather_recent`. The dbt models read `weather_recent` too and have a freshness test; this version passes on Athena (38 of 38). The scheduled dbt run in GitHub Actions and its deploy role are applied. A run started by hand is green (1 minute 29 seconds, including the dbt install). A run started by the schedule itself has not been seen yet. The dashboard is next. The year 2026 is not in the history yet: it can be loaded after about 8 January 2027, when its last days are available.
- The mandi source has returned only errors so far (HTTP 502 and timeouts since 2026-11-07), so there are no mandi rows and no mandi checks yet; its column names are unknown.
- The AI on-call agent (retrieval over run history and runbooks, a LangGraph agent, evaluations) is planned, not built. The MCP server is the layer it would use.
- Alerting when a run is green but wrong is only partly done: the freshness and completeness tests exist, and the workflow that runs dbt on a schedule is written, but it has not run in GitHub yet.
