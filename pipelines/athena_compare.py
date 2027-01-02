"""Run the raw-versus-curated Athena comparison and write the measured numbers.

    python pipelines/athena_compare.py [--runs 3] [--dry-run]

`sql/athena/compare.sql` holds three questions. Each one is asked of `weather_raw` (1,353 small files) and of
`weather_curated` (the Spark output, one file per year). This script runs every query `--runs` times through the AWS CLI
(so it uses your `aws login` session), reads "Data scanned" and the run time from Athena and keeps the middle value.
It also checks that both tables give the same answer. The result goes to `sql/athena/compare_results.md`.
Use those numbers, and only those, in the README and on a resume.
"""
import argparse
import json
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SQL_FILE = ROOT / "sql" / "athena" / "compare.sql"
OUT_FILE = ROOT / "sql" / "athena" / "compare_results.md"


class AwsError(RuntimeError):
    """The aws command failed."""


class QueryFailed(RuntimeError):
    """Athena stopped the query or it did not finish in time."""


def _mask(text):
    """An AWS error can contain the account number. It must never be printed."""
    return re.sub(r"\b\d{12}\b", "<ACCOUNT>", text)


def aws_cli(args):
    """Run `aws <args>` and return what it prints."""
    try:
        done = subprocess.run(["aws", *args], capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        raise AwsError("the aws command was not found: install the AWS CLI and run `aws login`") from None
    if done.returncode != 0:
        message = (done.stderr or done.stdout).strip() or f"exit code {done.returncode}"
        raise AwsError(_mask(message)[:300])
    return done.stdout


def parse_queries(text):
    """The queries of compare.sql, in file order: [{'scenario', 'table' (raw or curated), 'sql'}]."""
    queries, scenario, lines = [], "", []
    for line in text.splitlines():
        line = line.strip()
        heading = re.match(r"--\s*\d+\.\s*(.+)$", line)
        if heading:
            scenario = heading.group(1).strip()
            continue
        if not line or line.startswith("--"):
            continue
        lines.append(line)
        if line.endswith(";"):
            sql = " ".join(lines).rstrip(";").strip()
            lines = []
            if "weather_raw" in sql:
                table = "raw"
            elif "weather_curated" in sql:
                table = "curated"
            else:
                raise ValueError(f"a query uses neither weather_raw nor weather_curated: {sql[:60]}")
            queries.append({"scenario": scenario, "table": table, "sql": sql})
    if lines:
        raise ValueError("the last query in compare.sql has no ';' at the end")
    return queries


def run_query(sql, workgroup, region, aws=aws_cli, sleep=time.sleep, max_polls=180):
    """Start one query, wait for it and return what Athena measured."""
    query_id = aws(["athena", "start-query-execution", "--query-string", sql, "--work-group", workgroup,
                    "--region", region, "--query", "QueryExecutionId", "--output", "text"]).strip()
    for _ in range(max_polls):
        info = json.loads(aws(["athena", "get-query-execution", "--query-execution-id", query_id,
                               "--region", region, "--output", "json"]))["QueryExecution"]
        state = info["Status"]["State"]
        if state == "SUCCEEDED":
            stats = info["Statistics"]
            engine = int(stats["EngineExecutionTimeInMillis"])
            return {"id": query_id, "scanned_bytes": int(stats["DataScannedInBytes"]), "engine_ms": engine,
                    "total_ms": int(stats.get("TotalExecutionTimeInMillis", engine))}
        if state in ("FAILED", "CANCELLED"):
            raise QueryFailed(_mask(info["Status"].get("StateChangeReason", state)))
        sleep(1)
    raise QueryFailed(f"the query did not finish after {max_polls} checks")


def result_rows(query_id, region, aws=aws_cli):
    """The answer of a finished query, without the row that holds the column names."""
    data = json.loads(aws(["athena", "get-query-results", "--query-execution-id", query_id,
                           "--region", region, "--output", "json"]))
    rows = [[cell.get("VarCharValue", "") for cell in row["Data"]] for row in data["ResultSet"]["Rows"]]
    return rows[1:]


def _middle(values):
    return statistics.median(values)


def compare(queries, runs, workgroup, region, aws=aws_cli, sleep=time.sleep, log=print):
    """Run each question on both tables `runs` times, raw and curated one after the other, and summarise."""
    order = list(dict.fromkeys(q["scenario"] for q in queries))
    results = []
    for name in order:
        sql = {q["table"]: q["sql"] for q in queries if q["scenario"] == name}
        if set(sql) != {"raw", "curated"}:
            raise ValueError(f"the question '{name}' needs one query for each table")
        measured = {"raw": [], "curated": []}
        answers = {}
        for run in range(1, runs + 1):
            for table in ("raw", "curated"):
                one = run_query(sql[table], workgroup, region, aws, sleep)
                measured[table].append(one)
                answers.setdefault(table, result_rows(one["id"], region, aws))
                log(f"{name} | {table} | run {run}: {one['scanned_bytes'] / 1e6:.2f} MB scanned, "
                    f"{one['engine_ms']} ms engine time")
        summary = {"scenario": name, "same_answer": answers["raw"] == answers["curated"], "answer": answers["raw"]}
        for table, items in measured.items():
            summary[table] = {"runs": items,
                              "scanned_bytes": _middle([i["scanned_bytes"] for i in items]),
                              "engine_ms": _middle([i["engine_ms"] for i in items]),
                              "total_ms": _middle([i["total_ms"] for i in items])}
        results.append(summary)
    return results


def _change(raw, curated):
    if not raw:
        return "n/a"
    return f"{(curated - raw) / raw * 100:+.0f}%"


def to_markdown(results, runs, workgroup, today=None):
    today = today or datetime.now(timezone.utc).date().isoformat()
    out = [f"# Athena: raw table against curated table ({today})", "",
           f"Measured by `python pipelines/athena_compare.py` in the workgroup `{workgroup}`. "
           f"Every value is the middle of {runs} runs. A change below 0% means the curated table is better.", "",
           "| Question | Data scanned raw (MB) | Data scanned curated (MB) | Change | "
           "Engine time raw (ms) | Engine time curated (ms) | Change | Same answer |",
           "|---|---|---|---|---|---|---|---|"]
    for r in results:
        raw, cur = r["raw"], r["curated"]
        out.append(f"| {r['scenario']} | {raw['scanned_bytes'] / 1e6:.2f} | {cur['scanned_bytes'] / 1e6:.2f} | "
                   f"{_change(raw['scanned_bytes'], cur['scanned_bytes'])} | {raw['engine_ms']:.0f} | "
                   f"{cur['engine_ms']:.0f} | {_change(raw['engine_ms'], cur['engine_ms'])} | "
                   f"{'yes' if r['same_answer'] else 'NO'} |")
    out += ["", "## All runs (engine time in ms)", "", "| Question | Table | " +
            " | ".join(f"Run {i}" for i in range(1, runs + 1)) + " |", "|---|---|" + "---|" * runs]
    for r in results:
        for table in ("raw", "curated"):
            out.append(f"| {r['scenario']} | {table} | " + " | ".join(str(i["engine_ms"]) for i in r[table]["runs"]) + " |")
    return "\n".join(out) + "\n"


def main(argv=None, aws=aws_cli, sleep=time.sleep, out=print):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--runs", type=int, default=3, help="how often each query runs (default 3)")
    p.add_argument("--workgroup", default="mandimind")
    p.add_argument("--region", default="ap-southeast-2")
    p.add_argument("--sql", default=str(SQL_FILE))
    p.add_argument("--out", default=str(OUT_FILE))
    p.add_argument("--dry-run", action="store_true", help="show the queries and call nothing")
    args = p.parse_args(argv)

    queries = parse_queries(Path(args.sql).read_text(encoding="utf-8"))
    if args.dry_run:
        for q in queries:
            out(f"[{q['scenario']} | {q['table']}] {q['sql']}")
        return 0
    try:
        results = compare(queries, args.runs, args.workgroup, args.region, aws, sleep, out)
    except (AwsError, QueryFailed) as e:
        out(f"stopped: {e}")
        return 2
    text = to_markdown(results, args.runs, args.workgroup)
    Path(args.out).write_bytes(text.encode("utf-8"))
    out("")
    out(text)
    if not all(r["same_answer"] for r in results):
        out("WARNING: the two tables gave different answers. Do not use these numbers.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
