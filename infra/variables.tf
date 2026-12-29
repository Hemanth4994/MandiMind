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
