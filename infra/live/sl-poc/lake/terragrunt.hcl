include "root" {
  path = find_in_parent_folders("root.hcl")
}

terraform {
  source = "../../../modules//lake"
}

# One bucket, three prefixes: tpcds/ (generated, re-creatable), code/ (git archives), results/ (the evidence).
inputs = {
  code_expiry_days = 14
}
