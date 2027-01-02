# Checks the rules we care about, with a made-up AWS. It needs no account.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::files" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:ap-southeast-2:123456789012:log-group:loader" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/loader" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:ap-southeast-2:123456789012:function:loader" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:ap-southeast-2:123456789012:problems" }
  }
}

variables {
  email = "someone@example.com"
}

run "rules" {
  assert {
    condition     = aws_budgets_budget.one_dollar.limit_amount == "1" && aws_budgets_budget.one_dollar.limit_unit == "USD"
    error_message = "The budget must stay at one dollar."
  }

  assert {
    condition     = !one(aws_budgets_budget.one_dollar.cost_types).include_credit
    error_message = "Free credits must not hide what we use."
  }

  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.files.block_public_acls,
      aws_s3_bucket_public_access_block.files.block_public_policy,
      aws_s3_bucket_public_access_block.files.ignore_public_acls,
      aws_s3_bucket_public_access_block.files.restrict_public_buckets,
    ])
    error_message = "The files must stay private."
  }

  assert {
    condition = toset(flatten(jsondecode(aws_iam_role_policy.loader.policy).Statement[*].Action)) == toset([
      "s3:GetObject", "ssm:GetParameter", "logs:CreateLogStream", "logs:PutLogEvents",
    ])
    error_message = "The loader got a permission that it does not need."
  }

  assert {
    condition     = !contains(jsondecode(aws_iam_role_policy.loader.policy).Statement[*].Resource, "*")
    error_message = "Each permission must name what it is for."
  }

  assert {
    condition     = keys(one(aws_lambda_function.loader.environment).variables) == tolist(["DATABASE_PARAMETER"])
    error_message = "No secrets in the function's settings."
  }
}
