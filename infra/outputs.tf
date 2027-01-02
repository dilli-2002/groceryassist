output "bucket" {
  description = "Upload a store file here"
  value       = aws_s3_bucket.files.bucket
}

output "repository" {
  description = "Push the loader here"
  value       = aws_ecr_repository.loader.repository_url
}

output "database_parameter" {
  description = "Save the database address under this name"
  value       = local.database_parameter
}
