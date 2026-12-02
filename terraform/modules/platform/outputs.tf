output "vpc_id" {
  value = aws_vpc.main.id
}

output "dlq_url" {
  value = aws_sqs_queue.dlq.url
}

output "archive_bucket_name" {
  value = aws_s3_bucket.archive.bucket
}

output "service_role_arn" {
  value = aws_iam_role.service_role.arn
}
