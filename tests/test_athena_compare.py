"""athena_compare: reads compare.sql, runs each query on both tables through the AWS CLI, keeps the middle run and checks the answers."""
import json
import subprocess

import pytest

import athena_compare as ac

REAL_SQL = ac.SQL_FILE.read_text(encoding="utf-8")


class FakeAthena:
    """A stand-in for `aws`: answers start-query-execution, get-query-execution and get-query-results."""

    def __init__(self, engine_ms=None, scanned=None, answer=None, states=("SUCCEEDED",)):
        self.calls, self.sql_by_id, self.runs_by_table = [], {}, {"raw": 0, "curated": 0}
        self.engine_ms = engine_ms or (lambda table, n: 1000 if table == "raw" else 400)
        self.scanned = scanned or (lambda table: 100_000_000 if table == "raw" else 40_000_000)
        self.answer = answer or (lambda table, sql: [["2025", "1", "20.5"]])
        self.states = list(states)
        self.run_of = {}

    @staticmethod
    def _table(sql):
        return "raw" if "weather_raw" in sql else "curated"

    def __call__(self, args):
        self.calls.append(args)
        command = args[1]
        if command == "start-query-execution":
            sql = args[args.index("--query-string") + 1]
            query_id = f"id{len(self.sql_by_id) + 1}"
            self.sql_by_id[query_id] = sql
            table = self._table(sql)
            self.runs_by_table[table] += 1
            self.run_of[query_id] = (self.runs_by_table[table] - 1) % 3 + 1      # run 1, 2 or 3 of the current question
            return query_id + "\n"
        query_id = args[args.index("--query-execution-id") + 1]
        sql = self.sql_by_id[query_id]
        table = self._table(sql)
        if command == "get-query-execution":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            info = {"Status": {"State": state, "StateChangeReason": "SYNTAX_ERROR for account 123456789012"},
                    "Statistics": {"DataScannedInBytes": self.scanned(table),
                                   "EngineExecutionTimeInMillis": self.engine_ms(table, self.run_of[query_id]),
                                   "TotalExecutionTimeInMillis": 5000}}
            return json.dumps({"QueryExecution": info})
        assert command == "get-query-results"
        rows = [["year", "n_rows", "avg_temp"]] + self.answer(table, sql)
        return json.dumps({"ResultSet": {"Rows": [{"Data": [{"VarCharValue": c} for c in r]} for r in rows]}})


def executed_tables(fake):
    return [fake._table(fake.sql_by_id[k]) for k in fake.sql_by_id]


# ---- the SQL file ----
def test_the_file_has_three_questions_each_on_both_tables():
    queries = ac.parse_queries(REAL_SQL)
    assert [(q["scenario"], q["table"]) for q in queries] == [
        ("All data", "raw"), ("All data", "curated"),
        ("One year", "raw"), ("One year", "curated"),
        ("One city and year", "raw"), ("One city and year", "curated")]
    assert all("\n" not in q["sql"] and not q["sql"].endswith(";") for q in queries)
    assert "mandimind.weather_curated" in queries[1]["sql"] and "city = 'pune'" in queries[5]["sql"]


def test_a_query_without_a_semicolon_is_an_error():
    with pytest.raises(ValueError, match="no ';'"):
        ac.parse_queries("-- 1. x\nSELECT 1 FROM mandimind.weather_raw")


def test_a_query_on_another_table_is_an_error():
    with pytest.raises(ValueError, match="neither"):
        ac.parse_queries("-- 1. x\nSELECT 1 FROM mandimind.other;")


# ---- one query ----
def test_a_query_runs_in_the_workgroup_and_its_numbers_are_read_back():
    fake = FakeAthena()
    result = ac.run_query("SELECT 1", "mandimind", "ap-southeast-2", fake, sleep=lambda s: None)
    start = fake.calls[0]
    assert start[:2] == ["athena", "start-query-execution"]
    assert start[start.index("--work-group") + 1] == "mandimind"
    assert start[start.index("--region") + 1] == "ap-southeast-2"
    assert result == {"id": "id1", "scanned_bytes": 40_000_000, "engine_ms": 400, "total_ms": 5000}


def test_the_answer_is_read_without_the_row_of_column_names():
    fake = FakeAthena(answer=lambda table, sql: [["2024", "7", "19.0"], ["2025", "9", "21.0"]])
    done = ac.run_query("SELECT 1 FROM mandimind.weather_raw", "mandimind", "r", fake, sleep=lambda s: None)
    assert ac.result_rows(done["id"], "r", fake) == [["2024", "7", "19.0"], ["2025", "9", "21.0"]]


