"""The query suite: dbt saved queries, each paired with an oracle. Compiled by MetricFlow, never hand-edited."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SuiteQuery:
    name: str                                 # saved query name from target/semantic_manifest.json
    sql: str                                  # MetricFlow-rendered DuckDB SQL
    sql_sha256: str
    compile_ms: float
    oracle_sql: str                           # dbt/oracles/<name>.sql
    trap_sql: str | None                      # dbt/traps/<name>.sql, optional


class SuiteError(Exception):
    """Raised before any timing starts: a saved query without an oracle, an oracle without a saved query,
    or compiled SQL that differs from golden_sql/ (a semantic change must be a reviewed golden update)."""


def load_suite(dbt_dir: Path, golden_dir: Path, *, update_golden: bool = False) -> list[SuiteQuery]:
    """Compile every saved query in-process with MetricFlowEngine.explain() and pair it with its oracle.

    In-process so compile_ms excludes CLI/dbt start-up. The SQL is the same at every tier because the
    warehouse file name is constant (profiles.yml); that sameness is asserted here, not assumed.
    """
    # TODO:
    #   engine = build engine the way dbt_metricflow.cli.cli_configuration does (manifest + AdapterBackedSqlClient)
    #   names = saved query names from manifest; oracles = {p.stem for p in (dbt_dir/'oracles').glob('*.sql')}
    #   if names != oracles: raise SuiteError(symmetric difference)
    #   for n in names: t0; sql = engine.explain(MetricFlowQueryRequest.create(saved_query_name=n))
    #                        .sql_statement.sql; compile_ms
    #       if not update_golden and sha(sql) != sha(golden_dir/f"{n}.sql"): raise SuiteError
    raise NotImplementedError
