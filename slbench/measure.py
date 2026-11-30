"""Executes one compiled query against the marts and returns an Outcome. Owns every timing and resource
number in the results; nothing else measures."""
from __future__ import annotations

from pathlib import Path

from slbench.record import Outcome
from slbench.suite import SuiteQuery


def measure(q: SuiteQuery, warehouse: Path, memory_limit: str, threads: int | None,
            timeout_s: int, warm_repeats: int) -> Outcome:
    """Run in a child process so an OOM kill or a hang becomes Failed, not a dead harness.

    Order: drop page cache (EC2 only, root) -> fresh process -> cold run -> warm_repeats runs -> oracle run
    -> optional trap run -> compare. Oracle and trap runs are not timed.
    """
    # TODO:
    #   child: con = duckdb.connect(warehouse, read_only=True); SET memory_limit, threads, temp_directory
    #          t0; rows = con.execute(q.sql).fetchall(); cold_ms
    #          warm = [timed rerun for _ in range(warm_repeats)]
    #          oracle = con.execute(q.oracle_sql).fetchall()   # compare by column name, null-safe, rel tol 1e-9
    #   parent: psutil sampler every 100 ms -> peak RSS of child; du(temp_directory) -> peak spill
    #           join(timeout_s) else kill -> Failed("timeout"); exitcode -9 or OutOfMemoryException -> Failed("oom")
    raise NotImplementedError
