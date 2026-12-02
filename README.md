# dbt + DuckDB semantic layer PoC

This repo tests whether a **semantic layer** works on **DuckDB hosted on AWS**: metrics, dimensions and joins are defined once in dbt and queried by anyone. It also measures how far a single DuckDB box scales before queries stop being interactive.

It tests three claims:

1. **Correctness.** The semantic layer (dbt + open-source MetricFlow) returns the right answer, even for hard modelling cases. It also refuses questions it can't answer correctly.
2. **Scale.** DuckDB on one EC2 instance handles the same queries as the data grows 1,000×, and we learn exactly where and why each kind of query stops being interactive.
3. **Agents.** A model answers plain-English questions correctly more often through the semantic layer than by writing raw SQL (see [Agent eval](#agent-eval-does-the-semantic-layer-help-a-model)).

The result is a report (`reports/report.html`): a table of query × data size, where each cell shows whether the answer was correct, how long it took, how much memory it used, and whether it failed. Its last section compares raw SQL with the semantic layer in the agent eval.

## How the comparison works

Only one thing changes between runs: the **data volume**.

- **One dataset per suite.** TPC-DS is a standard benchmark that models a retailer with stores, a catalog, the web and inventory. DuckDB generates it at any *scale factor* (SF). SF1 is about 1 GB. A second suite runs the same harness on real NYC taxi trips (see [The NYC taxi suite](#the-nyc-taxi-suite-real-data)).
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

## The NYC taxi suite (real data)

TPC-DS is generated, so it is clean and has one fixed schema. Real data is hard in other ways: columns appear partway through the history, each fleet names its money columns differently, and some rows are dirty. The taxi suite runs the same harness and the same two claims on NYC TLC trip records for yellow taxis, green taxis and high-volume for-hire vehicles (fhvhv, the ride-hail apps). The dbt project is `dbt_taxi/`. The loader downloads the TLC files from the TLC's CloudFront and stores them unchanged; dbt staging handles the drift and the dirty rows.

Here the data grows by time window and by fleet, not by scale factor.

| Tier | Window | Fleets | Trips | Runs on | What it shows |
|---|---|---|---|---|---|
| taxi_xs | 2024-12 to 2025-01 | yellow, green | 7.2M | laptop | the semantics are correct on real data |
| taxi_s | 2024-12 to 2025-01 | yellow, green, fhvhv | 48.7M | EC2 r7gd.large (16 GB) | the third money vocabulary, and the AWS path |
| taxi_m | 2024-07 to 2025-06 | yellow, green, fhvhv | 285M | EC2 r7gd.xlarge (32 GB) | a year of trips; the memory cap is lowered from 24 GB to 8 GB and 2 GB, and 4 readers run at once |

The trip counts are measured: 7,245,917, 48,720,434 and 285,145,800. Every window crosses January 2025, the month the `cbd_congestion_fee` column first appears.

### The taxi hard cases

Each saved query has a hand-written oracle (`dbt_taxi/oracles/`) and, except the rolling metric, a trap (`dbt_taxi/traps/`). The last column is how far the trap's total is from the oracle's, at taxi_xs / taxi_s / taxi_m (measured).

| Saved query | Hard case | The naive SQL | Trap off by |
|---|---|---|---|
| `fare_and_trips_by_fleet_month` | three fleets name money differently; fhvhv has `base_passenger_fare` and no `total_amount` | sums `total_amount` over the yellow and green files: fhvhv drops out, taxes and tips count as fare, and dirty rows stay | 43% / 84% / 83% |
| `cbd_fee_by_month` | schema drift: `cbd_congestion_fee` does not exist before 2025-01 | `avg(cbd_congestion_fee)`, which skips the 2024 trips and overstates the fee per trip | 97% / 99.5% / 99% |
| `card_tip_rate_by_borough` | a ratio filtered on both sides: yellow and green record tips only for card trips (`payment_type = 1`), fhvhv records every tip | `sum(tip) / sum(fare)` over all trips, so cash trips (tip recorded as 0) pull the rate down | 30% / 8.0% / 7.9% |
| `median_trip_minutes_by_borough_hour` | an exact median, which can't be added up from parts | the mean of per-zone medians | 0.9% / 3.4% / 4.0% |
| `fare_per_mile_by_pickup_borough` | a ratio of sums, with zero-distance trips | `avg(fare / distance)`: very short trips blow up the mean | 6,002% / 4,489% / 4,765% |
| `airport_trips_by_month` | one zone table in two roles (pickup and dropoff); a trip touches an airport at either end; the unknown zones 264 and 265 are never airports | filters on the pickup zone only, so trips that end at an airport are missed | 22% / 51% / 51% |
| `trips_rolling_28d_daily` | a rolling 28-day window, defined on a daily rollup (the lesson of finding 4) | | |
| refusals (`dbt_taxi/refusals.yml`) | tip rate by `payment_type` (fhvhv has none, so no join path leads to it), and trips by driver (no fleet records a driver ID) | must be **rejected**, not answered | |

The data rules (which trips count, which are rejected, what a missing fee means) are decided once in DESIGN.md, section *NYC taxi suite*. Staging and each oracle encode them separately. Rejected trips go to `fct_trip_rejects`. At taxi_xs that is 3.2% of yellow trips, almost all with a negative fare.

## NYC taxi findings

The NYC taxi sections of [`reports/report.html`](reports/report.html) hold the full results. The numbers below are warm p50 at each tier's largest memory cap unless stated: taxi_xs on a laptop (4 threads, 4 GB cap), taxi_s on r7gd.large (2 vCPU, 12 GB cap) and taxi_m on r7gd.xlarge (4 vCPU, 24 GB cap).

**8. The semantic layer is correct on real data at every tier.** All 7 saved queries matched their oracle at taxi_xs, taxi_s and taxi_m. In the taxi_m memory sweep, 20 of 21 cells (7 queries × 3 caps) matched. The 21st ran out of memory (finding 10), so it returned no answer rather than a wrong one. Both refusals were refused at every tier.

**9. 285M real trips answer in about 2 to 5 seconds on one box.** At taxi_m, six saved queries take 1.9 to 5.4 s and the rolling metric takes 4 ms. `dbt build` takes 82 s and writes a 7.0 GB warehouse.

| Saved query | taxi_xs (7.2M) | taxi_s (48.7M) | taxi_m (285M) |
|---|---|---|---|
| `trips_rolling_28d_daily` | 1 ms | 2 ms | 4 ms |
| `cbd_fee_by_month` | 45 ms | 0.6 s | 1.9 s |
| `fare_and_trips_by_fleet_month` | 54 ms | 0.8 s | 2.2 s |
| `card_tip_rate_by_borough` | 45 ms | 0.9 s | 2.5 s |
| `median_trip_minutes_by_borough_hour` | 97 ms | 1.3 s | 4.0 s |
| `airport_trips_by_month` | 92 ms | 1.5 s | 4.7 s |
| `fare_per_mile_by_pickup_borough` | 117 ms | 1.8 s | 5.4 s |

The rolling metric stays in milliseconds because it reads the daily rollup `fct_trips_daily`, not the trips.

**10. Only the exact median needs memory, and it fails at 2 GB.** The other six queries use the memory the cap allows and do not need it. The airport query peaks at 10.5 GB with a 24 GB cap, but under an 8 GB cap it peaks at 2.5 GB, spills nothing, and runs faster (3.7 s against 4.7 s). The median peaks at 5.7 GB and 5.5 GB under the 24 GB and 8 GB caps. It needs about that much at any cap, because an exact `PERCENTILE_CONT` keeps every trip duration in a group until it can sort them (inferred from the near-constant peak). Under the 2 GB cap it spilled 5.0 GB to NVMe and then failed with `OutOfMemoryException` (failed to pin a 256 KiB block). This is the only failure in the taxi runs. Size memory for the percentile measures. An approximate quantile may fit under a smaller cap; this is not measured.

| Saved query (taxi_m) | 24 GB cap | 8 GB cap | 2 GB cap |
|---|---|---|---|
| `median_trip_minutes_by_borough_hour` | 4.0 s, 5.7 GB | 4.1 s, 5.5 GB | out of memory after 5.0 GB spill |
| `airport_trips_by_month` | 4.7 s, 10.5 GB | 3.7 s, 2.5 GB | 3.8 s, 2.1 GB |
| `fare_per_mile_by_pickup_borough` | 5.4 s, 8.0 GB | 5.0 s, 1.9 GB | 5.0 s, 1.9 GB |
| the other four | 2.0 GB or less | unchanged | unchanged |

**11. Four readers split the CPU, and throughput stays flat.** At taxi_m the readers ran all 7 queries, each with a quarter of the 24 GB cap.

| taxi_m | 1 reader | 4 readers |
|---|---|---|
| suite qps | 0.32 | 0.34 |
| slowest p50 | 5.6 s | 20.0 s |
| summed peak RSS | 19.2 GB | 23.4 GB |
| spill | 0 | 0 |

This is the same pattern as TPC-DS at SF10 (finding 6): throughput holds at about 0.33 queries per second, and the slowest p50 grows 3.6 times (inferred CPU-bound from the flat qps and no spill). The median fit in its 6 GB share. Each reader ran each query only twice (`warm_repeats: 2`), so these p50s rest on few runs.

**12. Naive SQL is wrong by 0.9% to 6,002%, and the error changes with the data.** The trap column of the hard-case table has every value. Adding fhvhv at taxi_s moves the errors both ways. The `total_amount` trap goes from 43% to 84% off, because fhvhv has no `total_amount` and drops out. The card-tip trap goes from 30% to 8.0% off, because fhvhv records every tip and is 41.5M of the 48.7M trips. The median trap is the smallest, but it grows from 0.9% at taxi_xs to 4.0% at taxi_m. A naive query checked at one tier tells you little about its error at another.

**13. MetricFlow 0.214 swaps two percentile names.** `percentile_type: continuous` compiles to DuckDB's `approx_quantile`, and `approximate_continuous` compiles to an exact value. `median_trip_minutes` uses `agg: median`, which compiles to an exact `PERCENTILE_CONT(0.5)` (`golden_sql_taxi/median_trip_minutes_by_borough_hour.sql`). Read the compiled SQL before you trust a percentile type.

**14. Schema drift breaks a plain file read, and file order decides how.** `cbd_congestion_fee` is missing from every fleet's files before 2025-01 and present from 2025-01. `read_parquet` over both months without `union_by_name` behaves in one of two ways. If the December file comes first, the column is dropped without an error, and later queries that name it fail with a binder error. If the January file comes first, the read fails with "schema mismatch in glob". With `union_by_name`, December rows read the fee as NULL. The raw views read the files with `union_by_name`.

**15. A missing fee means 0, not a date cutoff.** The congestion fee started on 2025-01-05, but 1,585 trips picked up before that date were charged it (401 yellow, 1,184 fhvhv; counted by the Phase 0 probe over the taxi_s months). A rule of "before 2025-01-05 the fee is 0" would drop those charges. The model reads NULL as 0 and keeps every recorded charge.

## Run it

Laptop only (free, about 1 minute for xs):

```bash
uv sync
make bench TIER=xs
make bench TIER=taxi_xs    # first run downloads 118 MB of TLC files into .lake/
```

On AWS: one-time setup and the scoped IAM role are in [RUNBOOK.md](RUNBOOK.md). Each run starts a spot instance that terminates itself.

```bash
export SL_AWS_PROFILE=sl-poc SL_POC_ALERT_EMAIL=you@example.com
make infra                 # VPC, S3 bucket, runner role, launch template, $20 budget alarm
make bench TIER=s          # also m, l, taxi_s, taxi_m; each prints its rows when the box finishes
make report                # text report from all results
uv run slbench report --html reports/report.html
make destroy               # pulls results, then removes everything
```

Estimated cost so far: under $3 for all runs of s, m and l, from instance hours (about 15 h of r7gd, mostly spot; one l run fell back to on-demand). The taxi_s and taxi_m runs add under $0.15: about 25 minutes of r7gd instance time in total, priced at on-demand rates. This is an estimate, not the AWS bill. Idle cost is S3 storage only, a few cents per month.

## Agent eval: does the semantic layer help a model?

The third claim: a model answers plain-English questions correctly more often through the semantic layer than by writing raw SQL. `eval/questions.yml` holds one question per saved query plus the refusals, for both datasets. Pass `--dataset taxi` for the taxi questions. Each question runs 3 times per arm with the same model and a budget of 6 tool calls. Arm A gets the mart schemas and `run_sql`. Arm B gets the MetricFlow catalog and `query_metrics`. Scoring is mechanical: the last successful result must equal the oracle's rows (any column order or names; rounding that keeps the value is accepted), and a refusal question passes only on an explicit `CANNOT_ANSWER`.

```bash
ollama pull gpt-oss:20b && OLLAMA_CONTEXT_LENGTH=16384 ollama serve    # default backend, local, $0
make bench TIER=xs     # builds the warehouse and refreshes the semantic manifest the eval reads
make eval              # results/eval/<run_id>/attempts.jsonl and a summary table
```

Any OpenAI-compatible backend works: set `EVAL_BASE_URL`, `EVAL_MODEL`, `EVAL_API_KEY`, and `EVAL_CONTEXT` (the server's context length, used to flag truncation).

Results with gpt-oss:20b, 3 samples per question per run:

| Dataset | Runs | raw SQL | semantic layer |
|---|---|---|---|
| TPC-DS `xs` | 3 | 19/81 (23%) | 64/81 (79%) |
| Taxi `taxi_xs` | 1 | 16/27 (59%) | 25/27 (93%) |

On TPC-DS raw SQL failed the same questions in every run: a YTD that never resets, the current item category instead of the recorded one, and an answer where it should refuse. On taxi it averaged per-trip ratios instead of dividing sums, joined zones in a way that added a bogus borough, and never refused the payment-type question. Per-question counts and the failure analysis are in DESIGN.md.

`make eval EVAL_ARGS="--rescore results/eval/<run_id>"` scores a finished run again with the current scorer, with no model calls. The numbers above are rescored after two scorer fixes: answers rounded to a few places now pass when rounding kept the value, and `order_by` items sent as objects no longer crash the semantic arm.

Caveats. The raw arm sees the conformed `fct_trips`, so the taxi data-quality contract is already applied for it. `taxi_xs` is yellow and green only, so the fhvhv hard cases are not exercised. The TPC-DS runs predate the catalog listing every entity key's dimensions. Taxi is one run. Latency is not compared, because it drifted up across runs on a busy laptop.

## Repo map

| Path | What |
|---|---|
| `DESIGN.md` | the design contract, the decisions, and every deviation found while building it |
| `RUNBOOK.md` | AWS setup, the IAM policy, step-by-step commands, cost |
| `tiers.yml` | the only place tiers are defined (Python and Terragrunt both read it) |
| `dbt/` | the TPC-DS suite: models, semantic layer (`models/marts/_semantic.yml`), saved queries, oracles, traps, refusals |
| `golden_sql/` | the SQL MetricFlow must generate, identical at every tier |
| `dbt_taxi/` | the NYC taxi suite: staging, marts, semantic layer, saved queries, oracles, traps, refusals |
| `golden_sql_taxi/` | the golden SQL for the taxi suite |
| `slbench/` | the harness: data generation, launching, measuring, reporting |
| `infra/` | Terragrunt units (network, lake, runner); see [infra/README.md](infra/README.md) for diagrams |
| `eval/` | plain-English questions for the agent eval; the code is `slbench/agent_eval.py` |
| `results/` | raw JSONL results per run (git-ignored) |

## Not in scope

- **Many writers.** DuckDB allows one writer per database file, which matches the workload.
- **A served semantic-layer API.** The dbt Semantic Layer API isn't open source; consumers use `mf` or Python.
- **Tiers above SF100.**

Stack: dbt-core 1.12, dbt-duckdb 1.11, DuckDB 2.0.1, MetricFlow 0.214 (Apache-2.0), Terragrunt/Terraform, AWS eu-north-1.
