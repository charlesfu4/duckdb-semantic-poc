include "root" {
  path = find_in_parent_folders("root.hcl")
}

terraform {
  source = "tfr:///terraform-aws-modules/vpc/aws?version=5.16.0"
}

# Public subnets only: no NAT gateway (the runner needs PyPI and the DuckDB extension repo, and a NAT
# would be the largest idle line item). The S3 gateway endpoint (in the runner unit) keeps lake traffic
# off the internet path. Subnets are named sl-poc-public-<az>; slbench.launch finds them by that name.
inputs = {
  name                    = "sl-poc"
  cidr                    = "10.42.0.0/16"
  azs                     = ["eu-north-1a", "eu-north-1b", "eu-north-1c"]
  public_subnets          = ["10.42.101.0/24", "10.42.102.0/24", "10.42.103.0/24"]
  map_public_ip_on_launch = true
  enable_nat_gateway      = false
}
