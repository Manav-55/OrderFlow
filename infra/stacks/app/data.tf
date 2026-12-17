# ---------------------------------------------------------------------------
# Single-table design (see docs/adr/0002). Orders, stock, reservations and payments share one table.
# DynamoDB Streams feed the outbox publisher (docs/adr/0004).
# ---------------------------------------------------------------------------
resource "aws_dynamodb_table" "main" {
  name         = local.name
  billing_mode = "PAY_PER_REQUEST" # no capacity to manage, and $0 when idle

  hash_key  = "PK"
  range_key = "SK"

  attribute {
    name = "PK"
    type = "S"
  }

  attribute {
    name = "SK"
    type = "S"
  }

  attribute {
    name = "GSI1PK"
    type = "S"
  }

  attribute {
    name = "GSI1SK"
    type = "S"
  }

  global_secondary_index {
    name            = "GSI1"
    hash_key        = "GSI1PK"
    range_key       = "GSI1SK"
    projection_type = "ALL"
  }

  stream_enabled   = true
  stream_view_type = "NEW_AND_OLD_IMAGES"

  point_in_time_recovery {
    enabled = local.is_prod
  }

  deletion_protection_enabled = local.protected
}

# Used by Powertools to make "place order" safe to retry (Idempotency-Key header)
resource "aws_dynamodb_table" "idempotency" {
  name         = "${local.name}-idempotency"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "id"

  attribute {
    name = "id"
    type = "S"
  }

  ttl {
    attribute_name = "expiration"
    enabled        = true
  }

  deletion_protection_enabled = local.protected
}
