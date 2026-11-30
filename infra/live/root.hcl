# Same backend and provider as ~/IaC/overview, but one state key per unit.
remote_state {
  backend = "s3"
  generate = { path = "backend.tf", if_exists = "overwrite_terragrunt" }
  config = {
    bucket         = "ccfu-terragrunt-state-v1"
    key            = "sl-poc/${path_relative_to_include()}/terraform.tfstate"
    region         = "eu-north-1"
    encrypt        = true
    dynamodb_table = "tg-lock-table"
  }
}

generate "provider" {
  path      = "provider.tf"
  if_exists = "overwrite_terragrunt"
  contents  = <<EOT
provider "aws" {
  region  = "eu-north-1"
  profile = "default"
  default_tags { tags = { Project = "sl-poc", IaC = "true" } }
}
EOT
}
