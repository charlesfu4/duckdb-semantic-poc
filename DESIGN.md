# Candidate A: one semantic layer, one generator, scale as the only variable

## Problem

The PoC must produce evidence for two claims. First, a semantic layer defined once in dbt can answer hard analytical questions correctly on DuckDB. Second, DuckDB on AWS keeps doing so as data grows, and we learn where it stops. The shape is non-obvious because the two claims fight each other when datasets change per tier. If tier S is jaffle-shop and tier L is NYC taxi, a slow or wrong answer at L could come from the data, the model, or the scale, and the same queries cannot run at every tier. Constraints from grounding: AWS `eu-north-1`, Terragrunt with an existing state bucket and lock table, `uv` for Python, dbt-duckdb, one person can rebuild and tear it down, and the result must be measured.

## Usage (caller's view)

### Operator: run the proof

```sh
make infra                 # once: VPC (no NAT), S3 bucket, IAM, launch template, budget alarm
make bench TIER=xs         # laptop, ~1 min: generate SF0.1, dbt build, run suite, check oracles
make bench TIER=l          # spot r7gd.4xlarge: generate SF100 to S3 if missing, build, run, self-terminate
make bench-all             # xs s m l xl
make bench TIER=break      # SF1000 on the xl box with a memory_limit sweep; failures are findings
make report                # one table: saved query x tier -> oracle_match, cold, warm p50, RSS, spill, status
make destroy               # pulls results/ locally, reaps instances, terragrunt destroy
```

`make bench` is the whole interface. The tier picks the scale factor, the box, and the memory cap. The dbt project, the semantic YAML, and the query suite are identical at every tier, and the harness proves it. The compiled SQL hash must equal `golden_sql/<query>.sql` at every tier.

### Consumer: ask the semantic layer

On a built tier (or the laptop at `xs`), from `dbt/`:

```sh
# 1. Chasm trap: return rate by store state and year, two facts, period and cohort attribution.
mf query --saved-query return_rate_by_state_year

# 2. Semi-additive on a fiscal calendar: closing stock per 4-4-5 period. A naive SUM is ~260x too big.
mf query --metrics units_on_hand --group-by metric_time__fiscal_period,warehouse__state

# 3. SCD2 as-of: revenue by the category the item had *when sold*, 2001 onward.
mf query --metrics store_net_paid,store_margin --group-by item__category,metric_time__fiscal_year \
  --where "{{ TimeDimension('metric_time', 'day') }} >= '2001-01-01'"
```

All three ran on TPC-DS SF0.1 in this session. The saved queries behind 1 and 2, and the unfiltered form of 3 (`net_paid_by_category_asof`), matched hand-written oracle SQL row for row (measured, see Evidence).

### Results a reader gets

```text
saved_query                       tier  sf    oracle  cold_ms  warm_p50  peak_rss  spill   status
return_rate_by_state_year         m     10    match   ...      ...       ...       0       ok
net_paid_by_category_asof         break 1000  -       ...      -         ...       ...     oom @100GB
```

## Shape

### Load-bearing decisions

