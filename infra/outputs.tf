output "lake_bucket" {
  description = "Name of the S3 bucket for the lake."
  value       = aws_s3_bucket.lake.bucket
}

output "upload_command" {
  description = "Copy the lake to S3 (run from the project root)."
  value       = "aws s3 sync lake s3://${aws_s3_bucket.lake.bucket}/lake --exclude \"_quarantine/*\" --region ${var.region}"
}
