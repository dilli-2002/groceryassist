# Loads new store files into the database: S3 -> Lambda -> Postgres.
# Nothing here is always on. While it waits, only storing the image costs a few cents a month.
# See docs/setup.md, step 19.

terraform {
  required_version = "~> 1.17.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = { project = var.name } # to find everything that belongs to this project
  }
}

data "aws_caller_identity" "me" {}

locals {
  # Made by hand, because Terraform would keep the password readable in its state file.
  database_parameter = "/${var.name}/database-url"
}

# --- Money first ---

resource "aws_budgets_budget" "one_dollar" {
  name         = "${var.name}-one-dollar"
  budget_type  = "COST"
  limit_amount = "1"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_types {
    include_credit = false # or free credits would hide what we use until they are gone
  }

  dynamic "notification" {
    for_each = { ACTUAL = 50, FORECASTED = 100 }
    content {
      notification_type          = notification.key
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      subscriber_email_addresses = [var.email]
    }
  }
}

# --- The place for new files ---

resource "aws_s3_bucket" "files" {
  bucket_prefix = "${var.name}-files-"
  force_destroy = true # the files can be made again, so "terraform destroy" may remove them

  depends_on = [aws_budgets_budget.one_dollar]
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "files" {
  bucket = aws_s3_bucket.files.id

  rule {
    id     = "delete-old-files"
    status = "Enabled"
    filter {}
    expiration {
      days = 7
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

# --- The program ---

resource "aws_ecr_repository" "loader" {
  name                 = "${var.name}-loader"
  image_tag_mutability = "IMMUTABLE" # a version always means the same program
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

  depends_on = [aws_budgets_budget.one_dollar]
}

resource "aws_ecr_lifecycle_policy" "loader" {
  repository = aws_ecr_repository.loader.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Storage costs money, so keep two versions"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 2 }
      action       = { type = "expire" }
    }]
  })
}

resource "aws_cloudwatch_log_group" "loader" {
  name              = "/aws/lambda/${var.name}-loader"
  retention_in_days = 14
}

resource "aws_iam_role" "loader" {
  name = "${var.name}-loader"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

# Only what the program does: read a file, read the address, write its log.
resource "aws_iam_role_policy" "loader" {
  name = "load-files"
  role = aws_iam_role.loader.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${aws_s3_bucket.files.arn}/*"
      },
      {
        Effect   = "Allow"
        Action   = ["ssm:GetParameter"]
        Resource = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.me.account_id}:parameter${local.database_parameter}"
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.loader.arn}:*"
      },
    ]
  })
}

resource "aws_lambda_function" "loader" {
  function_name = "${var.name}-loader"
  role          = aws_iam_role.loader.arn
  package_type  = "Image"
  image_uri     = "${aws_ecr_repository.loader.repository_url}:${var.image_tag}"
  memory_size   = 512
  timeout       = 120

  environment {
    variables = { DATABASE_PARAMETER = local.database_parameter }
  }

  # Otherwise Lambda makes its own log group, which keeps everything for ever.
  depends_on = [aws_cloudwatch_log_group.loader, aws_iam_role_policy.loader]
}

resource "aws_lambda_function_event_invoke_config" "loader" {
  function_name          = aws_lambda_function.loader.function_name
  maximum_retry_attempts = 1 # the database may be waking up, but a bad file stays bad
}

resource "aws_lambda_permission" "files" {
  statement_id   = "files"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.loader.function_name
  principal      = "s3.amazonaws.com"
  source_arn     = aws_s3_bucket.files.arn
  source_account = data.aws_caller_identity.me.account_id
}

resource "aws_s3_bucket_notification" "files" {
  bucket = aws_s3_bucket.files.id

  lambda_function {
    lambda_function_arn = aws_lambda_function.loader.arn
    events              = ["s3:ObjectCreated:*"]
    filter_suffix       = ".zip"
  }

  depends_on = [aws_lambda_permission.files]
}

# --- Tell us when it fails ---

resource "aws_sns_topic" "problems" {
  name = "${var.name}-problems"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.problems.arn
  protocol  = "email"
  endpoint  = var.email
}

resource "aws_cloudwatch_metric_alarm" "failed" {
  alarm_name          = "${var.name}-loader-failed"
  alarm_description   = "A store file was not loaded. The log of the function says why."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.loader.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  treat_missing_data  = "notBreaching" # most of the time there is nothing to do
  alarm_actions       = [aws_sns_topic.problems.arn]
}
