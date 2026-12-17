# ---------------------------------------------------------------------------
# Lambda functions. One zip, seven entry points, seven separate least-privilege roles.
# ---------------------------------------------------------------------------
locals {
  common_env = {
    TABLE_NAME                   = aws_dynamodb_table.main.name
    EVENT_BUS_NAME               = aws_cloudwatch_event_bus.main.name
    POWERTOOLS_METRICS_NAMESPACE = "OrderFlow"
    POWERTOOLS_LOG_LEVEL         = local.is_prod ? "INFO" : "DEBUG"
    APP_VERSION                  = var.app_version
    PAYMENT_LIMIT_CENTS          = tostring(var.payment_limit_cents)
  }

  table_arn = aws_dynamodb_table.main.arn
}

# ---- IAM: exactly what each function does, nothing more -------------------------------------
data "aws_iam_policy_document" "api" {
  statement {
    sid       = "ReadOrdersAndStock"
    actions   = ["dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query", "dynamodb:PutItem"]
    resources = [local.table_arn, "${local.table_arn}/index/GSI1"]
  }

  statement {
    sid       = "IdempotencyRecords"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"]
    resources = [aws_dynamodb_table.idempotency.arn]
  }
}

data "aws_iam_policy_document" "stream_publisher" {
  statement {
    sid       = "ReadTheStream"
    actions   = ["dynamodb:DescribeStream", "dynamodb:GetRecords", "dynamodb:GetShardIterator", "dynamodb:ListStreams"]
    resources = [aws_dynamodb_table.main.stream_arn]
  }

  statement {
    sid       = "PublishDomainEvents"
    actions   = ["events:PutEvents"]
    resources = [aws_cloudwatch_event_bus.main.arn]
  }

  statement {
    sid       = "SendFailedBatchesToTheDeadLetterQueue"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.stream_dlq.arn]
  }
}

data "aws_iam_policy_document" "reserve_inventory" {
  statement {
    sid       = "ReadOrderAndTakeStock"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [local.table_arn]
  }
}

data "aws_iam_policy_document" "release_inventory" {
  statement {
    sid       = "ReadOrderAndReturnStock"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"]
    resources = [local.table_arn]
  }
}

data "aws_iam_policy_document" "process_payment" {
  statement {
    sid       = "ReadOrderAndRecordPayment"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [local.table_arn]
  }
}

data "aws_iam_policy_document" "update_order_status" {
  statement {
    sid       = "ReadOrderAndSetStatus"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [local.table_arn]
  }
}

data "aws_iam_policy_document" "notifier" {
  statement {
    sid       = "DrainTheQueue"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
    resources = [aws_sqs_queue.notifications.arn]
  }

  statement {
    sid       = "SendNotification"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.notifications.arn]
  }
}

# ---- the functions --------------------------------------------------------------------------
module "fn_api" {
  source = "../../modules/lambda_function"

  name               = "${local.name}-api"
  service_name       = "orderflow-api"
  description        = "HTTP API: place and read orders"
  handler            = "orderflow.handlers.orders_api.handler"
  package_path       = var.package_path
  memory_size        = var.lambda_memory_mb
  timeout            = 10
  log_retention_days = var.log_retention_days
  policy_json        = data.aws_iam_policy_document.api.json
  environment        = merge(local.common_env, { IDEMPOTENCY_TABLE = aws_dynamodb_table.idempotency.name })
}

module "fn_stream_publisher" {
  source = "../../modules/lambda_function"

  name               = "${local.name}-stream-publisher"
  service_name       = "orderflow-stream-publisher"
  description        = "Outbox: turns order changes from DynamoDB Streams into EventBridge events"
  handler            = "orderflow.handlers.stream_publisher.handler"
  package_path       = var.package_path
  memory_size        = var.lambda_memory_mb
  timeout            = 30
  log_retention_days = var.log_retention_days
  policy_json        = data.aws_iam_policy_document.stream_publisher.json
  environment        = local.common_env
}

module "fn_reserve_inventory" {
  source = "../../modules/lambda_function"

  name               = "${local.name}-reserve-inventory"
  service_name       = "orderflow-reserve-inventory"
  description        = "Saga step: reserve stock"
  handler            = "orderflow.handlers.saga.reserve_inventory"
  package_path       = var.package_path
  memory_size        = var.lambda_memory_mb
  timeout            = 15
  log_retention_days = var.log_retention_days
  policy_json        = data.aws_iam_policy_document.reserve_inventory.json
  environment        = local.common_env
}

module "fn_process_payment" {
  source = "../../modules/lambda_function"

  name               = "${local.name}-process-payment"
  service_name       = "orderflow-process-payment"
  description        = "Saga step: charge the customer (simulated provider)"
  handler            = "orderflow.handlers.saga.process_payment"
  package_path       = var.package_path
  memory_size        = var.lambda_memory_mb
  timeout            = 15
  log_retention_days = var.log_retention_days
  policy_json        = data.aws_iam_policy_document.process_payment.json
  environment        = local.common_env
}

module "fn_release_inventory" {
  source = "../../modules/lambda_function"

  name               = "${local.name}-release-inventory"
  service_name       = "orderflow-release-inventory"
  description        = "Saga compensation: return reserved stock"
  handler            = "orderflow.handlers.saga.release_inventory"
  package_path       = var.package_path
  memory_size        = var.lambda_memory_mb
  timeout            = 15
  log_retention_days = var.log_retention_days
  policy_json        = data.aws_iam_policy_document.release_inventory.json
  environment        = local.common_env
}

module "fn_update_order_status" {
  source = "../../modules/lambda_function"

  name               = "${local.name}-update-order-status"
  service_name       = "orderflow-update-order-status"
  description        = "Saga step: mark the order CONFIRMED or FAILED"
  handler            = "orderflow.handlers.saga.update_order_status"
  package_path       = var.package_path
  memory_size        = var.lambda_memory_mb
  timeout            = 15
  log_retention_days = var.log_retention_days
  policy_json        = data.aws_iam_policy_document.update_order_status.json
  environment        = local.common_env
}

module "fn_notifier" {
  source = "../../modules/lambda_function"

  name               = "${local.name}-notifier"
  service_name       = "orderflow-notifier"
  description        = "Sends order outcome notifications"
  handler            = "orderflow.handlers.notifier.handler"
  package_path       = var.package_path
  memory_size        = var.lambda_memory_mb
  timeout            = 30
  log_retention_days = var.log_retention_days
  policy_json        = data.aws_iam_policy_document.notifier.json
  environment        = merge(local.common_env, { NOTIFICATION_TOPIC_ARN = aws_sns_topic.notifications.arn })
}

# Handy for the alarms and the dashboard
locals {
  functions = {
    api                 = module.fn_api.name
    stream-publisher    = module.fn_stream_publisher.name
    reserve-inventory   = module.fn_reserve_inventory.name
    process-payment     = module.fn_process_payment.name
    release-inventory   = module.fn_release_inventory.name
    update-order-status = module.fn_update_order_status.name
    notifier            = module.fn_notifier.name
  }
}
