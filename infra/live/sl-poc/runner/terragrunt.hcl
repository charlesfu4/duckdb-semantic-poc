include "root" { path = find_in_parent_folders("root.hcl") }

terraform { source = "../../../modules/bench-runner" }

dependency "network" { config_path = "../network" }
dependency "lake"    { config_path = "../lake" }

inputs = {
  subnet_ids          = dependency.network.outputs.public_subnets
  vpc_id              = dependency.network.outputs.vpc_id
  lake_bucket_arn     = dependency.lake.outputs.s3_bucket_arn
  monthly_budget_usd  = 50
  budget_alert_email  = get_env("SL_POC_ALERT_EMAIL")   # set by you; the Project tag must be activated as a cost allocation tag
}
