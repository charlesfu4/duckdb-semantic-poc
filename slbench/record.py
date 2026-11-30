"""The benchmark's output. One JSON line per (run, memory_limit, saved query). Append-only per run:
each run writes its own results/run_id=.../results.jsonl, so concurrent tiers never share a file."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class RunContext:
    run_id: str                               # f"{utc_ts}-{tier}-{git_sha[:7]}"
    tier: str
    sf: float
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
    cold_ms: float                            # first execution in a fresh process after dropping the page cache
    warm_ms_p50: float
    warm_ms_p95: float
    peak_rss_bytes: int
    peak_spill_bytes: int                     # max size of temp_directory sampled during the query
    status: Literal["ok"] = "ok"


@dataclass(frozen=True)
class Failed:
    kind: Literal["oom", "timeout", "error"]  # oom = DuckDB OutOfMemoryException or the process killed by the kernel
    message: str
    elapsed_ms: float
    peak_rss_bytes: int
    peak_spill_bytes: int
    status: Literal["failed"] = "failed"


Outcome = Ok | Failed


@dataclass(frozen=True)
class QueryResult:
    ctx: RunContext
    saved_query: str
    sql_sha256: str                           # must equal golden_sql/<saved_query>.sql at every tier
    compile_ms: float                         # MetricFlow planning + rendering, measured separately from DuckDB
    outcome: Outcome


def append(result: QueryResult, results_uri: str) -> None:
    raise NotImplementedError
