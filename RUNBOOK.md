# Runbook: from zero to AWS results

Region `eu-north-1`. Tiers on AWS: `s` (SF1, r7gd.large), `m` (SF10, r7gd.xlarge, memory sweep 24GB/4GB/1GB/512MB), `l` (SF100, r7gd.xlarge, sweep 24GB/12GB). `xl` and `break` are `enabled: false` and are skipped by `make bench-all`.

Nothing in this repo reads `~/.aws/credentials` or uses a default profile. Every AWS call needs `SL_AWS_PROFILE`; if it is unset, `slbench` and `terragrunt` stop with a message.

## 0. Prerequisites (once)

```sh
export SL_AWS_PROFILE=<your-scoped-profile>      # required in every shell that runs make infra/bench/destroy
export SL_POC_ALERT_EMAIL=<you@example.com>      # budget alerts; AWS emails a confirmation link
export SL_TG_STATE_BUCKET=<your-state-bucket>     # Terraform state; see "State bucket" below
aws --profile "$SL_AWS_PROFILE" sts get-caller-identity   # confirm the account is the one you expect
```

The profile needs the policy below. Replace `ACCOUNT_ID` with the account of the profile, and `STATE_BUCKET` / `LOCK_TABLE` with the names from step 1.

The policy can create EC2 resources, but it can only delete, modify, stop or terminate resources tagged `Project=sl-poc`. Terragrunt tags everything through the provider's `default_tags`, and `slbench` tags instances and volumes at launch. So this role cannot touch anything else in the account. If a destroy fails with `UnauthorizedOperation`, the resource is missing that tag; check it before you widen the policy.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Ec2CreateAndRead",
      "Effect": "Allow",
      "Action": ["ec2:Describe*", "ec2:Get*", "ec2:Create*", "ec2:RunInstances"],
      "Resource": "*",
      "Condition": { "StringEquals": { "aws:RequestedRegion": "eu-north-1" } }
    },
    {
      "Sid": "Ec2ChangeOnlyPocResources",
      "Effect": "Allow",
      "Action": [
        "ec2:Delete*", "ec2:Modify*", "ec2:Attach*", "ec2:Detach*", "ec2:Associate*", "ec2:Disassociate*",
        "ec2:Authorize*", "ec2:Revoke*", "ec2:Replace*", "ec2:TerminateInstances", "ec2:StopInstances"
      ],
      "Resource": "*",
      "Condition": {
        "StringEquals": { "aws:RequestedRegion": "eu-north-1", "aws:ResourceTag/Project": "sl-poc" }
      }
    },
    {
      "Sid": "SpotServiceLinkedRole",
      "Effect": "Allow",
      "Action": "iam:CreateServiceLinkedRole",
      "Resource": "*",
      "Condition": { "StringEquals": { "iam:AWSServiceName": "spot.amazonaws.com" } }
    },
    {
      "Sid": "RunnerRoleAndProfile",
      "Effect": "Allow",
      "Action": [
        "iam:CreateRole", "iam:DeleteRole", "iam:GetRole", "iam:TagRole", "iam:UntagRole",
        "iam:PutRolePolicy", "iam:GetRolePolicy", "iam:DeleteRolePolicy", "iam:ListRolePolicies",
        "iam:AttachRolePolicy", "iam:DetachRolePolicy", "iam:ListAttachedRolePolicies",
        "iam:ListInstanceProfilesForRole", "iam:CreateInstanceProfile", "iam:DeleteInstanceProfile",
        "iam:GetInstanceProfile", "iam:TagInstanceProfile", "iam:UntagInstanceProfile",
        "iam:AddRoleToInstanceProfile", "iam:RemoveRoleFromInstanceProfile", "iam:PassRole"
      ],
      "Resource": [
        "arn:aws:iam::ACCOUNT_ID:role/sl-poc-runner",
        "arn:aws:iam::ACCOUNT_ID:instance-profile/sl-poc-runner"
      ]
    },
    {
      "Sid": "LakeBucket",
      "Effect": "Allow",
      "Action": ["s3:Get*", "s3:List*", "s3:Put*", "s3:Create*", "s3:Delete*", "s3:AbortMultipartUpload"],
      "Resource": ["arn:aws:s3:::sl-poc-lake-ACCOUNT_ID", "arn:aws:s3:::sl-poc-lake-ACCOUNT_ID/*"]
    },
    {
      "Sid": "TerraformStateObjects",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::STATE_BUCKET/sl-poc/*"
    },
    {
      "Sid": "TerraformStateBucket",
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:GetBucketVersioning", "s3:GetBucketLocation", "s3:GetEncryptionConfiguration"],
      "Resource": "arn:aws:s3:::STATE_BUCKET"
    },
    {
      "Sid": "TerraformLock",
      "Effect": "Allow",
      "Action": ["dynamodb:DescribeTable", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem"],
      "Resource": "arn:aws:dynamodb:eu-north-1:ACCOUNT_ID:table/LOCK_TABLE"
    },
    {
      "Sid": "ResolveAmi",
      "Effect": "Allow",
      "Action": "ssm:GetParameter",
      "Resource": "arn:aws:ssm:eu-north-1::parameter/aws/service/ami-amazon-linux-latest/*"
    },
    {
      "Sid": "Budget",
      "Effect": "Allow",
      "Action": ["budgets:ViewBudget", "budgets:ModifyBudget", "budgets:TagResource", "budgets:UntagResource", "budgets:ListTagsForResource"],
      "Resource": "arn:aws:budgets::ACCOUNT_ID:budget/sl-poc"
    }
  ]
}
```

`sts:GetCallerIdentity` needs no permission. The runner box uses its own instance role (bucket-scoped S3 plus SSM core), not your profile.

## 1. State bucket

`infra/live/root.hcl` reads the state bucket from `SL_TG_STATE_BUCKET` (required) and the lock table from `SL_TG_LOCK_TABLE` (default `tg-lock-table`). To reuse an existing state bucket, export its name. Otherwise create a pair in this account (the bucket name must be globally unique):

```sh
export SL_TG_STATE_BUCKET=sl-poc-tfstate-<account-id>
export SL_TG_LOCK_TABLE=sl-poc-tf-lock
aws --profile "$SL_AWS_PROFILE" --region eu-north-1 s3api create-bucket --bucket "$SL_TG_STATE_BUCKET" \
  --create-bucket-configuration LocationConstraint=eu-north-1
aws --profile "$SL_AWS_PROFILE" --region eu-north-1 s3api put-bucket-versioning --bucket "$SL_TG_STATE_BUCKET" \
  --versioning-configuration Status=Enabled
aws --profile "$SL_AWS_PROFILE" --region eu-north-1 dynamodb create-table --table-name "$SL_TG_LOCK_TABLE" \
  --attribute-definitions AttributeName=LockID,AttributeType=S --key-schema AttributeName=LockID,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST
```

State keys live under `sl-poc/` either way. Cost: cents per month. Destroy these by hand last if you want them gone.

## 2. Build, run, destroy

| Step | Command | Wall time | Est. cost |
|---|---|---|---|
| Infra | `make infra` | 2-3 min | ~$0 idle (S3 + a gateway endpoint; no NAT) |
| Tier s | `make bench TIER=s` | 10-15 min | ~$0.03 spot (r7gd.large, $0.144/h on-demand) |
| Tier m | `make bench TIER=m` | 1-3 h (the 512MB cap may time out per query) | ~$0.30-0.90 on-demand price (r7gd.xlarge, $0.287/h), less on spot |
| Tier l | `make bench TIER=l` | 2-5 h (dsdgen alone ~22 min, single-threaded) | ~$0.60-1.50 on-demand price; plus ~26 GB S3, ~$0.60/month |
| Report | `make report` | seconds | $0 |
| Destroy | `make destroy` | 2-3 min | $0 |

Expected total: **under $5**. The budget alarm at $20 (80% actual, 100% forecast) emails `SL_POC_ALERT_EMAIL`. Prices are list estimates, not measured. Spot quota: a new account may have a low "All Standard Spot Instance Requests" vCPU quota; if `make bench` reports no capacity for any AZ, request a quota increase (4 vCPU is enough).

```sh
make infra                  # VPC (no NAT), S3 bucket, IAM, launch template, budget. Confirm the budget email.
make bench TIER=s           # uploads `git archive HEAD`, launches a spot box, polls for _DONE, prints this tier's rows
make bench TIER=m
make bench TIER=l
make report                 # every pulled run, latest per tier
make destroy                # reap -> pull results/ -> terragrunt destroy (bucket force_destroy)
```

`make bench` ships the **committed** tree: commit first. It blocks until the box writes `results/run_id=.../_DONE` (up to 6 h 10 min, the dead-man limit). If you interrupt it, the box keeps running and uploads to S3 anyway; fetch later with `uv run slbench report --pull-only && make report`. Partial results sync to S3 every 5 minutes, so even a dead-man shutdown keeps what finished. Run `make reap` at any time to terminate every instance tagged `Project=sl-poc`. `make destroy` pulls results before it deletes anything, and stops if the pull fails.

Shell on a live box without SSH: `aws --profile "$SL_AWS_PROFILE" ssm start-session --target <instance-id>` (needs the Session Manager plugin and `ssm:StartSession`, which the policy above does not grant; add it only if you want it). The user-data log is in S3 at `results/run_id=<id>/run.log` when the run ends.

## 3. What this has not proven

The code was only checked offline (terraform validate, formatting, stubbed unit tests). The first live run is the test of: the NVMe device lookup in user-data, `uv` install on the box, dbt reading `s3://` Parquet through the instance role, and spot capacity for r7gd in eu-north-1.
