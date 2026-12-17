variable "region" {
  type = string
}

variable "project" {
  type    = string
  default = "orderflow"
}

variable "environment" {
  description = "dev or prod. Each environment has its own state file and its own set of resources."
  type        = string

  validation {
    condition     = contains(["dev", "prod"], var.environment)
    error_message = "environment must be dev or prod."
  }
}

variable "package_path" {
  description = "Path to the Lambda zip built by scripts/package.py."
  type        = string
  default     = "../../../build/orderflow.zip"
}

variable "app_version" {
  description = "Build identifier (git SHA in CI). Returned by /health so you can see what is deployed."
  type        = string
  default     = "dev"
}

variable "notification_email" {
  description = "Order confirmation emails are sent here (leave empty to skip the subscription). AWS sends a confirmation link you must click."
  type        = string
  default     = ""
}

variable "alarm_email" {
  description = "CloudWatch alarm emails are sent here (leave empty to skip the subscription)."
  type        = string
  default     = ""
}

variable "enable_test_client" {
  description = "Create a second Cognito app client that allows USER_PASSWORD_AUTH. For automated end-to-end tests only: keep false in prod."
  type        = bool
  default     = false
}

variable "enable_analytics" {
  description = "Stream every domain event to S3 and query it with Athena."
  type        = bool
  default     = true
}

variable "extra_callback_urls" {
  description = "Extra allowed OAuth redirect URLs, for example a local dev server."
  type        = list(string)
  default     = ["http://localhost:8000/"]
}

variable "deletion_protection" {
  description = "Protect the tables and the user pool from deletion and keep the buckets when destroying. Defaults to on for prod, off for dev. Set false (and apply) before destroying prod."
  type        = bool
  default     = null
}

variable "log_retention_days" {
  type    = number
  default = 14
}

variable "lambda_memory_mb" {
  type    = number
  default = 256
}

variable "payment_limit_cents" {
  description = "The simulated payment provider declines orders above this amount."
  type        = number
  default     = 100000
}

variable "api_throttle_rate" {
  description = "Sustained requests per second allowed on the API."
  type        = number
  default     = 10
}

variable "api_throttle_burst" {
  type    = number
  default = 20
}
