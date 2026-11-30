include "root" {
  path = find_in_parent_folders("root.hcl")
}

terraform {
  source = "../../../modules//bench-runner"
}

dependency "network" {
  config_path = "../network"
  # Mocks only for validate and plan before the dependencies exist; apply always reads real outputs.
  mock_outputs_allowed_terraform_commands = ["validate", "plan"]
  mock_outputs = {
    vpc_id                 = "vpc-00000000"
    public_subnets         = ["subnet-00000000"]
    public_route_table_ids = ["rtb-00000000"]
  }
}

dependency "lake" {
  config_path                             = "../lake"
  mock_outputs_allowed_terraform_commands = ["validate", "plan"]
  mock_outputs = {
    bucket_arn = "arn:aws:s3:::mock"
  }
}

locals {
  # tiers.yml is the one place instance types are written; slbench.tiers parses the same file.
  tiers          = yamldecode(file("${get_parent_terragrunt_dir()}/../../tiers.yml")).tiers
  instance_types = distinct([for t in values(local.tiers) : t.instance_type if try(t.instance_type, null) != null])
}

inputs = {
  vpc_id                 = dependency.network.outputs.vpc_id
  subnet_ids             = dependency.network.outputs.public_subnets
  public_route_table_ids = dependency.network.outputs.public_route_table_ids
  lake_bucket_arn        = dependency.lake.outputs.bucket_arn
  instance_types         = local.instance_types
  monthly_budget_usd     = 20
  budget_alert_email     = get_env("SL_POC_ALERT_EMAIL") # your address; never committed
}
