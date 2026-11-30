# The one bucket. tpcds/ is re-creatable, code/ is per-run git archives, results/ is the evidence.
# force_destroy is on because `make destroy` pulls results/ locally before it runs.

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.46, < 6.0"
    }
  }
}

variable "code_expiry_days" {
  type    = number
  default = 14
}

data "aws_caller_identity" "current" {}

locals {
  bucket = "sl-poc-lake-${data.aws_caller_identity.current.account_id}" # slbench.aws.bucket_name derives the same name
}

resource "aws_s3_bucket" "lake" {
  bucket        = local.bucket
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket                  = aws_s3_bucket.lake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "lake" {
  bucket = aws_s3_bucket.lake.id

  rule {
    id     = "code-expiry"
    status = "Enabled"
    filter {
      prefix = "code/"
    }
    expiration {
      days = var.code_expiry_days
    }
  }

  rule {
    id     = "abort-incomplete-multipart"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 2
    }
  }
}

output "bucket_name" {
  value = aws_s3_bucket.lake.bucket
}

output "bucket_arn" {
  value = aws_s3_bucket.lake.arn
}
