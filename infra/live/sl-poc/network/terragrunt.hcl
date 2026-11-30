include "root" { path = find_in_parent_folders("root.hcl") }

terraform { source = "tfr:///terraform-aws-modules/vpc/aws?version=5.16.0" }

# Public subnet only: no NAT gateway (the runner needs PyPI and the DuckDB extension repo, and a NAT
# would be the largest idle line item). The S3 gateway endpoint keeps lake traffic off the internet path.
inputs = {
  name                    = "sl-poc"
  cidr                    = "10.42.0.0/16"
  azs                     = ["eu-north-1a", "eu-north-1b", "eu-north-1c"]
  public_subnets          = ["10.42.101.0/24", "10.42.102.0/24", "10.42.103.0/24"]
  map_public_ip_on_launch = true
  enable_nat_gateway      = false
}
# TODO: aws_vpc_endpoint (Gateway, s3) on the public route table, via a small wrapper module or the
#       terraform-aws-modules/vpc//modules/vpc-endpoints submodule in a sibling unit.
