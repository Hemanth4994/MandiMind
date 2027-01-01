output "lake_bucket" {
  description = "Name of the S3 bucket for the lake."
  value       = aws_s3_bucket.lake.bucket
}

output "upload_command" {
  description = "Copy the lake to S3 (run from the project root)."
  value       = "aws s3 sync lake s3://${aws_s3_bucket.lake.bucket}/lake --exclude \"_quarantine/*\" --region ${var.region}"
}

output "athena_workgroup" {
  description = "Athena workgroup to select in the console (or pass to the CLI)."
  value       = aws_athena_workgroup.lake.name
}

output "athena_repair_command" {
  description = "Register the partitions of the raw table after each upload of new city-years."
  value       = "aws athena start-query-execution --query-string \"MSCK REPAIR TABLE mandimind.weather_raw\" --work-group ${aws_athena_workgroup.lake.name} --region ${var.region}"
}

output "topup_function" {
  description = "Name of the daily top-up Lambda function."
  value       = aws_lambda_function.topup.function_name
}

output "topup_run_command" {
  description = "Start one top-up now (it runs in the background; the command returns at once with StatusCode 202)."
  value       = "aws lambda invoke --function-name ${aws_lambda_function.topup.function_name} --invocation-type Event --region ${var.region} topup_response.json"
}

output "topup_logs_command" {
  description = "Show the log lines of the top-up (press Ctrl+C to stop)."
  value       = "aws logs tail ${aws_cloudwatch_log_group.topup.name} --since 30m --follow --region ${var.region}"
}

# Marked sensitive: the role name contains the account number, so it stays out of the plan and apply text.
# Copy it into the GitHub secret AWS_DBT_ROLE_ARN with:  terraform output -raw github_dbt_role_arn
output "github_dbt_role_arn" {
  description = "Role that the daily GitHub Actions dbt run assumes. Put it in the GitHub secret AWS_DBT_ROLE_ARN."
  value       = aws_iam_role.github_dbt.arn
  sensitive   = true
}
