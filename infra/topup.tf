# The daily top-up in the cloud:
#
#   EventBridge Scheduler (every day) -> Lambda "mandimind-topup" -> s3://<bucket>/lake_recent/
#   Lambda errors -> CloudWatch alarm -> SNS topic -> email
#
# Build the code first (it makes build/topup.zip; Terraform reads that file):
#   python infra/build_lambda.py
#
# The code is pipelines/topup.py. It writes nothing unless all cities pass all checks, and then it raises an error.
# A raised error is a failed Lambda run, and that is what the alarm watches.
#
# There is no alarm for "the Lambda did not run at all". A CloudWatch alarm for missing data fires by mistake right
# after it is created. The dbt freshness test (planned) will catch a silent stop: it fails when the newest day in
# weather_recent is too old.

locals {
  topup_name = "mandimind-topup"
  topup_zip  = "${path.module}/../build/topup.zip"
}

# --- logs -----------------------------------------------------------------------------------------------------

# Terraform owns the log group, so the logs expire after 30 days. Without this, Lambda makes a group that keeps logs forever.
resource "aws_cloudwatch_log_group" "topup" {
  name              = "/aws/lambda/${local.topup_name}"
  retention_in_days = 30
}

# --- the Lambda function --------------------------------------------------------------------------------------

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "topup" {
  name               = "${local.topup_name}-lambda"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

# The function may do two things only: write files under lake_recent/ and write its own log lines.
# It cannot read the bucket, delete anything, or touch lake/ or lake_curated/.
data "aws_iam_policy_document" "topup" {
  statement {
    sid       = "WriteRecentFiles"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.lake.arn}/lake_recent/*"]
  }

  statement {
    sid       = "WriteOwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.topup.arn}:*"]
  }
}

resource "aws_iam_role_policy" "topup" {
  name   = "write-recent-and-logs"
  role   = aws_iam_role.topup.id
  policy = data.aws_iam_policy_document.topup.json
}

# 600 seconds: 123 cities at about 1 s of pause plus 1 to 2 s of work each is about 5 minutes (an estimate from a
# real run of 2 cities). The limit for Lambda is 900. Memory 512 MB is plenty: the data is a few MB.
resource "aws_lambda_function" "topup" {
  function_name = local.topup_name
  description   = "Daily top-up: the newest weather days from Open-Meteo into s3://<bucket>/lake_recent/"
  role          = aws_iam_role.topup.arn
  runtime       = "python3.12"
  architectures = ["x86_64"]
  handler       = "topup.handler"
  timeout       = 600
  memory_size   = 512

  filename         = local.topup_zip
  source_code_hash = filebase64sha256(local.topup_zip)

  environment {
    variables = merge(
      {
        LAKE_BUCKET  = aws_s3_bucket.lake.bucket
        PACE_SECONDS = "1"
      },
      var.topup_exclude_cities == "" ? {} : { EXCLUDE_CITIES = var.topup_exclude_cities },
    )
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.topup.name
  }

  depends_on = [aws_iam_role_policy.topup]
}

# A run that fails is tried once more (the job is safe to repeat), and only within one hour.
resource "aws_lambda_function_event_invoke_config" "topup" {
  function_name                = aws_lambda_function.topup.function_name
  maximum_retry_attempts       = 1
  maximum_event_age_in_seconds = 3600
}

# --- the daily schedule ---------------------------------------------------------------------------------------

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "topup_scheduler" {
  name               = "${local.topup_name}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

data "aws_iam_policy_document" "topup_scheduler" {
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.topup.arn]
  }
}

resource "aws_iam_role_policy" "topup_scheduler" {
  name   = "invoke-topup"
  role   = aws_iam_role.topup_scheduler.id
  policy = data.aws_iam_policy_document.topup_scheduler.json
}

resource "aws_scheduler_schedule" "topup" {
  name                         = "${local.topup_name}-daily"
  description                  = "Start the daily top-up"
  schedule_expression          = var.topup_schedule
  schedule_expression_timezone = var.topup_timezone
  state                        = var.topup_schedule_enabled ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.topup.arn
    role_arn = aws_iam_role.topup_scheduler.arn
    input    = jsonencode({})

    # Zero on purpose. The default is to retry for 24 hours (up to 185 tries). Each try would call the API 123 times
    # and could use up the daily limit. A failed run is tried once more by the Lambda setting above, and that is all.
    retry_policy {
      maximum_retry_attempts = 0
    }
  }
}

# --- the alarm ------------------------------------------------------------------------------------------------

resource "aws_sns_topic" "alerts" {
  name = "mandimind-alerts"
}

# The first email contains a link "Confirm subscription". Nothing is sent to you until you click it.
resource "aws_sns_topic_subscription" "alerts_email" {
  count = var.alert_email == "" ? 0 : 1

  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_cloudwatch_metric_alarm" "topup_errors" {
  alarm_name        = "${local.topup_name}-errors"
  alarm_description = "The daily top-up failed. Read why: aws logs tail ${aws_cloudwatch_log_group.topup.name} --since 2h --region ${var.region}"

  namespace   = "AWS/Lambda"
  metric_name = "Errors"
  dimensions  = { FunctionName = aws_lambda_function.topup.function_name }

  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  alarm_actions = [aws_sns_topic.alerts.arn]
}