1. **The dataset is TPC-DS at every tier.** Only the scale factor moves (0.1 → 1000, a 10,000x range). TPC-DS already contains most of the hardships, and they are measured, not assumed. The ones it lacks (fiscal calendar, cohort attribution) are added in dbt models. See the hardship matrix.
2. **The semantic layer is MetricFlow OSS through `mf`, on dbt-core 1.12 with the latest YAML spec.** MetricFlow is Apache-2.0 from 0.209.0 ([dbt Labs](https://www.getdbt.com/blog/dbt-labs-affirms-commitment-to-open-semantic-interchange-by-open-sourcing-metricflow)). `dbt-metricflow` 0.16.0 pins `dbt-core>=1.11,<1.13` ([PyPI](https://pypi.org/project/dbt-metricflow/)), which rules out dbt v2. The pins in `sketch/pyproject.toml` were installed together in this session, and `mf validate-configs` passed with 0 errors on the full sketch YAML.
3. **Raw lives in S3 as Parquet. Marts are native DuckDB tables on instance-store NVMe. The semantic layer reads only the marts.** S3 is the durable, re-creatable source of truth. The local file is the serving copy, and NVMe is the spill disk. The warehouse file has the same name on every tier, so MetricFlow renders byte-identical SQL.
4. **There is one ephemeral spot EC2 box per run, sized by tier, and it terminates itself.** There is no server, no NAT, and no long-lived compute. Terraform owns only what outlives a run: bucket, IAM, launch template, budget.
5. **Correctness is part of the benchmark.** Every saved query has a hand-written oracle (`dbt/oracles/<name>.sql`) that is run and compared at every tier. A saved query without an oracle fails before any timing, and so does an oracle without a saved query. An optional `traps/<name>.sql` holds the naive SQL a person would write. The report shows how wrong it is, which is the argument for having a semantic layer.

### Tiers (`tiers.yml` is the single source)

| Tier | SF | store_sales rows | Raw Parquet (zstd) | Where it runs | memory_limit | Data : RAM |
|---|---|---|---|---|---|---|
| xs | 0.1 | 288,464 (measured) | ~30 MB (est.) | laptop / CI | 4GB | tiny |
| s | 1 | 2,880,404 (measured) | ~0.26 GB (est.) | r7gd.large, 16 GiB, 118 GB NVMe | 12GB | 1:60 |
| m | 10 | ~28.8M (est.) | 2.6 GB (measured) | r7gd.xlarge, 32 GiB, 237 GB | 24GB | 1:12 |
| l | 100 | ~288M (est.) | ~26 GB (est.) | r7gd.4xlarge, 128 GiB, 950 GB | 100GB | 1:5 |
| xl | 300 | ~864M (est.) | ~78 GB (est.) | r7gd.8xlarge, 256 GiB, 1900 GB | 200GB | 1:3 |
| break | 1000 | ~2.88B ([Huawei](https://support.huaweicloud.com/intl/en-us/pwp-910-dws/dws_13_00018.html)) | ~260 GB (est.) | same r7gd.8xlarge | 200 → 100 → 50GB sweep | ≥1:1 |

The instance sizes come from [AWS R7g](https://aws.amazon.com/ec2/instance-types/r7g/). R7gd is available in Stockholm ([AWS](https://aws.amazon.com/about-aws/whats-new/2023/12/amazon-ec2-c7gd-m7gd-r7gd-instances-regions)). Inventory grows sublinearly: 11.7M rows at SF1 (measured) against 783M at SF1000 ([Doris](https://doris.apache.org/docs/benchmark/tpcds)). The `break` tier uses the same box as `xl` on purpose. Holding hardware fixed while data passes RAM, then shrinking `memory_limit`, finds the cliff per query.

The data comes from one path. `CALL dsdgen(sf)` runs with the pinned DuckDB on the tier's own box, then `COPY` writes zstd Parquet in rotated files (`FILE_SIZE_BYTES`, verified) to `s3://sl-poc-lake-<acct>/tpcds/v2/sf=<sf>/<table>/`. A `_manifest.json` is written last, so a re-run skips generation (idempotent). A crash leaves no manifest and the prefix is overwritten. DuckDB publishes pre-generated `.db` files up to SF300, but they are DuckDB 1.x data. 2.x generates different TPC-DS v4 data ([DuckDB tpcds docs](https://duckdb.org/docs/1.5/core_extensions/tpcds)), so mixing them would break cross-tier comparison. They are rejected.

### Hardship matrix (TPC-DS, measured at SF1/SF0.1 in this session)

| Hardship | Where it lives in TPC-DS | Measured fact | Semantic definition |
|---|---|---|---|
| Multi-fact / chasm trap | store_sales vs store_returns | naive sales⋈returns on (state, year) inflates net_paid ~4,900x at SF0.1 | ratio metric over two semantic models; MF aggregates each then joins (null-safe) |
| Time attribution | returns have a return date and an originating sale date | 1998 TN return rate is 3.1% by period vs 5.4% by cohort | two simple metrics on one column with different `agg_time_dimension` |
| Semi-additive | inventory, weekly snapshot | naive sum 111.5M vs ~430k per quarter at SF0.1 | `non_additive_dimension: {name: snapshot_at, window_agg: max}` |
| SCD2 | item: 9,000 natural keys, 18,000 versions; 63% change category | 7% of sales reference a version not valid on the sale date; Books 50.13M as-of vs 51.00M by surrogate | dimension-only model, `entity type: natural`, `validity_params` |
| SCD2 boundary bug | rec_end_date is inclusive | the next version starts the next day | dbt shifts `valid_to = rec_end_date + 1` (MF is half-open) |
| Role-playing dimension | catalog_sales bill vs ship customer | differ on 10.9% of lines | `unique` entities `bill_customer`, `ship_customer` on dim_customer |
| Many-to-many / non-additive distinct | a ticket spans many categories | 24,000 baskets total vs ~16k *per* category | `count_distinct` grouped through the item join |
| Fiscal calendar | date_dim `d_fy_*` = calendar (0 of 73,049 differ) | none native, so synthesized | 4-4-5 `custom_granularities` on the time spine |
| Null foreign keys | ~4.5% of store_sales have no date or customer | 11.39M (2.4%) lands in a null `metric_time` bucket | kept, not filtered; oracles join null-safely |
| Cumulative / derived | store + catalog channels | n/a | `grain_to_date: year`; derived `input_metrics` |

What the hardest three look like (from `sketch/dbt/models/marts/_semantic.yml`, validated):

```yaml
# Semi-additive closing balance on a 4-4-5 calendar
- name: fct_inventory
  semantic_model: {enabled: true, name: inventory}
  agg_time_dimension: snapshot_at
  columns:
    - {name: inventory_snapshot_id, entity: {type: primary, name: inventory_snapshot}}
    - {name: item_id, entity: {type: foreign, name: item}}
    - {name: warehouse_sk, entity: {type: foreign, name: warehouse}}
    - {name: snapshot_at, granularity: day, dimension: {type: time}}
  metrics:
    - name: units_on_hand
      type: simple
      agg: sum
      expr: quantity_on_hand
      non_additive_dimension: {name: snapshot_at, window_agg: max}

# SCD2: dimension-only (SCD2 models cannot hold simple metrics), joined as-of on the natural key
- name: dim_item_history
  semantic_model: {enabled: true, name: item_history}
  primary_entity: item
  columns:
    - {name: item_id, entity: {type: natural, name: item}}
    - {name: valid_from, granularity: day, dimension: {type: time, validity_params: {is_start: true}}}
    - {name: valid_to,   granularity: day, dimension: {type: time, validity_params: {is_end: true}}}
    - {name: category, dimension: {type: categorical}}

# Chasm trap + time attribution: one column, two clocks, two ratios
- name: fct_store_returns
  agg_time_dimension: returned_at
  metrics:
    - {name: store_return_amt, type: simple, agg: sum, expr: return_amt}
    - {name: store_return_amt_by_sale_date, type: simple, agg: sum, expr: return_amt, agg_time_dimension: sold_at}
metrics:
  - {name: store_return_rate,        type: ratio, numerator: store_return_amt,              denominator: store_net_paid}
  - {name: store_return_rate_cohort, type: ratio, numerator: store_return_amt_by_sale_date, denominator: store_net_paid}
```

MetricFlow refuses foreign-to-foreign and primary-to-foreign joins as fan-out ([join logic](https://docs.getdbt.com/docs/build/join-logic)). Fan-out protection is therefore structural. The design's job is to model entities correctly, not to police SQL.

### Core types (`sketch/slbench/`)

- **`tiers.Tier`** is frozen. It holds `sf`, `runner: LocalRunner | Ec2Runner`, `memory_limits` (a one-item tuple, or the sweep), `lake_prefix` (derived from `lake_root` + `sf`, never configured), timeouts, and repeats. `load_tiers` is the only validator.
- **`suite.SuiteQuery`** holds a saved-query name, the MetricFlow SQL with its hash and `compile_ms`, the oracle SQL, and an optional trap SQL. `load_suite` compiles in-process with `MetricFlowEngine.explain(MetricFlowQueryRequest.create(saved_query_name=...))`, so compile time excludes CLI start-up. It raises `SuiteError` before any timing if the saved-query set and the oracle set differ, or if SQL drifts from golden.
- **`record.QueryResult`** holds a `RunContext`, `saved_query`, `sql_sha256`, `compile_ms`, and `outcome: Ok | Failed`. `Ok` carries `oracle_match`, `trap_rel_error`, cold, warm p50/p95, peak RSS, and peak spill. `Failed.kind` is `oom | timeout | error`. A failure is a typed result, not a crash. Each run appends to its own `results/run_id=.../results.jsonl`, so concurrent tiers never share a file.
- **`measure.measure`** runs each query in a child process so a kernel OOM kill becomes `Failed("oom")`. It is the only module that measures anything.

Flow: `cli.run` → `lake.ensure_tpcds` (idempotent) → `dbt build` (timed) → `suite.load_suite` → for each memory_limit and query, `measure` → `record.append`. Tracing it takes three files.

**Interface depth.** The public surface is `make bench TIER=…` plus `make report`. Behind it sit generation, caching, EC2 lifecycle, compile/execute split, cache dropping, OOM capture, oracle comparison, and golden-SQL drift detection. Tier config exposes only scale, box, and memory cap. Internal stages like the generator or file layout are not configurable.

### Where DuckDB is expected to break, and what the design does

These are predictions (guesses) unless marked as measured.

1. **Generation, not querying, is first.** `dsdgen` is single-threaded: 131 s of wall time against 130 s of user CPU at SF10 (measured). Linear extrapolation gives ~22 min at SF100, ~65 min at SF300, and ~3.6 h at SF1000. The design generates once per SF, caches behind a manifest, and records `generate_s` as a result.
2. **Count-distinct and multi-blocking-operator plans.** `store_customers` and `store_baskets` keep large hash states. The semi-additive plan is a self-join plus a time-spine join plus a group-by, and the SCD2 plan is an inequality join. DuckDB spills joins, aggregates, sorts, and windows, but "queries with multiple blocking operators may still run out of memory" ([DuckDB tuning](https://duckdb.org/docs/1.5/guides/performance/how_to_tune_workloads)). The design response: `temp_directory` on NVMe, `preserve_insertion_order=false` (verified to apply via the profile), the `break` memory sweep, and peak spill recorded per query. If the SCD2 as-of join is the first to fail, the fallback lives in dbt, not the semantic layer. Materialize `category_at_sale` onto the fact so MetricFlow sees a plain categorical. That fallback is not built until a result demands it.
3. **dbt build at SF1000.** CTAS of ~2.9B fact rows joined to item and date writes a DuckDB file roughly the size of the raw data onto 1.9 TB NVMe. `dbt_build_s` and `warehouse_bytes` are recorded per tier.
4. **Many readers, one writer.** DuckDB allows one writer process, and the workload is shaped for it: one `dbt build` writes `warehouse.next.duckdb`, which is renamed over `warehouse.duckdb`, and N `read_only` processes read the published file. Tier key `readers: [1, 4, 8]` measures N concurrent readers, each with `memory_limit / N`. Local xs numbers are in unit 2a below. Whether N readers scale on a bigger box, and where the shared-nothing memory split starts to OOM (guess: the count-distinct and SCD2 plans, first), is for the EC2 tiers to show. Writes while readers are live are measured only as far as the publish test proves: readers are not blocked.

### AWS footprint, cost, teardown

| Resource | Lifetime | Cost |
|---|---|---|
| VPC, 3 public subnets, S3 gateway endpoint, no NAT | `make infra` → `destroy` | $0 idle |
| S3 bucket `sl-poc-lake-<acct>`: `tpcds/`, `code/` (14-day expiry), `results/` | same | ~367 GB at all tiers incl. break ≈ $8–9/month (est. at ~$0.023/GB-mo list; check eu-north-1) |
| IAM role + instance profile (S3 bucket-scoped, SSM), SG with no ingress, launch template (AL2023 arm64) | same | $0 |
| AWS Budget alarm at 80% of $50 on tag `Project=sl-poc` | same | $0 |
| Spot r7gd box per run, `shutdown -h +360` dead-man, `InstanceInitiatedShutdownBehavior=terminate` | one run | on-demand ≈ $0.144/h (large), $0.287/h (xlarge) ([devzero](https://www.devzero.io/instances/aws/regions/eu-north-1)); 4xlarge ≈ $1.15/h and 8xlarge ≈ $2.30/h by linear scaling (est.) |

A full sweep, priced on-demand with guessed durations, comes to about $25. That is s $0.07 + m $0.22 + l $1.7 + xl $7 + break $14. Spot lowers it, and the public IPv4 charge is negligible. Idle cost is S3 only.

Teardown is `make destroy`. It pulls `results/` to the laptop, runs `slbench reap` to terminate every instance tagged `Project=sl-poc`, then runs `terragrunt run --all destroy`. The bucket has `force_destroy = true` because its only irreplaceable content was just pulled. The state keys live under `sl-poc/` in the existing state bucket.

### What the system deliberately does not do

It runs no semantic-layer server: the dbt Semantic Layer APIs stay proprietary, and `mf` is the OSS consumer. It does not use Airflow/Cosmos, because a one-shot benchmark needs no scheduler. It uses no DuckLake or Iceberg. It supports two datasets, TPC-DS and NYC taxi, and each needs its own dbt project. It does not run multi-user load tests.

## Agent eval

Claim under test: for a model answering business questions, the semantic layer yields more correct answers than raw SQL. Only the interface differs between arms.

- **Questions are data.** `eval/questions.yml` maps each question to an oracle (`dbt/oracles/`) or a refusal (`dbt/refusals.yml`). Wording avoids metric and dimension names and the hard-case trick, but states the business definition where the question is otherwise ambiguous (for example "the category each item had when it was sold"). Taxi questions sit in the same file with `dataset: taxi`.
- **Arms.** Same model, system prompt, temperature, seed per sample and budget of 6 tool calls. A: schemas of the `main` marts from `information_schema`, tool `run_sql` on a read-only DuckDB connection. B: metric names, types and descriptions, entities, and the `entity__dimension` names from the semantic manifest, tool `query_metrics` compiled in-process by MetricFlow (the same `explain` path as `slbench`) and executed on the same read-only connection. Planning errors go back to the model as text. The metric descriptions in `_semantic.yml` exist for arm B; arm A has no equivalent text, which is part of what a semantic layer provides.
- **Scoring is mechanical.** `answers_match` tries column permutations of equal arity (names and row order ignored, null-safe, 1e-9 relative, or rounded as described below) against the oracle rows. The scored result is the last successful tool call. A refusal question passes only on a reply starting `CANNOT_ANSWER`. No LLM judge.
- **Harness errors are not wrong answers.** Ollama truncates a prompt silently past its context length, so each attempt records the maximum prompt tokens and is flagged `context_overflow` when prompt plus output reaches 90% of `EVAL_CONTEXT`. Tool output echoed to the model is capped at 50 rows and 400 error characters.
- **Caveat.** The default model is a local 20B model (gpt-oss:20b), much weaker than Claude. The result speaks to weak models. Swap the backend by env to test a strong one. With 3 samples per question the per-question rates are coarse.

Results below use gpt-oss:20b, 3 samples per question per run, on `xs` and `taxi_xs`. They were scored again with `--rescore` after the two scorer fixes, which re-runs each attempt's final request and changes no model output.

| Dataset | Runs | raw SQL | semantic layer |
|---|---|---|---|
| TPC-DS | 3 | 19/81 (8, 6, 5 of 27) | 64/81 (21, 21, 22 of 27) |
| Taxi | 1 | 16/27 | 25/27 |

**TPC-DS, per question over 9 attempts (raw / semantic).** Units on hand by store state 9 / 9. Net paid by month 7 / 8. Catalog by ship vs bill country 3 / 8. Customers and YTD by month 0 / 9. Store net paid by return date (refusal) 0 / 9. YTD by month rollup 0 / 7. Net paid by category 0 / 6. On hand by fiscal period and warehouse 0 / 6. Return rate by state and year 0 / 2. Raw SQL failed the same way in every run: a YTD that never resets, the item's current category instead of the one recorded at sale, and an answer to the sales-to-returns question instead of a refusal. The semantic arm's weak spot is the return rate (2 of 9, all in run 1), and it refused an answerable question 8 times across 6 questions. Median latency rose from run to run (raw 59.5, 69.7 and 97.0 s) on a machine busy for hours, so latency is not compared.

**Taxi, per question over 3 attempts (raw / semantic).** Fare and trips by fleet 2 / 3. CBD fee by month 2 / 2. Card tip rate by borough 0 / 3. Fare per mile by borough 2 / 3. Median trip minutes by borough and hour 3 / 2. Airport trips by month 1 / 3. Rolling 28 days 3 / 3. Tip rate by payment type (refusal) 0 / 3. Trips by driver (refusal) 3 / 3. Peak prompt was 2517 tokens, with no context overflow.

What raw SQL got wrong on taxi. It averaged per-trip ratios instead of dividing sums (`AVG(tip / base_fare)`), joined the borough lookup on `raw_zones` so unknown zones formed an eighth group, and filtered tips with `tip > 0` instead of the tip-eligible trips. Once it read the unfiltered `stg_trips` for CBD fee, and once it unioned overlapping staging tables. It tripped on `do` as a column alias and wrongly refused. On the payment-type refusal it never found that the fleets cannot be compared: all three attempts spent all 6 calls, mostly on binder errors, and the last result counted as an answer. The semantic arm failed twice. One attempt sent `order_by` items as objects, which the harness then crashed on for all 6 calls. One median query added an airport filter the question did not ask for, so it returned 144 rows instead of 168.

Two scorer fixes, made after the runs.

- **Rounding.** The 1e-9 tolerance failed two raw CBD fee answers that were right but rounded to 2 places. An answer with at most 6 decimal places now passes when it is within half a unit of its last place and within 1% of the oracle. 0.49 passes for 0.4858; 0.01 fails for 0.0132. Rescoring flipped those two attempts and nothing else in all four runs.
- **`order_by` shapes.** Models sent `{name: "DESC"}`, `[name, "desc"]` and `{"metric": name, "direction": "desc"}`, and the harness crashed on them. These now map to MetricFlow's `name` or `-name`, and any other shape returns an error the model can read. The crash hit three semantic attempts across the four runs. Two recovered with a later call and passed. The third, taxi CBD fee, never got a successful call. Rescoring cannot recover it, because the model never saw the call succeed, so it stays a failure.

Caveats.

- The raw arm sees the conformed `fct_trips` and the `raw_*` views, so the data-quality contract is already applied for it. The gap would likely be wider against raw files.
- `taxi_xs` holds yellow and green only, so the fhvhv hard cases (fare conformance, tip eligibility on all trips) are not exercised.
- The catalog now lists dimensions for every entity key, which also changes the TPC-DS semantic prompt (customer `bill_` and `ship_` roles). The TPC-DS runs predate that change.
- Taxi is one run. A single flip moves a taxi cell by a third.

## Synthesis decision

Arena: two runners (A on opus, B on sonnet), cross-judged by fable. The judge and the picker both chose **A as the base**. A ran the same saved queries at every tier and checked them against oracles, its YAML passes `mf validate-configs` on the latest spec, and its instance family (r7gd) is offered in eu-north-1.

Both runners reached the same core design without seeing each other's work: TPC-DS as the scale ladder, OSS MetricFlow, a disposable EC2 box per tier, and an oracle per query. That agreement supports the design, so no runner's design was averaged with the other.

Grafted from B:

1. **Refusal rows.** `refusals.yml` lists queries MetricFlow must reject. One example is `units_on_hand` grouped by `store__state`, because inventory has no store entity. Each one is recorded as `refused_as_expected` or as a failure. This proves the fan-out protection works instead of assuming it.
2. **Predictions as data, and a limiter per result.** Each tier gets `expect:` entries in `tiers.yml`. Every `QueryResult` carries a `limiter` (cpu / io / spill / single_thread / none), classified by a pure function. The report lists which predictions a run proved false.
3. **`tiers.yml` instead of `tiers.toml`.** Terragrunt reads the same file with `yamldecode`. Terraform has no TOML decoder, so a TOML file would mean a second, hand-synced list of instance types.
4. **A real-data probe, not a tier.** NYC TLC HVFHV runs as an optional probe on tier `l`. It adds role-playing pickup/dropoff zones, schema drift absorbed by `union_by_name`, and dirty timestamps. It is designed, but not built in the first implementation unit. *Superseded 2026-12-01: NYC TLC became its own dataset with tiers taxi_xs/s/m (see the taxi section).*
5. **A weighted many-to-many bridge** is noted as a follow-up. TPC-DS covers many-to-many only through count-distinct baskets.

Rejected from B:

- The legacy spec on dbt-core 1.11. A showed the latest spec validates on 1.12.
- The `r6id` instances. eu-north-1 doesn't offer them (the judge checked with `describe-instance-type-offerings`).
- One Terragrunt unit per tier.
- A storage axis (S3 vs local) on every query. That would be a second way to run each query.
- A separate `mini` semantic model set. It would make the xs tier run different queries from the others.

The judge also found that A had 6 saved queries but only 3 oracles. The first implementation unit closes that gap: the oracle-pairing rule stays, and the missing oracles get written.

## Tradeoffs accepted

- We accept synthetic TPC-DS data in exchange for one controlled variable (scale), exact oracles, and identical SQL at every tier. Real-world messiness is covered by TPC-DS's own measured dirt: nulls, SCD2 violations, and inclusive end dates.
- We accept two synthesized hardships in dbt (the 4-4-5 calendar and cohort attribution via `sold_at` on returns). They are real modeling work a team would do, and TPC-DS lacks them natively.
- We accept dbt-core 1.12 and the Python adapter, not dbt v2. OSS MetricFlow pins dbt-core below 1.13, and v2 catalogs are not in the Python adapter ([DuckDB blog](https://duckdb.org/2026/09/22/dbt-fusion)).
- We accept materializing marts on local NVMe, which costs build time per run, in exchange for measuring DuckDB rather than S3 latency. The build time is reported, not hidden.
- We accept not using DuckDB's pre-generated `.db` files, which would save hours, so that every tier comes from one generator version.
- We accept running the oracle at every tier, which roughly doubles runtime, because "correct at SF1" says nothing about "correct at SF1000" when spilling paths differ.

## Alternatives considered

- **A different dataset per tier** (jaffle → NYC TLC → TPC-DS). Rejected because it varies three things at once and cannot run one suite across tiers. NYC TLC is not a knob. It is fixed monthly files (yellow 2024-01 is 50 MB and HVFHV 2024-01 is 473 MB, measured by HEAD on the TLC CDN), its S3 bucket refuses anonymous listing (measured), and its hardships (role-playing pickup/dropoff zones) are a subset of TPC-DS's.
- **Cube, or boring-semantic-layer/Ibis.** Cube's pre-aggregation cache would measure Cube, not DuckDB, and it adds a server. BSL is not dbt-native. Both expose more to the operator for less evidence about dbt.
- **Lambda or Fargate compute.** Lambda caps at 10,240 MB memory and 10 GB `/tmp` ([AWS](https://docs.aws.amazon.com/lambda/latest/dg/configuration-ephemeral-storage.html)), so it ends at tier m. Fargate tops out at 200 GiB ephemeral EBS ([AWS](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_EphemeralStorage.html)), has no local NVMe for spill, and offers 244 GiB at best on 32 vCPU ([AWS](https://aws.amazon.com/about-aws/whats-new/2026/06/amazon-ecs-fargate-32vcpu)). The EC2 r7gd box offers 1.9 TB NVMe at 256 GiB.
- **Serving directly from S3 Parquet, DuckLake, or Iceberg.** This measures object-store latency and catalog plumbing, not the semantic layer. DuckLake/Iceberg catalogs in dbt need v2 ([dbt docs](https://docs.getdbt.com/docs/build/iceberg/adapters/duckdb-iceberg-support)), which MetricFlow OSS cannot use. It is a good follow-up once the scale curve exists.
- **MotherDuck.** It is not self-hosted on AWS, which is the claim under test.

## Implementation reconciliation

Implementation unit 1 (local `xs` tier). Deviations from the text above, each found by running it.

1. **The golden SQL in the scaffold was corrupt.** Four of six files (`catalog_by_ship_vs_bill_country`, `customers_and_ytd_by_month`, `net_paid_by_category_asof`, `return_rate_by_state_year`) had lost their first `WITH ..._cte AS (` line, so no compile could match them. Golden is now `explain(...).sql_statement.without_descriptions.sql`, the text `mf --explain` prints, hashed after `strip()`. All six were regenerated with `--update-golden`. The "compiled SQL equals golden at every tier" claim is only checked from this commit on.
2. **`store_net_paid_ytd` at month grain is not month-end YTD.** MetricFlow's cumulative default (`period_agg: first`) reports the YTD on the first day of the month that has one. For Jan 1998 that is Jan 2 (first sale day), not Jan 1. The oracle encodes this documented behaviour. If the business wants month-end YTD, the metric needs `period_agg: last`, which is a definition change and not made here. Months with no sales in a year that already has sales show `store_customers = NULL`, not 0.
3. **Refusals carry a positive control.** A refusal only counts when `control` (the same group-by on a metric that may answer it) compiles. Otherwise a misspelt name would pass as a refusal. Outcomes are `refused_as_expected`, `answered_should_refuse`, `control_failed`; the last two fail the run.
4. **`pyproject.toml` gained `pyyaml` and a hatchling `build-system`.** Without it `uv run slbench` has no entry point. No pin changed; all pins resolved together.
5. **In-process MetricFlow holds the DuckDB write lock.** dbt-duckdb keeps the instance in `DuckDBConnectionManager._ENV` (a private attribute), so `suite.release_warehouse` closes it before the read-only measuring children start. A dbt-duckdb upgrade can break this; the failure is loud (lock error).
6. **Cold is "fresh process", not "cold page cache" on the laptop.** The OS cache is not dropped locally (needs root; EC2 only). RSS and spill are sampled every 100 ms by the parent and frozen when the warm runs end, so short queries can under-read both. RSS also takes the child's `ru_maxrss`.
7. **Failure policy.** `oom` and `timeout` are findings and do not fail the run. `error`, an oracle mismatch, or a refusal outcome other than `refused_as_expected` exit nonzero.
8. **Unbuilt.** EC2 paths (`launch`, S3 lake and results, `reap`) are still `NotImplementedError`. `trap_rel_error` is written to the JSONL but not printed in the table. `tiers.yml` `expect:` entries for `s` to `break` are guesses.

Owner decisions, 2026-11-30 (the user answered the open questions):

9. **Synthetic data is enough for this stage.** The NYC TLC real-data probe is out of scope. *Reversed 2026-12-01: the owner asked for real-world validation, so NYC TLC runs as a second dataset (taxi section).*
10. **SCD2 counts the category the sale row recorded,** not the category as of the sale date. The `item` entity is the version surrogate `item_sk` on every fact. `dim_item_history` (natural key + `validity_params`) is deleted and replaced by `dim_item`. Saved query `net_paid_by_category_asof` is renamed `net_paid_by_category`, with a new oracle and golden file. The hardship is still shown: `traps/net_paid_by_category.sql` joins on the natural key `i_item_id` and inflates net paid by +99.9% at SF0.1, because there are about 2 versions per key.
11. **The workload is many readers and one writer.** This fits DuckDB: one `dbt build` writes, and any number of `read_only` connections read. The "concurrency out of scope" line under *Where DuckDB is expected to break* no longer holds; the next unit measures it (see *Open questions*).

Bug found while applying 10:

12. **`_is_metric` never matched.** It tested the type string against `"NUMBER"`, but DuckDB 2.x reports `DECIMAL(38,2)`, `BIGINT`, and so on. Every column was treated as a key. The effects: `trap_rel_error` was always null; oracle comparison was exact, with no tolerance (stricter than intended, so earlier `match` results stand); and `result_digest` did not round. Columns are now classified by name: MetricFlow names every group-by column with `__` and metric names never contain it. The unit test had used the same fake `"NUMBER"` type, which is why it passed; it now uses real DuckDB type strings. After the fix, the traps measure +4,788x (chasm) and +99.9% (natural-key SCD2).

Unit 2a (many readers, one writer; local only).

13. **Atomic publish.** `dbt build` runs with `SL_WAREHOUSE_FILE=warehouse.next.duckdb` (a profile env var; default `warehouse.duckdb`), then `os.replace` over `warehouse.duckdb` (`slbench/publish.py`). It refuses to publish if `warehouse.next.duckdb.wal` exists, and clears a stale next file before building. A test holds a read_only reader process across a publish: it keeps working on the old inode, and a reconnecting reader sees the new data. dbt-duckdb names the catalog from the file stem and does not leak it into tables, so the golden SQL stayed byte-identical (the suite check passes after a build into `warehouse.next.duckdb`); no hack was needed.
14. **In-process MetricFlow no longer opens the live file.** `run()` points it at `.warehouse/mf/warehouse.duckdb`, a scratch file with the same name, so the same catalog and the same SQL, but it never takes a write lock on the file readers use. This changes unit 1 item 5 only in where the lock sits.
15. **Concurrency measurement.** `measure.measure_readers` spawns N reader processes with the same spawn/Pipe/100 ms sampler design as `measure`, and the same `_connect`, `_fetch` and `rows_match`. Each runs the suite `warm_repeats` times in a fresh shuffled order after a barrier ("ready" then "go"). Reader 0 oracle-checks each query once, untimed. Records are `record=concurrency`, with `readers`, p50/p95 over all executions, `qps` (completions / wall of the timed phase), peak of the *summed* reader RSS (a run-wide number, repeated on every query row), and `errors`. A reader that is killed or times out turns its executions into errors; a query with no completed execution is `Failed`. `readers: [1]` (the default) skips the phase. Choices to know: every reader uses the tier's `threads` (no split, so N readers oversubscribe cores on purpose); per-query qps is equal across queries because every reader runs every query the same number of times, so the report adds an `ALL` row with the summed qps; cold/page-cache effects are not isolated.
16. **Unverified or open.** Only xs on a laptop was run. Whether `memory_limit / N` is the right split on EC2 (versus giving each reader the full cap and trusting the OS) is a design question the table can not answer yet.

Implementation unit 2b (EC2 path, code only; nothing here has touched AWS). Deviations and decisions:

17. **Tier scope changed by the owner.** `tiers.yml` is now the authority (the tier table above is older). `s` is SF1 on r7gd.large. `m` is SF10 on r7gd.xlarge with `memory_limit_sweep: [24GB, 4GB, 1GB, 512MB]`. `l` is SF100 on **r7gd.xlarge** (data about equals RAM), sweep `[24GB, 12GB]`. `xl` and `break` stay but carry `enabled: false`; `make bench-all` runs `slbench tiers` (enabled names only), and `make bench TIER=xl` still works. The `expect:` entries for s/m/l are new guesses; `net_paid_by_category_asof` in them was a stale name from before unit 1's rename.
18. **Profile discipline.** `slbench.aws.session()` is the only session factory. It reads `SL_AWS_PROFILE` and exits with a message when it is unset; it ignores `AWS_PROFILE` and the default profile. On the box, user-data sets `SL_ON_EC2=1` and the session uses the instance role. Terragrunt reads the same variable with `get_env("SL_AWS_PROFILE")` (no default) for both provider and backend. The state bucket and lock table come from `SL_TG_STATE_BUCKET` (required, so the repo names no real bucket) and `SL_TG_LOCK_TABLE` (default `tg-lock-table`).
19. **Lake upload is stage-then-upload, not `COPY ... TO 's3://'`.** The box generates zstd Parquet onto NVMe, clears the S3 prefix, uploads with boto3, and writes `_manifest.json` last. This makes the manifest-last rule testable with a fake client and needs no DuckDB S3 secret during generation. Cost: the data is written to NVMe once more than a direct COPY would (about 26 GB at SF100, which fits). The old `Path(lake_prefix).parent` also turned `s3://` into `s3:/` in the dbt `lake_root`; fixed with a string split.
20. **Results reach S3 from user-data, not from `record.py`.** `record._write` still raises for `s3://` and is untouched (unit 2a owns that file). The box writes `results/` locally, a background loop and the exit trap copy `*.jsonl` to `s3://<bucket>/results/`, and `_DONE` (`rc=N`) is written last. `cli.run` honours `SL_RUN_ID` and `SL_GIT_SHA` so the launcher knows the run id to poll (the code tarball has no `.git`). `RunContext.instance_type` is now real for ec2 tiers.
21. **Infra changes.** The `lake` unit is now a small local module (`infra/modules/lake`) instead of the registry S3 module, so its bucket name derives from `aws_caller_identity` and nothing in HCL needs an AWS call at parse time (`get_aws_account_id()` would). The S3 gateway endpoint moved into `bench-runner`. The budget is $20 and account-wide by default (`budget_filter_by_tag` opts into the `Project` tag filter, which only works once the cost-allocation tag is activated, up to 24 h), with alerts at 80% actual and 100% forecast. Provider pinned `>= 5.46, < 6.0` because VPC module 5.16.0 predates provider 6. The AMI comes from the SSM public parameter.
22. **The IAM policy is tag-scoped (orchestrator review).** The account behind the only existing profile looks like production. Worker 2b's draft allowed `ec2:Delete*/Modify*/TerminateInstances` on every resource in the region; the orchestrator changed it before commit. Create, run and read stay region-scoped. Every destructive EC2 action now requires `aws:ResourceTag/Project = sl-poc`. Launch tags volumes as well as instances. Untested until the first live `make infra` / `make destroy`.
23. **Not provable offline.** The NVMe device lookup and `mkfs.xfs` in user-data, `uv` install on AL2023, dbt reading `s3://` through the instance credential chain, spot capacity and quota in eu-north-1, and Terragrunt 0.96 `run --all` plus the unchecked `terragrunt hcl validate` path (its dependency lookups read remote state, so it was not run). `terraform validate` passed on both modules and on the pinned VPC module; `terragrunt hcl fmt --check` is clean.

Merge of 2a and 2b (orchestrator):

24. **The AWS tiers measure concurrency too.** `m` has `readers: [1, 4, 8]` and `l` has `[1, 4]`, so the many-readers-one-writer workload (decision 11) is measured on EC2 and not only on the laptop. The reader phase runs at every memory cap in a sweep, so `m` runs 4 caps x 3 reader counts. If that makes runs too long, limit the reader phase to the first cap.
25. **Live apply (first AWS contact).** The runner unit failed `terragrunt plan` with `Unknown variable "dependency"` because its mock outputs were allowed only for `validate`, and the dependencies had no state yet. Mocks are now allowed for `plan` too; `apply` still reads real outputs. Apply order was network, lake, runner (13 + 3 + 8 resources), with no AccessDenied for the scoped role, so the tag-scoped policy of item 22 worked for create. The state bucket settings were untouched (`disable_bucket_update`). `make destroy` is still untested live.
26. **Tier s ran live on the first attempt, with no fixes to user-data.** Spot r7gd.large in eu-north-1, 12 min wall. The NVMe mount, `uv` install on AL2023, dbt reading `s3://` Parquet via the instance role, and results sync to S3 all worked. All 6 oracles matched, and both refusals were `refused_as_expected`. `customers_and_ytd_by_month` takes ~43.7 s at SF1 against 0.06 to 0.47 s for the other five, so it is the first query to watch at tiers m and l. Still unproven: tiers m and l, the memory sweep and reader phases on EC2, the dead-man switch, and `make destroy`.

Before tiers m and l (orchestrator):

27. **Cumulative metrics on line-grain facts scale as rows x days.** MetricFlow compiles `store_net_paid_ytd` into a range join between every time-spine day and every raw fact row earlier in the year (`golden_sql/customers_and_ytd_by_month.sql`). It does not roll up to days first. Measured: 1.9 s at SF0.1 (laptop) and 43.7 s at SF1 (r7gd.large). The mitigation is a modelling choice: the daily rollup `fct_store_sales_daily`, with `store_net_paid_ytd_rollup` defined on it. It gives the same answer in 9 ms at SF0.1 (oracle match; saved query `ytd_by_month_rollup`). Both stay in the suite, so m and l show the cliff and the fix side by side.
28. **Run time is bounded for m and l.** `warm_repeats: 2`. The reader phase runs at the first memory cap only (cli.py). `query_timeout_s` is 2400 on m and 1800 on l; it covers cold + warm + oracle for one query. Without this, tier m could pass the 6 h dead-man.
29. **The first m and l runs (a1bcd3f) exposed three measurement bugs.** None was a DuckDB limit. Their correctness results stand; their timing for the faulty cells does not, so both tiers were rerun.
    - *The trap was inside the query's timeout.* `return_rate_by_state_year` was recorded as `timeout` at every cap on m and l, but it took 0.5 s in the reader phase. The cause was its naive chasm-join trap: at SF0.1 it builds 1.34 billion join rows from 288k sales (8 s, against 9 ms for the MetricFlow query), and it grows with SF squared. Now the child reports the query's result first, then runs the trap under its own `TRAP_TIMEOUT_S` (300 s). `Ok.trap_status` records `ok`, `timeout` or `error`. A trap timeout is a finding about naive SQL, not about the query.
    - *Peak RSS was the parent's.* Every m sweep row showed 3,682,287,616 bytes, including a 14 ms query, and every l row about 23.7 GB. Linux keeps `ru_maxrss` across `exec`, so a spawned child inherits its parent's peak. The child now reports `VmHWM` from `/proc/self/status`, which belongs to its own address space. `ru_maxrss` remains only for macOS.
    - *One slow query voided the reader phase.* At l, reader 0's untimed oracle check never finished the line-grain YTD query, so no reader got to "ready" and all 14 cells said `timeout`. At m, 8 readers running the 218 s YTD query missed the shared deadline and lost every other query's numbers. Readers now run only the queries that were `ok` alone at that cap with p50 at most `READER_MAX_P50_MS` (60 s). The run log names the queries left out. Concurrency measures interactive queries; a query that takes minutes alone is not one.

## NYC taxi suite (second dataset, same harness)

TPC-DS is clean, synthetic, and one fixed schema. The taxi suite runs the same two claims on NYC TLC trip records (yellow, green, fhvhv), which have schema drift, three money vocabularies, and dirty rows. Tier names stay unique across datasets, so run ids, "latest run per tier" and the results layout are unchanged. `slbench/datasets.py` is the registry (dbt project, golden dir, lake path, ensure function, dbt vars); a tier names its `dataset` and takes that dataset's own keys (`sf`, or `window` plus `fleets`).

**Tiers** (measured rows, not estimates). `taxi_xs`: 2024-12..2025-01, yellow+green, 7,245,917 trips, laptop. `taxi_s`: same window, +fhvhv, 48,720,434 trips, r7gd.large. `taxi_m`: 2024-07..2025-06, all three, 285,145,800 trips (6.6 GB of Parquet), r7gd.xlarge with a memory sweep. `taxi_s` and `taxi_m` ran on EC2 in Phase 3. They stay `enabled: false`, so `make bench-all` skips them and `make bench TIER=taxi_m` runs one. Both windows cross 2025-01, where `cbd_congestion_fee` first appears.

**Data-quality contract.** One definition, encoded twice and independently: in staging (`stg_trips`) and in each oracle.

- A trip counts only when its pickup is in the file's month.
- A trip is dropped when its fare is below 0, its distance is below 0, or its duration is 0 or less or over 6 h. Fare is `fare_amount` (yellow, green) or `base_passenger_fare` (fhvhv); duration is the timestamp difference (yellow, green) or `trip_time` (fhvhv). The first rule that fires names the reason.
- Dropped trips go to `fct_trip_rejects` (fleet, month, reason). Measured at taxi_xs: yellow 228,962 of 7,143,597 (3.2%, almost all negative fares), green 971 of 102,320 (0.9%).
- `cbd_congestion_fee`: NULL means 0. A date cutoff is wrong, because 401 yellow and 1,184 fhvhv trips picked up before 2025-01-05 were charged the fee.
- Tip rate counts card trips for yellow and green (`payment_type = 1`) and all trips for fhvhv. `payment_type` 0 (9 to 15% of yellow) and NULL (3.7% of green) are excluded. Cash trips record a tip on about 0% of rows, so cash tips are not recorded.
- Zones 264 and 265 form the "Unknown" borough. Their trips stay in totals and never count as airport trips (airports are the zones named "Airport": EWR, JFK, LaGuardia). They are 4% of fhvhv dropoffs.
- Distance 0 is not a reject. It is left out of fare per mile only.
- Timestamps are naive NYC local time. Daylight-saving gaps and overlaps are noted, not corrected. Real outliers inside the contract (trips of thousands of miles) are kept.

**Phase 0 findings.**

- Schema drift is only `cbd_congestion_fee` (DOUBLE; absent 2024-07..2024-12, present from 2025-01, all fleets), plus the airport column name (`Airport_fee` in yellow, `airport_fee` in fhvhv). There are no INT/DOUBLE flips.
- `read_parquet` over mixed files without `union_by_name` depends on file order: Dec first silently drops the column and later queries get a binder error; Jan first fails with "schema mismatch in glob". With `union_by_name`, December reads NULL. The loader stores files unchanged; the raw views read with `union_by_name`.
- MetricFlow 0.214 swaps the percentile names. `percentile_type: continuous` compiles to `approx_quantile`, while `approximate_continuous` compiles to an exact value. `agg: median` (or `agg: percentile` with no type) compiles to an exact `PERCENTILE_CONT`, which is what `median_trip_minutes` uses. `agg_params` is not valid in this spec.
- Real row counts and per-fleet reject rates are above; the HVFHV reject rate is about 0.01%.

**Shape.** `fct_trips` is one conformed fact (`fleet` dimension, `trip_id` packed into one BIGINT from fleet, file month and file row, because a string key over 285M rows would dominate memory). `fct_trips_daily` is a daily rollup that exists only for the rolling metric, the same lesson as `ytd_by_month_rollup`. `dim_zone` plays two roles (`pickup_zone`, `dropoff_zone`). `time_spine` is built from the tier window.

**Deviations from the plan, and why.**

1. No dbt `sources:` file. Source `meta` is rendered without project macros, so it cannot call the macro that builds the file list for the tier's months. `raw_yellow`, `raw_green`, `raw_fhvhv` and `raw_zones` are views over the lake files instead. The oracles read these views, never a staging model or a mart, so the contract logic is independent; the file reading is shared. A fleet outside the tier gets an empty view with the columns the models and oracles use, so one SQL text runs at every tier.
2. Refusal 1 (tip rate by `payment_type`) is true by construction. fhvhv has no payment type, so `payment_type` lives on `fct_tlc_payments` (yellow and green only), and no entity links it to `fct_trips`. A metric on `fct_trips` grouped by it has no join path. If it were a nullable column on `fct_trips`, MetricFlow would answer with a NULL group instead of refusing. Cost: tip rate by payment type is unanswerable even for yellow and green.
3. The cbd trap is `avg(cbd_congestion_fee)` spread over the window, not a file read without `union_by_name` (Phase 0 showed that fails or drops the column, which is a load error, not a wrong number). The airport and fare traps are unchanged from the plan. The fare-per-mile trap guards the division with `nullif`: DuckDB divides by zero to `inf`, which would not survive the results JSON.
4. `expect.query` is validated when a run starts (against the suite just loaded), not in `load_tiers`, which has no access to the dbt project.

**Measured at taxi_xs (laptop, 4 GB, 4 threads).** All 7 oracles match; both refusals refused. Warm p50 is 1 to 106 ms; the slowest are `fare_per_mile_by_pickup_borough` (106 ms) and `median_trip_minutes_by_borough_hour` (98 ms). `dbt build` takes about 4 s. Trap errors against the oracle: `fare_per_mile` +6,002%, `cbd_fee` +97%, `fare_and_trips` +43%, `card_tip_rate` +30%, `airport_trips` +22%, `median_trip_minutes` +0.9%. The median trap is small because zone medians are close together; it is not zero.

**Phase 3 (EC2 runs of taxi_s and taxi_m).** Deviations, each found before or during the live runs. The measured results are README findings 8 to 15.

5. **The measuring processes open an S3 secret** (3c3f2b0). On EC2 the raw views of deviation 1 point at `s3://`. dbt reads them through the instance role, but the read-only measuring processes opened the warehouse with no S3 access, so every oracle and trap would fail. `measure._connect` now checks for a non-internal view whose SQL names `s3://`, then loads `httpfs` and creates a `credential_chain` secret in `eu-north-1`. TPC-DS warehouses have no such view and connect as before. A test covers the S3 branch of `ensure_taxi`.
6. **The Makefile runs Terragrunt non-interactively, and every target is `.PHONY`** (3111217, a1c86fc). `terragrunt run --all` asks for confirmation before it applies or destroys across units, and a shell with no terminal cannot answer, so `make infra` and `make destroy` pass `--non-interactive`. The `infra/` directory has the same name as the `infra` target, so `make infra` printed "up to date" and ran nothing until the targets were declared `.PHONY`.

## Open questions and risks

- `dsdgen` memory at SF1000 is unmeasured. If it fails on the 8xlarge, should `break` drop to SF600 or use the TPC kit's parallel `dsdgen`, which needs a TPC licence click-through?
- Should SCD2 default to *as-of sale* (current design) or *as-recorded* (surrogate key)? They differ by ~1.7% on Books at SF0.1. That is a business definition, not a technical one.
- The `non_additive_dimension` window takes the latest snapshot across all warehouses in the period, matching the oracle. If a warehouse misses the last snapshot, its stock reads as zero. Add `group_by: [warehouse]` (latest per warehouse) instead?
- DuckDB 2.0.1 is LTS to Oct 2027 ([DuckDB](https://duckdb.org/2026/10/21/announcing-duckdb-200)). Your laptop CLI is 1.5.5. Pin the CLI to 2.0.1 too, so local and AWS data match?
- The S3 module version (`4.6.0`) and `terragrunt run --all` syntax on Terragrunt 0.96 were not checked in this session.

## Evidence gathered this session

All runs were local and no AWS resources were created. On TPC-DS, with DuckDB CLI 1.5.5 at SF1 and SF10, and Python duckdb 2.0.1 at SF0.1:

- `dbt-core 1.12.7`, `dbt-duckdb 1.11.1`, `duckdb 2.0.1`, and `dbt-metricflow 0.16.0` / `metricflow 0.214.0` installed together. `dbt build` passed 9/9 and `mf validate-configs` reported 0 errors on the sketch project, including the latest-spec `semantic_model`, `non_additive_dimension.window_agg`, `custom_granularities`, `validity_params`, `unique` role entities, `input_metrics` derived, and saved queries.
- All 6 saved queries executed. The oracles for `return_rate_by_state_year`, `on_hand_by_fiscal_period_warehouse`, and `net_paid_by_category_asof` matched MetricFlow row for row: 14/14, 60/60, and 67/67. The first oracle attempt diffed because of null keys, which showed that MetricFlow joins multi-fact results null-safely.
- The SCD2 join in the compiled SQL is on `metric_time__day` (day grain), confirmed in `sketch/golden_sql/net_paid_by_category_asof.sql`.
- dsdgen SF10 took 131 s and peaked at 2.7 GB RSS under a 4GB cap. Parquet export took 24 s, and the zstd output was 2.6 GB.

## Next implementation step

Implement `slbench.suite.load_suite` and `slbench.measure.measure` against the local `xs` tier. Drop the `sketch/dbt` project into the repo and make `make bench TIER=xs` print the report table with three `oracle_match=true` rows before writing any AWS code.
