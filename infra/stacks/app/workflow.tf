# ---------------------------------------------------------------------------
# The order saga, orchestrated by Step Functions (docs/adr/0003).
# The definition lives in order_workflow.asl.json.tftpl and is unit-tested by
# tests/unit/test_state_machine.py.
# ---------------------------------------------------------------------------
resource "aws_cloudwatch_log_group" "workflow" {
  name              = "/aws/vendedlogs/states/${local.name}-order"
  retention_in_days = var.log_retention_days
}

data "aws_iam_policy_document" "sfn_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "sfn" {
  statement {
    sid     = "InvokeSagaFunctions"
    actions = ["lambda:InvokeFunction"]
    resources = [
      module.fn_reserve_inventory.arn,
      module.fn_process_payment.arn,
      module.fn_release_inventory.arn,
      module.fn_update_order_status.arn,
    ]
  }

  # CloudWatch Logs delivery and X-Ray do not support resource-level permissions
  statement {
    sid = "LogDeliveryAndTracing"
    actions = [
      "logs:CreateLogDelivery",
      "logs:GetLogDelivery",
      "logs:UpdateLogDelivery",
      "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries",
      "logs:PutResourcePolicy",
      "logs:DescribeResourcePolicies",
      "logs:DescribeLogGroups",
      "xray:PutTraceSegments",
      "xray:PutTelemetryRecords",
      "xray:GetSamplingRules",
      "xray:GetSamplingTargets",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role" "sfn" {
  name               = "${local.name}-order-workflow"
  assume_role_policy = data.aws_iam_policy_document.sfn_assume.json
}

resource "aws_iam_role_policy" "sfn" {
  name   = "permissions"
  role   = aws_iam_role.sfn.id
  policy = data.aws_iam_policy_document.sfn.json
}

resource "aws_sfn_state_machine" "order" {
  name     = "${local.name}-order"
  role_arn = aws_iam_role.sfn.arn
  type     = "STANDARD" # durable, auditable history of every step

  definition = templatefile("${path.module}/order_workflow.asl.json.tftpl", {
    reserve_inventory_arn   = module.fn_reserve_inventory.arn
    process_payment_arn     = module.fn_process_payment.arn
    release_inventory_arn   = module.fn_release_inventory.arn
    update_order_status_arn = module.fn_update_order_status.arn
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.workflow.arn}:*"
    include_execution_data = false # order contents stay out of the logs
    level                  = "ERROR"
  }

  tracing_configuration {
    enabled = true
  }

  depends_on = [aws_iam_role_policy.sfn]
}
