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
| `customers_and_ytd_by_month` | distinct customers + year-to-date (YTD) total at month-end, on raw sales rows | correct, but **slow**: cost grows with rows × days (see findings) |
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

## Findings

Full results are in [`reports/report.html`](reports/report.html). Tiers xs, s, m and l ran; the numbers below are warm p50 on one EC2 r7gd.xlarge (4 vCPU, 32 GB) unless stated.

**1. The semantic layer is correct at every size.** 53 of 53 answered query runs matched their hand-written oracle, from SF0.1 to SF100, under every memory cap. Both refusals were refused at every tier. The compiled SQL is byte-identical at every tier (`golden_sql/`).

**2. Naive hand-written SQL is wrong or never finishes.** The SCD2 trap (joining on the item's business key) is off by +100% at every size. The chasm trap (sales joined to returns) is 4,789× too high at SF0.1 and 7,988× at SF1. From SF10 on it doesn't finish in 5 minutes, because it builds sales × returns rows per store and year (1.34 billion rows already at SF0.1).

**3. DuckDB on one box stays fast for most questions.** At SF100 (~288M sales rows, 12 GB warehouse) five of seven saved queries answer in 3 to 25 s, and the YTD rollup in 10 ms:

| Saved query | SF10 | SF100 |
|---|---|---|
| `ytd_by_month_rollup` | 10 ms | 10 ms |
| `total_net_paid_by_month` | 0.3 s | 3.0 s |
| `catalog_by_ship_vs_bill_country` | 0.4 s | 3.8 s |
| `return_rate_by_state_year` | 0.4 s | 4.4 s |
| `on_hand_by_fiscal_period_warehouse` | 1.9 s | 5.8 s |
| `net_paid_by_category` (SCD2) | 2.2 s | 24.6 s |
| `customers_and_ytd_by_month` (line-grain YTD) | 3.6 min | timeout (30 min) |

**4. The scaling cliff is a modelling choice, not DuckDB.** MetricFlow compiles a cumulative `grain_to_date` metric on line-grain facts into a join of every calendar day against every raw row earlier in the year. The same metric defined on a daily rollup (`fct_store_sales_daily`) returns the same answer about 20,000× faster at SF10 (10 ms against 217 s) and stays at 10 ms at SF100. Define cumulative metrics on a rollup.

At month grain, both YTD metrics report the value at month-end (`period_agg: last`). MetricFlow's default reports it on the month's first day. The xs run checks month-end against the oracles. The s, m and l timings above ran before the switch, with the first-day rule. The switch changes only which day's value each month reports (`FIRST_VALUE` to `LAST_VALUE` in the compiled SQL), so the timings are expected to hold. This expectation is not measured.

**5. Memory caps cost speed, not answers.** At SF10, cutting DuckDB's memory from 24 GB to 512 MB slowed only the SCD2 query (2.2 s to 6.7 s, 875 MB spilled to NVMe). Nothing ran out of memory, including the line-grain YTD that `tiers.yml` predicted would (that prediction is marked FALSIFIED). At SF100 with 12 GB the SCD2 query spills 3.7 GB and takes 38 s.

**6. Concurrent readers share the CPU, then the disk.** Readers ran the six interactive queries (those under 60 s alone).

| | 1 reader | 4 readers | 8 readers |
|---|---|---|---|
| SF10, suite qps | 1.07 | 1.08 | 1.08 |
| SF10, slowest p50 | 2.3 s | 9.5 s | 19.1 s |
| SF100, suite qps | 0.14 | 0.06 | not run |
| SF100, slowest p50 | 25 s | 335 s | not run |

At SF10 the data fits in memory, so throughput is flat and latency grows with N: the readers split 4 cores (inferred from flat qps and no spill). At SF100 each of 4 readers gets 6 GB against a query that needs about 18.5 GB alone; they spilled 29 GB together and throughput fell by more than half. For many readers, size cores and memory per concurrent reader, or serve repeated questions from rollups.

**7. Three harness bugs were found and fixed on the way** (DESIGN.md item 29). The first m and l runs counted the trap's run time against the query, reported the parent process's memory for every query, and let one slow query void the whole reader phase. The results above are from the reruns.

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

Estimated cost so far: under $3 for all runs of s, m and l, from instance hours (about 15 h of r7gd, mostly spot; one l run fell back to on-demand). This is an estimate, not the AWS bill. Idle cost is S3 storage only, a few cents per month.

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
