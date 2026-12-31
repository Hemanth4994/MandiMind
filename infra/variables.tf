variable "region" {
  description = "AWS region. This account uses one region only."
  type        = string
  default     = "ap-southeast-2"

  validation {
    condition     = var.region == "ap-southeast-2"
    error_message = "MandiMind uses ap-southeast-2 (Sydney) only."
  }
}

variable "alert_email" {
  description = "Email for the cost alerts. Leave empty to skip the budget."
  type        = string
  default     = ""
}

variable "budget_usd" {
  description = "Monthly usage budget in USD, counted BEFORE credits."
  type        = number
  default     = 5
}

variable "topup_schedule" {
  description = "When the daily top-up runs (EventBridge Scheduler cron, in the time zone below)."
  type        = string
  default     = "cron(0 6 * * ? *)"
}

variable "topup_timezone" {
  description = "Time zone of topup_schedule."
  type        = string
  default     = "Asia/Kolkata"
}

variable "topup_schedule_enabled" {
  description = "Set to false to pause the daily top-up (for example while the history backfill uses the API limit)."
  type        = bool
  default     = true
}

variable "topup_exclude_cities" {
  description = "City names (slugs) the top-up leaves out, comma separated, for example \"pune,jaipur\". Empty means all cities."
  type        = string
  default     = ""
}
