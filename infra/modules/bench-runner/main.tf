# Everything a bench run needs that outlives one run. The instance itself is launched by slbench.

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.46, < 6.0"
    }
  }
}

variable "vpc_id" { type = string }
variable "subnet_ids" { type = list(string) }
variable "public_route_table_ids" { type = list(string) }
variable "lake_bucket_arn" { type = string }
variable "instance_types" {
  type        = list(string)
  description = "Distinct instance_type values from tiers.yml. Must all be r7gd: local NVMe is the spill disk."
  validation {
    condition     = alltrue([for t in var.instance_types : startswith(t, "r7gd.")])
    error_message = "tiers.yml instance types must be r7gd.*."
  }
}
variable "monthly_budget_usd" { type = number }
variable "budget_alert_email" {
  type        = string
  description = "Where budget alerts go. Supplied by the operator (SL_POC_ALERT_EMAIL), never committed."
  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+$", var.budget_alert_email))
    error_message = "budget_alert_email must look like an email address."
  }
}
variable "budget_filter_by_tag" {
  type        = bool
  default     = false
  description = "Limit the budget to Project=sl-poc. Needs the Project cost-allocation tag activated (up to 24 h); until then the budget sees $0 and never alarms."
}

data "aws_region" "current" {}

data "aws_ssm_parameter" "al2023_arm64" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_iam_role" "runner" {
  name               = "sl-poc-runner"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "ec2.amazonaws.com" } }] })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.runner.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore" # shell access without SSH or ingress
}

resource "aws_iam_role_policy" "lake" {
  role = aws_iam_role.runner.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Effect = "Allow", Action = ["s3:ListBucket"], Resource = var.lake_bucket_arn },
    { Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"], Resource = "${var.lake_bucket_arn}/*" },
  ] })
}

# Lake traffic stays off the internet path (there is no NAT).
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = var.vpc_id
  service_name      = "com.amazonaws.${data.aws_region.current.name}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = var.public_route_table_ids
}

resource "aws_iam_instance_profile" "runner" {
  name = "sl-poc-runner"
  role = aws_iam_role.runner.name
}

resource "aws_security_group" "runner" {
  name   = "sl-poc-runner"
  vpc_id = var.vpc_id
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
  # no ingress, on purpose
}

resource "aws_launch_template" "runner" {
  name                                 = "sl-poc-runner"
  image_id                             = data.aws_ssm_parameter.al2023_arm64.insecure_value
  instance_initiated_shutdown_behavior = "terminate"
  iam_instance_profile { arn = aws_iam_instance_profile.runner.arn }
  vpc_security_group_ids = [aws_security_group.runner.id]
  metadata_options {
    http_tokens = "required"
  }
  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_size           = 30 # OS + venv only; data and spill live on instance-store NVMe
      volume_type           = "gp3"
      delete_on_termination = true
    }
  }
  tag_specifications {
    resource_type = "instance"
    tags          = { Project = "sl-poc" }
  }
  # instance_type and user_data are supplied per run by slbench.launch
}

resource "aws_budgets_budget" "poc" {
  name         = "sl-poc"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "cost_filter" {
    for_each = var.budget_filter_by_tag ? [1] : []
    content {
      name   = "TagKeyValue"
      values = ["user:Project$sl-poc"]
    }
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_alert_email]
  }
}

output "launch_template_name" { value = aws_launch_template.runner.name }
output "launch_template_id" { value = aws_launch_template.runner.id }
output "subnet_ids" { value = var.subnet_ids }
output "instance_types" { value = var.instance_types }