def test_it_waits_while_the_query_is_queued_or_running():
    fake, waits = FakeAthena(states=("QUEUED", "RUNNING", "SUCCEEDED")), []
    ac.run_query("SELECT 1", "mandimind", "r", fake, sleep=waits.append)
    assert waits == [1, 1]


def test_a_failed_query_raises_and_the_message_hides_the_account_number():
    fake = FakeAthena(states=("FAILED",))
    with pytest.raises(ac.QueryFailed) as e:
        ac.run_query("SELECT 1", "mandimind", "r", fake, sleep=lambda s: None)
    assert "123456789012" not in str(e.value) and "<ACCOUNT>" in str(e.value)


def test_it_gives_up_when_the_query_never_finishes():
    fake = FakeAthena(states=("RUNNING",))
    with pytest.raises(ac.QueryFailed, match="did not finish"):
        ac.run_query("SELECT 1", "mandimind", "r", fake, sleep=lambda s: None, max_polls=3)


def test_an_aws_error_hides_the_account_number(monkeypatch):
    def boom(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 255, "", "AccessDenied for arn:aws:iam::123456789012:role/x")
    monkeypatch.setattr(ac.subprocess, "run", boom)
    with pytest.raises(ac.AwsError) as e:
        ac.aws_cli(["athena", "list-work-groups"])
    assert "123456789012" not in str(e.value) and "<ACCOUNT>" in str(e.value)


# ---- the whole comparison ----
def run_main(tmp_path, fake, *extra):
    lines, out_file = [], tmp_path / "results.md"
    code = ac.main(["--out", str(out_file), *extra], aws=fake, sleep=lambda s: None, out=lines.append)
    return code, out_file, "\n".join(lines)


def test_each_query_runs_three_times_and_raw_and_curated_take_turns(tmp_path):
    fake = FakeAthena()
    code, _, _ = run_main(tmp_path, fake)
    assert code == 0 and len(fake.sql_by_id) == 18
    assert executed_tables(fake) == ["raw", "curated"] * 9


def test_the_middle_run_is_used_not_the_first_or_the_average(tmp_path):
    times = {1: 900, 2: 100, 3: 300}                       # the middle value is 300; the average is 433
    fake = FakeAthena(engine_ms=lambda table, n: times[n] if table == "raw" else 50)
    code, out_file, _ = run_main(tmp_path, fake)
    text = out_file.read_bytes().decode("utf-8")
    assert "| 300 | 50 | -83% |" in text


def test_the_table_shows_megabytes_and_the_change(tmp_path):
    fake = FakeAthena()                                      # raw 100 MB, curated 40 MB; raw 1000 ms, curated 400 ms
    _, out_file, shown = run_main(tmp_path, fake)
    text = out_file.read_bytes().decode("utf-8")
    assert "| All data | 100.00 | 40.00 | -60% | 1000 | 400 | -60% | yes |" in text
    assert "Every value is the middle of 3 runs" in text and "All runs" in text
    assert text in shown + "\n" or text.strip() in shown


def test_different_answers_fail_the_run_and_are_flagged(tmp_path):
    fake = FakeAthena(answer=lambda table, sql: [["2025", "1", "20.5" if table == "raw" else "20.6"]])
    code, out_file, shown = run_main(tmp_path, fake)
    assert code == 1 and "| NO |" in out_file.read_bytes().decode("utf-8") and "different answers" in shown


def test_the_result_file_has_no_account_number(tmp_path):
    _, out_file, shown = run_main(tmp_path, FakeAthena())
    assert "123456789012" not in out_file.read_bytes().decode("utf-8") + shown


def test_a_failed_query_stops_with_code_2_and_writes_no_file(tmp_path):
    code, out_file, shown = run_main(tmp_path, FakeAthena(states=("FAILED",)))
    assert code == 2 and shown.startswith("stopped:") and not out_file.exists()


def test_dry_run_shows_the_six_queries_and_calls_nothing(tmp_path):
    fake = FakeAthena()
    code, out_file, shown = run_main(tmp_path, fake, "--dry-run")
    assert code == 0 and fake.calls == [] and not out_file.exists()
    assert shown.count("[") == 6 and "[One year | curated]" in shown
