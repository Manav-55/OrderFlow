# ---------------------------------------------------------------------------
# Analytics: every domain event -> Firehose -> S3 (partitioned by day) -> Athena.
# Costs cents per month at demo volumes; turn off with enable_analytics = false.
# ---------------------------------------------------------------------------
resource "aws_s3_bucket" "analytics" {
  count = var.enable_analytics ? 1 : 0

  bucket        = "${local.name}-analytics-${local.account_id}"
  force_destroy = !local.protected
}

resource "aws_s3_bucket" "athena_results" {
  count = var.enable_analytics ? 1 : 0

  bucket        = "${local.name}-athena-results-${local.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "analytics" {
  for_each = var.enable_analytics ? { analytics = aws_s3_bucket.analytics[0].id, results = aws_s3_bucket.athena_results[0].id } : {}

  bucket                  = each.value
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "analytics" {
  for_each = var.enable_analytics ? { analytics = aws_s3_bucket.analytics[0].id, results = aws_s3_bucket.athena_results[0].id } : {}

  bucket = each.value

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Keep results small and cheap
resource "aws_s3_bucket_lifecycle_configuration" "athena_results" {
  count = var.enable_analytics ? 1 : 0

  bucket = aws_s3_bucket.athena_results[0].id

  rule {
    id     = "expire-query-results"
    status = "Enabled"

    filter {}

    expiration {
      days = 7
    }
  }
}

# ---- Firehose -------------------------------------------------------------------------------
data "aws_iam_policy_document" "firehose_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["firehose.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "firehose" {
  count = var.enable_analytics ? 1 : 0

  statement {
    actions = [
      "s3:AbortMultipartUpload",
      "s3:GetBucketLocation",
      "s3:GetObject",
      "s3:ListBucket",
      "s3:ListBucketMultipartUploads",
      "s3:PutObject",
    ]
    resources = [aws_s3_bucket.analytics[0].arn, "${aws_s3_bucket.analytics[0].arn}/*"]
  }
}

resource "aws_iam_role" "firehose" {
  count = var.enable_analytics ? 1 : 0

  name               = "${local.name}-firehose"
  assume_role_policy = data.aws_iam_policy_document.firehose_assume.json
}

resource "aws_iam_role_policy" "firehose" {
  count = var.enable_analytics ? 1 : 0

  name   = "write-analytics-bucket"
  role   = aws_iam_role.firehose[0].id
  policy = data.aws_iam_policy_document.firehose[0].json
}

resource "aws_kinesis_firehose_delivery_stream" "events" {
  count = var.enable_analytics ? 1 : 0

  name        = "${local.name}-events"
  destination = "extended_s3"

  extended_s3_configuration {
    role_arn            = aws_iam_role.firehose[0].arn
    bucket_arn          = aws_s3_bucket.analytics[0].arn
    prefix              = "events/dt=!{timestamp:yyyy-MM-dd}/"
    error_output_prefix = "errors/!{firehose:error-output-type}/dt=!{timestamp:yyyy-MM-dd}/"
    buffering_size      = 5
    buffering_interval  = 60
    compression_format  = "GZIP"

    # EventBridge delivers one JSON document per record with no separator: add a newline so the
    # files are valid JSON Lines that Athena can read.
    processing_configuration {
      enabled = true

      processors {
        type = "AppendDelimiterToRecord"
      }
    }
  }
}

# EventBridge -> Firehose
data "aws_iam_policy_document" "events_to_firehose" {
  count = var.enable_analytics ? 1 : 0

  statement {
    actions   = ["firehose:PutRecord", "firehose:PutRecordBatch"]
    resources = [aws_kinesis_firehose_delivery_stream.events[0].arn]
  }
}

resource "aws_iam_role" "events_to_firehose" {
  count = var.enable_analytics ? 1 : 0

  name               = "${local.name}-events-to-firehose"
  assume_role_policy = data.aws_iam_policy_document.events_assume.json
}

resource "aws_iam_role_policy" "events_to_firehose" {
  count = var.enable_analytics ? 1 : 0

  name   = "put-records"
  role   = aws_iam_role.events_to_firehose[0].id
  policy = data.aws_iam_policy_document.events_to_firehose[0].json
}

resource "aws_cloudwatch_event_target" "analytics" {
  count = var.enable_analytics ? 1 : 0

  rule           = aws_cloudwatch_event_rule.analytics[0].name
  event_bus_name = aws_cloudwatch_event_bus.main.name
  target_id      = "firehose"
  arn            = aws_kinesis_firehose_delivery_stream.events[0].arn
  role_arn       = aws_iam_role.events_to_firehose[0].arn

  dead_letter_config {
    arn = aws_sqs_queue.events_dlq.arn
  }
}

# ---- Glue catalog + Athena ------------------------------------------------------------------
locals {
  analytics_db = replace(local.name, "-", "_")
}

resource "aws_glue_catalog_database" "analytics" {
  count = var.enable_analytics ? 1 : 0

  name = local.analytics_db
}

# Partition projection: Athena derives the daily partitions from the date range, so there is no
# crawler to run and no MSCK REPAIR TABLE to forget.
resource "aws_glue_catalog_table" "events" {
  count = var.enable_analytics ? 1 : 0

  name          = "events"
  database_name = aws_glue_catalog_database.analytics[0].name
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    classification                = "json"
    "projection.enabled"          = "true"
    "projection.dt.type"          = "date"
    "projection.dt.format"        = "yyyy-MM-dd"
    "projection.dt.range"         = "2026-01-01,NOW"
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
    "storage.location.template"   = "s3://${aws_s3_bucket.analytics[0].id}/events/dt=$${dt}/"
  }

  partition_keys {
    name = "dt"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.analytics[0].id}/events/"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      serialization_library = "org.openx.data.jsonserde.JsonSerDe"

      parameters = {
        "mapping.detail_type"   = "detail-type" # the JSON key has a hyphen, the column cannot
        "ignore.malformed.json" = "true"
      }
    }

    columns {
      name = "id"
      type = "string"
    }

    columns {
      name = "detail_type"
      type = "string"
    }

    columns {
      name = "source"
      type = "string"
    }

    columns {
      name = "time"
      type = "string"
    }

    columns {
      name = "detail"
      type = "struct<orderId:string,userId:string,status:string,total:bigint,items:array<struct<sku:string,qty:int>>,failureReason:string>"
    }
  }
}

resource "aws_athena_workgroup" "analytics" {
  count = var.enable_analytics ? 1 : 0

  name          = local.name
  force_destroy = true

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = 1073741824 # 1 GB: a runaway query cannot become a surprise bill

    result_configuration {
      output_location = "s3://${aws_s3_bucket.athena_results[0].id}/results/"
    }
  }
}

resource "aws_athena_named_query" "daily_summary" {
  count = var.enable_analytics ? 1 : 0

  name      = "daily-order-summary"
  workgroup = aws_athena_workgroup.analytics[0].id
  database  = aws_glue_catalog_database.analytics[0].name
  query     = <<-SQL
    SELECT dt,
           detail_type,
           count(*)                  AS events,
           sum(detail.total) / 100.0 AS order_value
    FROM events
    GROUP BY dt, detail_type
    ORDER BY dt DESC, detail_type
  SQL
}
