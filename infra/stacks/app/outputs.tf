output "web_url" {
  description = "Open this in a browser."
  value       = local.web_url
}

output "api_url" {
  value = aws_apigatewayv2_api.http.api_endpoint
}

output "user_pool_id" {
  value = aws_cognito_user_pool.main.id
}

output "web_client_id" {
  value = aws_cognito_user_pool_client.web.id
}

output "test_client_id" {
  description = "Only set when enable_test_client = true."
  value       = try(aws_cognito_user_pool_client.test[0].id, null)
}

output "table_name" {
  description = "Use with scripts/seed_inventory.py."
  value       = aws_dynamodb_table.main.name
}

output "event_bus_name" {
  value = aws_cloudwatch_event_bus.main.name
}

output "state_machine_arn" {
  value = aws_sfn_state_machine.order.arn
}

output "dashboard_url" {
  value = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards:name=${aws_cloudwatch_dashboard.main.dashboard_name}"
}

output "athena_workgroup" {
  value = try(aws_athena_workgroup.analytics[0].name, null)
}

output "dead_letter_queues" {
  description = "Inspect and redrive with docs/runbook-ops.md."
  value = {
    events        = aws_sqs_queue.events_dlq.url
    stream        = aws_sqs_queue.stream_dlq.url
    notifications = aws_sqs_queue.notifications_dlq.url
  }
}
