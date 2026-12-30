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

