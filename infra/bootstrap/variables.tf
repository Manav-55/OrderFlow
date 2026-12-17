variable "region" {
  type = string
}

variable "project" {
  type    = string
  default = "orderflow"
}

variable "github_org" {
  description = "GitHub user or organisation that owns the repository."
  type        = string
}

variable "github_repo" {
  type    = string
  default = "orderflow"
}

variable "create_oidc_provider" {
  description = "Create the GitHub OIDC provider. An AWS account can have only one: set false if it already exists (for example from another project)."
  type        = bool
  default     = true
}

variable "environments" {
  description = "One deploy role is created per GitHub Environment."
  type        = set(string)
  default     = ["dev", "prod"]
}
