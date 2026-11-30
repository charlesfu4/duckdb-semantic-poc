# dbt + DuckDB semantic layer PoC

This repo tests whether a **semantic layer** works on **DuckDB hosted on AWS**: metrics, dimensions and joins are defined once in dbt and queried by anyone. It also measures how far a single DuckDB box scales before queries stop being interactive.

It tests two claims:

1. **Correctness.** The semantic layer (dbt + open-source MetricFlow) returns the right answer, even for hard modelling cases. It also refuses questions it can't answer correctly.
2. **Scale.** DuckDB on one EC2 instance handles the same queries as the data grows 1,000×, and we learn exactly where and why each kind of query stops being interactive.

The result is a report (`reports/report.html`): a table of query × data size, where each cell shows whether the answer was correct, how long it took, how much memory it used, and whether it failed.

## How the comparison works

Only one thing changes between runs: the **data volume**.

- **One dataset.** TPC-DS is a standard benchmark that models a retailer with stores, a catalog, the web and inventory. DuckDB generates it at any *scale factor* (SF). SF1 is about 1 GB.
- **One semantic layer.** The same dbt models, metrics and saved queries run at every size. The harness checks that the SQL MetricFlow generates is identical at every size (`golden_sql/`).
- **An answer key.** Every saved query has a hand-written SQL "oracle" (`dbt/oracles/`). A run fails if MetricFlow's answer differs.

```mermaid
flowchart TD
  T[tiers.yml] --> G[generate TPC-DS]
  G --> B[dbt build]
  B --> Q[MetricFlow queries]
  Q --> O{matches oracle?}
  O --> R[report.html]
```

### Data sizes (tiers)

| Tier | Scale | Store sales rows | Runs on | What it shows |
|---|---|---|---|---|
| xs | SF0.1 | 288k | laptop | the semantics are correct |
| s | SF1 | 2.9M | EC2 r7gd.large (16 GB) | the AWS path works end to end |
| m | SF10 | ~29M | EC2 r7gd.xlarge (32 GB) | fits in RAM; then the memory cap is lowered from 24 GB to 512 MB to force spilling to disk |
| l | SF100 | ~288M | EC2 r7gd.xlarge (32 GB) | data is about the size of RAM |
| xl, break | SF300, SF1000 | up to ~2.9B | disabled | not in the current scope |

Tiers m and l also run the suite from **1, 4 and 8 concurrent readers**. The expected workload is many readers and one writer: dbt rebuilds a new database file, then swaps it in atomically while readers keep running.

## The hard cases (what makes a semantic layer non-trivial)

Each saved query targets a modelling problem where hand-written SQL usually goes wrong.

| Saved query | Hard case | What goes wrong without a semantic layer |
|---|---|---|
| `return_rate_by_state_year` | two fact tables in one ratio (sales vs returns) | a naive join inflates sales **~4,788×** (measured) |
| `on_hand_by_fiscal_period_warehouse` | inventory snapshots can't be summed over time, plus a 4-4-5 fiscal calendar | summing weekly stock overstates it ~260× |
| `net_paid_by_category` | item category changes over time (SCD2); we count the category **recorded on the sale** | joining on the item's business key doubles revenue (**+99.9%**, measured) |
| `catalog_by_ship_vs_bill_country` | one customer table in two roles (bill-to vs ship-to) | the two roles get mixed up |
| `customers_and_ytd_by_month` | distinct customers + year-to-date (YTD) total on raw sales rows | correct, but **slow**: cost grows with rows × days (see findings) |
| `ytd_by_month_rollup` | the same YTD, defined on a daily rollup | the fix for the above |
| `total_net_paid_by_month` | one metric combining two sales channels | |
| refusals (`dbt/refusals.yml`) | e.g. inventory grouped by store (inventory has no store) | must be **rejected**, not answered |

`dbt/traps/` holds the naive SQL a person would likely write first. The report shows how far off it is.

## What is measured

For every saved query × tier × memory cap:

| Metric | Meaning |
|---|---|
| **oracle** | `match` if MetricFlow's rows equal the hand-written answer |
| **cold / p50 ms** | first run, and median of the repeat runs |
| **peak RSS / spill** | memory used, and bytes overflowed to disk |
| **status** | `ok`, `oom` (out of memory) or `timeout`. A failure is recorded as a finding; it doesn't stop the run |
| **limiter** | what bounded it: `cpu`, `io`, `spill`, `single_thread` or `none` |
| **readers / qps / p95** | with N concurrent readers: total queries per second and worst-case latency |
| **predictions** | the guesses in `tiers.yml` (`expect:`). The report flags every one the run proved wrong |

## Findings so far

- **The semantic layer is correct on every tier run so far (xs, s).** All oracles match, refusals hold, and the SQL is identical across sizes.
- **Cumulative metrics are the first cliff, and it's a modelling issue, not a DuckDB one.** MetricFlow compiles `grain_to_date: year` into a join of every calendar day against every raw fact row earlier that year: 1.9 s at SF0.1 and 43.7 s at SF1. The same metric defined on a daily rollup (`fct_store_sales_daily`) takes 9 ms at SF0.1. Tiers m and l measure both versions side by side.
- Results for m and l will be in `reports/report.html` once those runs finish.

## Run it

Laptop only (free, about 1 minute):

```bash
uv sync
make bench TIER=xs
```

On AWS: one-time setup and the scoped IAM role are in [RUNBOOK.md](RUNBOOK.md). Each run starts a spot instance that terminates itself.

```bash
export SL_AWS_PROFILE=sl-poc SL_POC_ALERT_EMAIL=you@example.com
make infra                 # VPC, S3 bucket, runner role, launch template, $20 budget alarm
make bench TIER=s          # also m, l; each prints its rows when the box finishes
make report                # text report from all results
uv run slbench report --html reports/report.html
make destroy               # pulls results, then removes everything
```

Estimated cost: well under $5 for s, m and l together, all on spot instances. Idle cost is S3 storage only, a few cents per month.

## Repo map

| Path | What |
|---|---|
| `DESIGN.md` | the design contract, the decisions, and every deviation found while building it |
| `RUNBOOK.md` | AWS setup, the IAM policy, step-by-step commands, cost |
| `tiers.yml` | the only place tiers are defined (Python and Terragrunt both read it) |
| `dbt/` | models, semantic layer (`models/marts/_semantic.yml`), saved queries, oracles, traps, refusals |
| `golden_sql/` | the SQL MetricFlow must generate, identical at every tier |
| `slbench/` | the harness: data generation, launching, measuring, reporting |
| `infra/` | Terragrunt units (network, lake, runner); see [infra/README.md](infra/README.md) for diagrams |
| `results/` | raw JSONL results per run (git-ignored) |

## Not in scope

- **Many writers.** DuckDB allows one writer per database file, which matches the workload.
- **A served semantic-layer API.** The dbt Semantic Layer API isn't open source; consumers use `mf` or Python.
- **Real-world data.** Synthetic TPC-DS was judged sufficient for this stage.
- **Tiers above SF100.**

Stack: dbt-core 1.12, dbt-duckdb 1.11, DuckDB 2.0.1, MetricFlow 0.214 (Apache-2.0), Terragrunt/Terraform, AWS eu-north-1.
