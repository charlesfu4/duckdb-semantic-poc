include "root" { path = find_in_parent_folders("root.hcl") }

terraform { source = "tfr:///terraform-aws-modules/s3-bucket/aws?version=4.6.0" }   # TODO: confirm version before apply

# One bucket, three prefixes: tpcds/ (generated, re-creatable), code/ (git archives), results/ (the evidence).
inputs = {
  bucket        = "sl-poc-lake-${get_aws_account_id()}"
  force_destroy = true                       # `make destroy` pulls results/ locally first
  versioning    = { enabled = false }
  lifecycle_rule = [
    { id = "code-expiry", enabled = true, filter = { prefix = "code/" }, expiration = { days = 14 } },
  ]
  block_public_acls = true
  block_public_policy = true
  ignore_public_acls = true
  restrict_public_buckets = true
}
