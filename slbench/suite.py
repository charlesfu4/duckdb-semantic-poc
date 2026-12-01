"""The query suite: dbt saved queries, each paired with an oracle. Compiled by MetricFlow, never hand-edited."""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml


@dataclass(frozen=True)
class SuiteQuery:
    name: str                                 # saved query name from target/semantic_manifest.json
    sql: str                                  # MetricFlow-rendered DuckDB SQL
    sql_sha256: str
    compile_ms: float
    oracle_sql: str                           # dbt/oracles/<name>.sql
    trap_sql: str | None                      # dbt/traps/<name>.sql, optional


@dataclass(frozen=True)
class Refusal:
    """A query MetricFlow must reject. Run through the same compile path as the suite."""
    name: str
    metrics: tuple[str, ...]
    group_by: tuple[str, ...]
    control: tuple[tuple[str, ...], tuple[str, ...]]   # (metrics, group_by) that must compile
    reason: str                               # why it is unanswerable; shown when the refusal is violated


@dataclass(frozen=True)
class RefusalResult:
    refusal: Refusal
    outcome: str                              # "refused_as_expected" | "answered_should_refuse" | "control_failed"
    detail: str                               # MetricFlow's error message, or the SQL it wrongly produced


class SuiteError(Exception):
    """Raised before any timing starts: a saved query without an oracle, an oracle without a saved query,
    or compiled SQL that differs from golden_sql/ (a semantic change must be a reviewed golden update)."""


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


@cache
def _config(dbt_dir: Path):
    """dbt + MetricFlow loaded once per process, the way `mf` loads them. Needs SL_WAREHOUSE_DIR set."""
    from dbt_metricflow.cli.cli_configuration import CLIConfiguration
    cfg = CLIConfiguration()
    cfg.setup(dbt_profiles_path=dbt_dir, dbt_project_path=dbt_dir, configure_file_logging=False)
    return cfg


def _explain_sql(dbt_dir: Path, **request) -> tuple[str, float]:
    from metricflow.engine.metricflow_engine import MetricFlowQueryRequest
    mf = _config(dbt_dir).mf
    t0 = time.perf_counter()
    sql = mf.explain(MetricFlowQueryRequest.create(**request)).sql_statement.without_descriptions.sql.strip()
    return sql, (time.perf_counter() - t0) * 1000


def release_warehouse(dbt_dir: Path) -> None:
    """Close MetricFlow's adapter connection: DuckDB allows one process to hold the file when a writer exists."""
    from dbt.adapters.duckdb.connections import DuckDBConnectionManager
    _config(dbt_dir).dbt_artifacts.adapter.cleanup_connections()
    if DuckDBConnectionManager._ENV is not None:      # dbt-duckdb keeps the duckdb instance (and file lock) here
        DuckDBConnectionManager._ENV.close()
        DuckDBConnectionManager._ENV = None


def load_suite(dbt_dir: Path, golden_dir: Path, *, update_golden: bool = False) -> list[SuiteQuery]:
    """Compile every saved query in-process with MetricFlowEngine.explain() and pair it with its oracle.

    In-process so compile_ms excludes CLI/dbt start-up. The SQL is the same at every tier because the
    warehouse file name is constant (profiles.yml); that sameness is asserted here, not assumed.
    """
    names = {sq.name for sq in _config(dbt_dir).semantic_manifest.saved_queries}
    oracles = {p.stem for p in (dbt_dir / "oracles").glob("*.sql")}
    if names != oracles:
        raise SuiteError(f"saved queries without oracle: {sorted(names - oracles)}; "
                         f"oracles without saved query: {sorted(oracles - names)}")
    suite, drifted = [], []
    for n in sorted(names):
        sql, compile_ms = _explain_sql(dbt_dir, saved_query_name=n)
        golden = golden_dir / f"{n}.sql"
        if update_golden:
            golden_dir.mkdir(exist_ok=True)
            golden.write_text(sql + "\n")
        elif not golden.exists() or sha256(sql) != sha256(golden.read_text().strip()):
            drifted.append(n)
        trap = dbt_dir / "traps" / f"{n}.sql"
        suite.append(SuiteQuery(n, sql, sha256(sql), compile_ms, (dbt_dir / "oracles" / f"{n}.sql").read_text(),
                                trap.read_text() if trap.exists() else None))
    if drifted:
        raise SuiteError(f"compiled SQL differs from golden_sql/ for {drifted}; review, then --update-golden")
    return suite


def check_refusals(dbt_dir: Path) -> list[RefusalResult]:
    """Ask MetricFlow each question in dbt/refusals.yml. Refusal is its raising while planning."""
    raw = yaml.safe_load((dbt_dir / "refusals.yml").read_text())["refusals"]
    out = []
    for x in raw:
        c = x["control"]
        r = Refusal(x["name"], tuple(x["metrics"]), tuple(x["group_by"]),
                    (tuple(c["metrics"]), tuple(c["group_by"])), x["reason"])
        try:
            _explain_sql(dbt_dir, metric_names=list(r.control[0]), group_by_names=list(r.control[1]))
        except Exception as e:  # noqa: BLE001
            out.append(RefusalResult(r, "control_failed", str(e).strip().splitlines()[0][:200]))
            continue
        try:
            sql, _ = _explain_sql(dbt_dir, metric_names=list(r.metrics), group_by_names=list(r.group_by))
        except Exception as e:  # noqa: BLE001 - any planning error is MetricFlow refusing
            out.append(RefusalResult(r, "refused_as_expected", str(e).strip().splitlines()[0][:200]))
        else:
            out.append(RefusalResult(r, "answered_should_refuse", sql[:200]))
    return out
