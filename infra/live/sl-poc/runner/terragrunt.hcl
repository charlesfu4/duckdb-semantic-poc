include "root" { path = find_in_parent_folders("root.hcl") }

terraform { source = "../../../modules/bench-runner" }

dependency "network" { config_path = "../network" }
dependency "lake"    { config_path = "../lake" }

locals {
  # tiers.yml is the one place instance types are written; slbench.tiers parses the same file.
  tiers          = yamldecode(file("${get_parent_terragrunt_dir()}/../../tiers.yml")).tiers
  instance_types = distinct([for t in values(local.tiers) : t.instance_type if try(t.instance_type, null) != null])
}

inputs = {
  subnet_ids          = dependency.network.outputs.public_subnets
  vpc_id              = dependency.network.outputs.vpc_id
  lake_bucket_arn     = dependency.lake.outputs.s3_bucket_arn
  instance_types      = local.instance_types
  monthly_budget_usd  = 50
  budget_alert_email  = get_env("SL_POC_ALERT_EMAIL")   # set by you; the Project tag must be activated as a cost allocation tag
}
