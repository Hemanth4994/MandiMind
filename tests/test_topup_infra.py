"""infra/topup.tf and the weather_recent table in infra/athena.tf must agree with the code they run.

Nobody can run Terraform in the tests (it needs an AWS account), so these tests read the .tf text.
They catch the quiet mistakes: a renamed environment variable, a wider permission, a retry setting
that is not zero, a table path that does not match the folder the code writes.
"""
import re
from datetime import date
from pathlib import Path

import pytest

import build_lambda as bl
import topup
from cities import city_list

INFRA = Path(__file__).resolve().parent.parent / "infra"
ROOT = INFRA.parent
TOPUP_TF = (INFRA / "topup.tf").read_text()
ATHENA_TF = (INFRA / "athena.tf").read_text()
VARIABLES_TF = (INFRA / "variables.tf").read_text()


def block(text, header):
    """The text of one block, from its header line to the matching closing brace."""
    start = text.index(header)
    depth, i = 0, text.index("{", start)
    for j in range(i, len(text)):
        depth += text[j] == "{"
        depth -= text[j] == "}"
        if depth == 0:
            return text[start:j + 1]
    raise AssertionError(f"no closing brace for {header}")


LAMBDA = block(TOPUP_TF, 'resource "aws_lambda_function" "topup"')
POLICY = block(TOPUP_TF, 'data "aws_iam_policy_document" "topup"')
SCHEDULE = block(TOPUP_TF, 'resource "aws_scheduler_schedule" "topup"')
ALARM = block(TOPUP_TF, 'resource "aws_cloudwatch_metric_alarm" "topup_errors"')
RECENT = block(ATHENA_TF, 'resource "aws_glue_catalog_table" "weather_recent"')


def number(text, name):
    return int(re.search(rf"\b{name}\s*=\s*(\d+)", text).group(1))


def test_the_handler_in_terraform_is_a_real_function():
    handler = re.search(r'handler\s*=\s*"([^"]+)"', LAMBDA).group(1)
    module, function = handler.split(".")
    assert module == "topup" and callable(getattr(topup, function))


def test_the_runtime_is_the_python_the_zip_was_built_for():
    assert re.search(rf'runtime\s*=\s*"python{re.escape(bl.PYTHON_VERSION)}"', LAMBDA)
    assert re.search(r'architectures\s*=\s*\["x86_64"\]', LAMBDA) and all("x86_64" in p for p in bl.PLATFORMS)


def test_the_zip_path_is_the_file_the_build_script_writes():
    assert '"${path.module}/../build/topup.zip"' in TOPUP_TF
    assert bl.DEFAULT_OUT.relative_to(bl.ROOT).as_posix() == "build/topup.zip"
    assert "build/" in (ROOT / ".gitignore").read_text().split()


def test_environment_variables_are_the_ones_the_code_reads():
    env = block(LAMBDA, "environment {")
    in_terraform = set(re.findall(r"\b([A-Z][A-Z_]+)\s*=", env))
    in_code = set(re.findall(r'os\.environ(?:\[|\.get\()\s*"([A-Z_]+)"', (ROOT / "pipelines" / "topup.py").read_text()))
    assert "LAKE_BUCKET" in in_terraform
    assert in_terraform <= in_code, f"terraform sets {in_terraform - in_code}, which the code never reads"


def test_the_pause_between_calls_in_terraform_is_a_number_the_code_accepts():
    assert float(re.search(r'PACE_SECONDS\s*=\s*"([\d.]+)"', LAMBDA).group(1)) >= 0


def test_the_time_limit_covers_all_cities_with_room_to_spare():
    """Estimate: 1.7 s of work per city, measured in a real run of 2 cities (it includes writing the files)."""
    pace = float(re.search(r'PACE_SECONDS\s*=\s*"([\d.]+)"', LAMBDA).group(1))
    estimate = len(city_list()) * (pace + 1.7)
    timeout = number(LAMBDA, "timeout")
    assert 1.5 * estimate <= timeout <= 900, f"estimate {estimate:.0f} s, timeout {timeout} s, Lambda maximum 900 s"


