# Backend and provider shared by every unit; one state key per unit under sl-poc/.
# SL_AWS_PROFILE is required (no default, so a forgotten export fails instead of using another profile).
# The state bucket defaults to the one shared with ~/IaC/overview. If your scoped profile lives in a different
# account, create a bucket there (see RUNBOOK.md) and export SL_TG_STATE_BUCKET; terragrunt creates a missing
# bucket and lock table on first run.
locals {
  profile    = get_env("SL_AWS_PROFILE")
  region     = "eu-north-1"
  state_bkt  = get_env("SL_TG_STATE_BUCKET", "ccfu-terragrunt-state-v1")
  lock_table = get_env("SL_TG_LOCK_TABLE", "tg-lock-table")
}

remote_state {
  backend = "s3"
  generate = {
    path      = "backend.tf"
    if_exists = "overwrite_terragrunt"
  }
  config = {
    bucket         = local.state_bkt
    key            = "sl-poc/${path_relative_to_include()}/terraform.tfstate"
    region         = local.region
    profile        = local.profile
    encrypt        = true
    dynamodb_table = local.lock_table
    # The state bucket is shared with ~/IaC; never let this project change its settings (the scoped role can't).
    disable_bucket_update = true
  }
}

generate "provider" {
  path      = "provider.tf"
  if_exists = "overwrite_terragrunt"
  contents  = <<EOT
provider "aws" {
  region  = "${local.region}"
  profile = "${local.profile}"
  default_tags {
    tags = {
      Project = "sl-poc"
      IaC     = "true"
    }
  }
}
EOT
}
