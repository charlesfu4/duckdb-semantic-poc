# Infrastructure

The AWS side of the PoC, in `eu-north-1`. Long-lived resources are cheap and idle. All compute is short-lived: each benchmark run starts one spot EC2 instance, which terminates itself when the run finishes.

| Lives | What | Idle cost |
|---|---|---|
| until `make destroy` | VPC (public subnets, no NAT), S3 bucket, runner IAM role, launch template, budget alarm | about $0 + S3 storage |
| one benchmark run | one spot `r7gd` instance with local NVMe | cents per tier |

## Architecture

```mermaid
flowchart TD
  subgraph laptop[Your laptop]
    mk[make bench TIER=m]
  end
  subgraph aws[AWS eu-north-1]
    subgraph vpc[VPC sl-poc 10.42.0.0/16]
      ec2[spot r7gd runner<br/>NVMe = warehouse + spill]
      ep[S3 gateway endpoint]
    end
    s3[(S3 sl-poc-lake-ACCOUNT<br/>tpcds/ code/ results/)]
    lt[launch template<br/>AL2023 arm64]
    budget[Budget alarm $20]
  end
  pypi[PyPI + DuckDB extensions]

  mk -->|1 upload code| s3
  mk -->|2 RunInstances| lt
  lt --> ec2
  ec2 -->|data, code, results| ep
  ep --> s3
  ec2 -->|uv sync| pypi
  mk -->|3 poll for _DONE| s3
```

Design choices:

- **No NAT gateway.** It would be the largest idle cost. The runner is in a public subnet with **no inbound rules** and reaches S3 through a free gateway endpoint. Only package installs (PyPI, DuckDB extensions) go over the internet.
- **No SSH.** There are no keys and no open ports. Logs land in S3 (`results/run_id=…/run.log`).
- **Local NVMe disk, not EBS, for data.** `r7gd` instances have local NVMe. The DuckDB database and the spill directory live there, and are wiped when the instance terminates.
- **Instance types come from `../tiers.yml`.** Terragrunt reads them with `yamldecode`, and the Python harness reads the same file, so there's one list.

## Terragrunt layout

```text
infra/
├── live/
│   ├── root.hcl              # backend + provider, shared by all units
│   └── sl-poc/
│       ├── network/          # VPC (registry module terraform-aws-modules/vpc 5.16.0)
│       ├── lake/             # S3 bucket (local module)
│       └── runner/           # IAM role, SG, S3 endpoint, launch template, budget
└── modules/
    ├── lake/
    └── bench-runner/
```

```mermaid
flowchart TD
  root[root.hcl<br/>state + provider]
  net[network]
  lake[lake]
  run[runner]
  tiers[../tiers.yml]
  root --> net
  root --> lake
  root --> run
  net -->|vpc_id, subnets,<br/>route tables| run
  lake -->|bucket_arn| run
  tiers -->|instance types| run
```

`root.hcl` sets:

- **State:** the bucket named by `SL_TG_STATE_BUCKET` (required) under the key prefix `sl-poc/`, with lock table `tg-lock-table`. `disable_bucket_update = true` stops Terragrunt from changing that shared bucket's settings.
- **Provider:** `profile = get_env("SL_AWS_PROFILE")`, with **no default**. A forgotten export fails instead of silently using another profile.
- **Tags:** `default_tags { Project = "sl-poc" }` on every resource. The permission model below depends on this tag.

## Permissions

```mermaid
flowchart TD
  admin[your admin IAM user<br/>used once to create the role]
  agent[role sl-poc-agent<br/>profile sl-poc]
  runner[role sl-poc-runner<br/>instance profile]
  ec2res[EC2 resources<br/>tagged Project=sl-poc]
  s3[(PoC bucket)]
  state[(state prefix sl-poc/)]
  admin -->|assume| agent
  agent -->|create anything,<br/>change only tagged| ec2res
  agent --> s3
  agent --> state
  agent -->|PassRole| runner
  runner -->|read/write objects| s3
```

| Identity | Who uses it | Can do |
|---|---|---|
| `sl-poc-agent` (profile `sl-poc`) | you and the agents, from the laptop | create EC2/VPC resources in eu-north-1; **modify, stop, terminate or delete only resources tagged `Project=sl-poc`**; manage the PoC bucket, its state keys, the runner role and the `sl-poc` budget |
| `sl-poc-runner` | the EC2 instance | list, get, put and delete objects in the PoC bucket only; SSM core |

The policy is in [../RUNBOOK.md](../RUNBOOK.md). The tag condition means the role can't touch anything else in the account.

## One benchmark run

```mermaid
sequenceDiagram
  participant L as Laptop
  participant S as S3 bucket
  participant E as EC2 runner
  L->>S: code/RUN_ID.tar.gz (git archive HEAD)
  L->>E: RunInstances (spot, tier's type, user-data)
  Note over E: shutdown -h +360 (dead-man)<br/>format + mount NVMe
  E->>S: get code, uv sync
  E->>S: tpcds/v2/sf=N/ (generate if no _manifest.json)
  Note over E: dbt build -> warehouse.next.duckdb<br/>atomic swap -> warehouse.duckdb<br/>run suite, oracles, readers
  loop every 5 min
    E->>S: results/*.jsonl
  end
  E->>S: run.log, results, then _DONE (last)
  Note over E: shutdown -> terminate
  L->>S: poll _DONE, pull results
```

What makes it safe to leave unattended:

| Risk | Guard |
|---|---|
| run hangs or user-data fails | `shutdown -h +360` runs before anything else; `InstanceInitiatedShutdownBehavior=terminate` |
| no spot capacity | tries spot in each AZ, then on-demand once |
| box dies mid-run | partial results sync to S3 every 5 minutes |
| re-running a tier | data generation is skipped when `tpcds/v2/sf=N/_manifest.json` exists (written last) |
| two tiers at once | separate instances, `code/RUN_ID`, `results/run_id=…/`, and lake prefixes `sf=N` |
| stray instances | `make reap` terminates every `Project=sl-poc` instance (**not** while another tier is running) |
| surprise bill | $20 monthly budget: email at 80% actual and 100% forecast (confirm the subscription email) |

## Bucket layout

```mermaid
flowchart TD
  b[(sl-poc-lake-ACCOUNT)]
  b --> t[tpcds/v2/sf=N/table/*.parquet<br/>+ _manifest.json]
  b --> c[code/RUN_ID.tar.gz<br/>expires after 14 days]
  b --> r[results/run_id=RUN_ID/<br/>results.jsonl, run.log, _DONE]
```

`v2` marks data generated by DuckDB 2.x. Never mix it with 1.x data, because the generators produce different rows. Incomplete multipart uploads are cleaned up after 2 days.

## Commands

```bash
export SL_AWS_PROFILE=sl-poc SL_POC_ALERT_EMAIL=you@example.com
cd infra/live/sl-poc
terragrunt run --all --non-interactive -- plan
terragrunt run --all --non-interactive -- apply -auto-approve   # = make infra
```

From the repo root:

```bash
make bench TIER=s      # one tier end to end; blocks until _DONE
make reap              # terminate all sl-poc instances
make destroy           # pull results, reap, destroy all units (the bucket has force_destroy)
```

Not yet tested live: the dead-man shutdown firing, and `make destroy` working within the tag-scoped permissions.