def test_the_function_can_only_write_under_lake_recent_and_its_own_logs():
    assert re.findall(r'"(s3:[^"]+)"', POLICY) == ["s3:PutObject"]
    s3_resources = re.findall(r'"\$\{aws_s3_bucket\.lake\.arn\}([^"]*)"', POLICY)
    assert s3_resources == [f"/{topup.PREFIX}/*"]
    assert not re.search(r'"\*"|s3:\*|logs:\*', POLICY)
    assert sorted(re.findall(r'"(logs:[^"]+)"', POLICY)) == ["logs:CreateLogStream", "logs:PutLogEvents"]


def test_the_scheduler_never_retries_because_a_retry_calls_the_api_123_times_again():
    assert number(block(SCHEDULE, "retry_policy {"), "maximum_retry_attempts") == 0
    invoke = block(TOPUP_TF, 'resource "aws_lambda_function_event_invoke_config" "topup"')
    assert number(invoke, "maximum_retry_attempts") == 1 and number(invoke, "maximum_event_age_in_seconds") <= 3600


def test_the_default_schedule_is_a_valid_cron_with_six_fields():
    default = re.search(r'variable "topup_schedule".*?default\s*=\s*"([^"]+)"', VARIABLES_TF, re.S).group(1)
    assert re.fullmatch(r"cron\((\S+ ){5}\S+\)", default)
    assert re.search(r"schedule_expression_timezone\s*=\s*var\.topup_timezone", SCHEDULE)


def test_the_schedule_can_be_paused_with_a_variable():
    assert 'var.topup_schedule_enabled ? "ENABLED" : "DISABLED"' in SCHEDULE


def test_the_alarm_watches_lambda_errors_of_this_function_and_sends_to_the_sns_topic():
    assert '"AWS/Lambda"' in ALARM and '"Errors"' in ALARM
    assert "aws_lambda_function.topup.function_name" in ALARM
    assert "aws_sns_topic.alerts.arn" in ALARM
    assert re.search(r'treat_missing_data\s*=\s*"notBreaching"', ALARM)


def test_the_email_subscription_is_skipped_when_no_email_is_set():
    sub = block(TOPUP_TF, 'resource "aws_sns_topic_subscription" "alerts_email"')
    assert re.search(r'count\s*=\s*var\.alert_email == "" \? 0 : 1', sub)
    assert re.search(r'protocol\s*=\s*"email"', sub)


def test_no_email_address_is_written_in_the_terraform_files():
    for tf in INFRA.glob("*.tf"):
        assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", tf.read_text()), tf.name


# ---- the weather_recent table ----
def test_the_recent_table_points_at_the_folder_the_code_writes():
    template = re.search(r'"storage.location.template"\s*=\s*"([^"]+)"', RECENT).group(1)
    assert template.endswith(f"/{topup.PREFIX}/{topup.TABLE}/obs_date=$${{obs_date}}/")
    key = topup.day_key(date(2026, 12, 10))
    assert key == "weather_hourly/obs_date=2026-12-10/data.parquet"
    location = re.search(r'location\s*=\s*"([^"]+)"', RECENT).group(1)
    assert location.endswith(f"/{topup.PREFIX}/{topup.TABLE}/")


def test_the_recent_table_reads_the_day_in_the_same_format_as_the_folder_name():
    assert re.search(r'"projection.obs_date.type"\s*=\s*"date"', RECENT)
    assert re.search(r'"projection.obs_date.format"\s*=\s*"yyyy-MM-dd"', RECENT)
    assert re.search(r'"projection.obs_date.interval.unit"\s*=\s*"DAYS"', RECENT)
    assert re.search(r'"projection.obs_date.range"\s*=\s*"\d{4}-\d{2}-\d{2},NOW"', RECENT)


def test_the_recent_table_has_the_day_as_partition_and_city_as_a_column():
    assert re.findall(r'partition_keys\s*\{\s*name\s*=\s*"([^"]+)"', RECENT) == ["obs_date"]
    assert "for_each = local.weather_columns" in RECENT
    assert re.search(r'columns\s*\{\s*name\s*=\s*"city"\s*type\s*=\s*"string"', RECENT)
