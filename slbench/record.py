"""The benchmark's output. One JSON line per (run, memory_limit, saved query). Append-only per run:
each run writes its own results/run_id=.../results.jsonl, so concurrent tiers never share a file."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

import duckdb


@dataclass(frozen=True)
class RunContext:
    run_id: str                               # f"{utc_ts}-{tier}-{git_sha[:7]}"
    tier: str
    dataset: str                              # datasets.DATASETS key
    sf: float | None                          # TPC-DS only; None for taxi
    lake_rows: int | None                     # raw rows the tier reads: store_sales for tpcds, all trips for taxi
    instance_type: str                        # "local" for runner=local
    memory_limit: str
    threads: int
    duckdb_version: str
    metricflow_version: str
    git_sha: str
    dbt_build_s: float                        # marts build time, per tier (scales with data, not with queries)
    warehouse_bytes: int                      # size of warehouse.duckdb after build


@dataclass(frozen=True)
class Ok:
    rows: int
    result_sha256: str                        # over sorted rows, numerics rounded to 6 significant digits
    oracle_match: bool                        # the correctness claim; a False here fails the run
    trap_rel_error: float | None              # |trap - oracle| / |oracle| on the first metric, if a trap exists
    trap_status: Literal["ok", "timeout", "error"] | None  # None = no trap; timeout = over TRAP_TIMEOUT_S
    cold_ms: float                            # first execution in a fresh process after dropping the page cache
    warm_ms_p50: float
    warm_ms_p95: float
    peak_rss_bytes: int
    peak_spill_bytes: int                     # max size of temp_directory sampled (100 ms) during timed runs
    warm_cores: float                         # CPU seconds per wall second across the warm runs (all threads)
    status: Literal["ok"] = "ok"


@dataclass(frozen=True)
class Failed:
    kind: Literal["oom", "timeout", "error"]  # oom = DuckDB OutOfMemoryException or the process killed by the kernel
    message: str
    elapsed_ms: float
    peak_rss_bytes: int
    peak_spill_bytes: int
    status: Literal["failed"] = "failed"


@dataclass(frozen=True)
class Concurrent:
    """One saved query under N concurrent read_only readers. Latencies are per execution across all readers."""
    reader_memory_limit: str                  # tier memory_limit / readers, applied to each reader
    rows: int
    oracle_match: bool | None                 # checked once per N, by reader 0, before timing; None = check itself failed
    completed: int                            # executions that returned, across all readers
    errors: int                               # executions that raised (OOM, ...) or were lost with a dead reader
    lat_ms_p50: float
    lat_ms_p95: float
    qps: float                                # completed / wall seconds of the timed phase, all readers together
    peak_rss_bytes: int                       # peak of the SUMMED reader RSS over the whole run (same on every query row)
    peak_spill_bytes: int
    status: Literal["ok"] = "ok"


Outcome = Ok | Failed | Concurrent

Limiter = Literal["cpu", "io", "spill", "single_thread", "none"]


def classify_limiter(o: Outcome, threads: int) -> Limiter:
    """What bounded this query, from numbers already measured. Pure; a guess about the bottleneck, not a profile.

    spill: bytes went to temp_directory. single_thread: ~one core busy on a multi-thread box. cpu: most cores
    busy. io: cold run well above warm with idle cores (page cache / disk). none: too quick to say.
    """
    if o.peak_spill_bytes > 0:
        return "spill"
    if isinstance(o, (Failed, Concurrent)):
        return "none"
    if o.warm_ms_p50 < 50:
        return "none"
    if threads > 1 and o.warm_cores < 1.3:
        return "single_thread"
    if o.warm_cores >= 0.6 * threads:
        return "cpu"
    return "io" if o.cold_ms > 1.5 * o.warm_ms_p50 else "none"


@dataclass(frozen=True)
class QueryResult:
    ctx: RunContext
    saved_query: str
    sql_sha256: str                           # must equal golden_sql/<saved_query>.sql at every tier
    compile_ms: float                         # MetricFlow planning + rendering, measured separately from DuckDB
    outcome: Outcome
    limiter: Limiter
    readers: int = 1                          # reader processes running at once; 1 for the cold/warm record
    concurrent: bool = False                  # True for the N-reader load phase (record kind "concurrency")


def _write(ctx: RunContext, row: dict, results_uri: str) -> None:
    if results_uri.startswith("s3://"):
        raise NotImplementedError("S3 results: upload the run's jsonl at the end of the run")
    f = Path(results_uri) / f"run_id={ctx.run_id}" / "results.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a") as fh:
        fh.write(json.dumps({**asdict(ctx), **row}) + "\n")


def append(result: QueryResult, results_uri: str) -> None:
    kind = "concurrency" if result.concurrent else "query"
    row = {"record": kind, "saved_query": result.saved_query, "sql_sha256": result.sql_sha256,
           "compile_ms": result.compile_ms, "limiter": result.limiter, **asdict(result.outcome),
           "readers": result.readers}
    _write(result.ctx, row, results_uri)


def append_refusal(ctx: RunContext, name: str, outcome: str, detail: str, results_uri: str) -> None:
    """outcome is refused_as_expected or answered_should_refuse (the failure)."""
    _write(ctx, {"record": "refusal", "saved_query": name, "status": outcome, "message": detail}, results_uri)


_LATEST = """
with r as (select * from read_json($glob, format='newline_delimited', union_by_name=true)),
latest as (select tier, max(run_id) as run_id from r group by tier)
select r.* from r join latest using (tier, run_id)"""
_ABSENT = ["dataset", "lake_rows", "kind", "message", "oracle_match", "trap_rel_error", "trap_status", "cold_ms", "warm_ms_p50", "warm_ms_p95", "elapsed_ms",
           "warm_cores", "peak_rss_bytes", "peak_spill_bytes", "readers", "reader_memory_limit", "completed", "errors",
           "lat_ms_p50", "lat_ms_p95", "qps", "limiter", "rows"]


def read_latest(results_dir: Path, tier: str | None = None) -> list[SimpleNamespace]:
    """Every row of the latest run of each tier (or only `tier`), as attribute bags. Columns a run never wrote
    (no failures, no concurrency phase, a pre-taxi run's dataset) read as None, except dataset, which reads tpcds. The one JSONL reader: cli.report and report_html share it."""
    cur = duckdb.connect().execute(_LATEST + (" where r.tier = $tier" if tier else ""),
                                   {"glob": str(results_dir / "**/*.jsonl"), **({"tier": tier} if tier else {})})
    names = [d[0] for d in cur.description]
    rows = [SimpleNamespace(**{**dict.fromkeys(_ABSENT), **dict(zip(names, r))}) for r in cur.fetchall()]
    for x in rows:
        x.dataset = x.dataset or "tpcds"          # runs recorded before taxi existed
    return rows
