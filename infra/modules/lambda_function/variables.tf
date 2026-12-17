variable "name" {
  description = "Function name (also used for the log group and IAM role)."
  type        = string
}

variable "service_name" {
  description = "Value of POWERTOOLS_SERVICE_NAME: shows up as the 'service' field in logs and metrics."
  type        = string
}

variable "handler" {
  description = "Python handler, e.g. orderflow.handlers.orders_api.handler"
  type        = string
}

variable "package_path" {
  description = "Path to the zip built by scripts/package.py."
  type        = string
}

variable "description" {
  type    = string
  default = ""
}

variable "timeout" {
  type    = number
  default = 10
}

variable "memory_size" {
  type    = number
  default = 256
}

variable "environment" {
  description = "Environment variables for the function."
  type        = map(string)
  default     = {}
}

variable "policy_json" {
  description = "Extra least-privilege IAM policy (JSON) for this function. Logs and X-Ray are added automatically."
  type        = string
  default     = null
}

variable "log_retention_days" {
  type    = number
  default = 14
}
