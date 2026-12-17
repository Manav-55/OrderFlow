output "state_bucket" {
  description = "Terraform state bucket. Set as the TF_STATE_BUCKET variable in GitHub and in your backend.hcl."
  value       = aws_s3_bucket.state.id
}

output "deploy_role_arns" {
  description = "One role per environment. Set each as the AWS_ROLE_ARN variable of the matching GitHub Environment."
  value       = { for env, role in aws_iam_role.deploy : env => role.arn }
}
