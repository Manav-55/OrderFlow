# ---------------------------------------------------------------------------
# Event backbone: DynamoDB Stream -> publisher Lambda -> EventBridge bus -> consumers
#   OrderPlaced                    -> Step Functions workflow (the saga)
#   OrderConfirmed / OrderFailed   -> SQS -> notifier Lambda -> SNS email
#   every order event              -> Firehose -> S3 -> Athena (analytics)
# ---------------------------------------------------------------------------
resource "aws_cloudwatch_event_bus" "main" {
  name = local.name
}

# Keep 7 days of events so a bug in a consumer can be fixed and the events replayed
resource "aws_cloudwatch_event_archive" "main" {
  name             = "${local.name}-archive"
  event_source_arn = aws_cloudwatch_event_bus.main.arn
  retention_days   = 7
}

# ---- dead-letter queues ---------------------------------------------------------------------
resource "aws_sqs_queue" "events_dlq" {
  name                      = "${local.name}-events-dlq"
  message_retention_seconds = 1209600 # 14 days
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "stream_dlq" {
  name                      = "${local.name}-stream-dlq"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "notifications_dlq" {
  name                      = "${local.name}-notifications-dlq"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "notifications" {
  name                       = "${local.name}-notifications"
  visibility_timeout_seconds = 180 # 6x the notifier timeout, as AWS recommends for Lambda consumers
  sqs_managed_sse_enabled    = true

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.notifications_dlq.arn
    maxReceiveCount     = 3
  })
}

# ---- notifications --------------------------------------------------------------------------
resource "aws_sns_topic" "notifications" {
  name = "${local.name}-notifications"
}

resource "aws_sns_topic_subscription" "notification_email" {
  count = var.notification_email == "" ? 0 : 1

  topic_arn = aws_sns_topic.notifications.arn
  protocol  = "email"
  endpoint  = var.notification_email
}

# ---- rules ----------------------------------------------------------------------------------
resource "aws_cloudwatch_event_rule" "order_placed" {
  name           = "${local.name}-order-placed"
  event_bus_name = aws_cloudwatch_event_bus.main.name

  event_pattern = jsonencode({
    source        = ["orderflow.orders"]
    "detail-type" = ["OrderPlaced"]
  })
}

resource "aws_cloudwatch_event_rule" "order_outcome" {
  name           = "${local.name}-order-outcome"
  event_bus_name = aws_cloudwatch_event_bus.main.name

  event_pattern = jsonencode({
    source        = ["orderflow.orders"]
    "detail-type" = ["OrderConfirmed", "OrderFailed"]
  })
}

resource "aws_cloudwatch_event_rule" "analytics" {
  count = var.enable_analytics ? 1 : 0

  name           = "${local.name}-analytics"
  event_bus_name = aws_cloudwatch_event_bus.main.name

  event_pattern = jsonencode({
    source = ["orderflow.orders"]
  })
}

# ---- targets --------------------------------------------------------------------------------
data "aws_iam_policy_document" "events_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "events_start_workflow" {
  statement {
    actions   = ["states:StartExecution"]
    resources = [aws_sfn_state_machine.order.arn]
  }
}

resource "aws_iam_role" "events_to_workflow" {
  name               = "${local.name}-events-to-workflow"
  assume_role_policy = data.aws_iam_policy_document.events_assume.json
}

resource "aws_iam_role_policy" "events_to_workflow" {
  name   = "start-workflow"
  role   = aws_iam_role.events_to_workflow.id
  policy = data.aws_iam_policy_document.events_start_workflow.json
}

resource "aws_cloudwatch_event_target" "start_workflow" {
  rule           = aws_cloudwatch_event_rule.order_placed.name
  event_bus_name = aws_cloudwatch_event_bus.main.name
  target_id      = "order-workflow"
  arn            = aws_sfn_state_machine.order.arn
  role_arn       = aws_iam_role.events_to_workflow.arn

  # The workflow input is just the event's detail: {orderId, userId, status, total, items}
  input_path = "$.detail"

  retry_policy {
    maximum_retry_attempts       = 5
    maximum_event_age_in_seconds = 3600
  }

  dead_letter_config {
    arn = aws_sqs_queue.events_dlq.arn
  }
}

resource "aws_cloudwatch_event_target" "notify" {
  rule           = aws_cloudwatch_event_rule.order_outcome.name
  event_bus_name = aws_cloudwatch_event_bus.main.name
  target_id      = "notifications-queue"
  arn            = aws_sqs_queue.notifications.arn

  retry_policy {
    maximum_retry_attempts       = 5
    maximum_event_age_in_seconds = 3600
  }

  dead_letter_config {
    arn = aws_sqs_queue.events_dlq.arn
  }
}

# ---- queue policies: only these rules may write to these queues --------------------------------
data "aws_iam_policy_document" "notifications_queue" {
  statement {
    sid       = "AllowOutcomeRule"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.notifications.arn]

    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.order_outcome.arn]
    }
  }
}

resource "aws_sqs_queue_policy" "notifications" {
  queue_url = aws_sqs_queue.notifications.id
  policy    = data.aws_iam_policy_document.notifications_queue.json
}

data "aws_iam_policy_document" "events_dlq" {
  statement {
    sid       = "AllowRulesToDeadLetter"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.events_dlq.arn]

    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values = compact([
        aws_cloudwatch_event_rule.order_placed.arn,
        aws_cloudwatch_event_rule.order_outcome.arn,
        try(aws_cloudwatch_event_rule.analytics[0].arn, ""),
      ])
    }
  }
}

resource "aws_sqs_queue_policy" "events_dlq" {
  queue_url = aws_sqs_queue.events_dlq.id
  policy    = data.aws_iam_policy_document.events_dlq.json
}

# ---- Lambda event sources -------------------------------------------------------------------
resource "aws_lambda_event_source_mapping" "stream_publisher" {
  event_source_arn  = aws_dynamodb_table.main.stream_arn
  function_name     = module.fn_stream_publisher.arn
  starting_position = "LATEST"

  batch_size                         = 25
  maximum_batching_window_in_seconds = 1
  maximum_retry_attempts             = 5
  maximum_record_age_in_seconds      = 3600
  bisect_batch_on_function_error     = true
  function_response_types            = ["ReportBatchItemFailures"]

  # Only order rows (SK = META) matter: skip stock, reservation and payment writes entirely
  filter_criteria {
    filter {
      pattern = jsonencode({
        dynamodb = { Keys = { SK = { S = ["META"] } } }
      })
    }
  }

  destination_config {
    on_failure {
      destination_arn = aws_sqs_queue.stream_dlq.arn
    }
  }
}

resource "aws_lambda_event_source_mapping" "notifier" {
  event_source_arn = aws_sqs_queue.notifications.arn
  function_name    = module.fn_notifier.arn

  batch_size                         = 10
  maximum_batching_window_in_seconds = 5
  function_response_types            = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = 5 # protects the email provider from a burst
  }
}
