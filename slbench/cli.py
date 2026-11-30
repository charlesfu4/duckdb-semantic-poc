"""slbench launch|run|report|reap. The Makefile calls only these."""
from __future__ import annotations

import argparse


def run(tier_name: str) -> int:
    """On the box that has the data disk. Exit code != 0 if any oracle mismatches.

    tier = load_tiers(...)[tier_name]
    ensure_tpcds(tier, scratch)                       # idempotent, skips when manifest exists
    dbt build --vars {lake_root, sf} with SL_WAREHOUSE_DIR=/mnt/nvme (or ./.warehouse), timed -> dbt_build_s
    suite = load_suite(dbt_dir, golden_dir)          # raises before timing if suite and oracles disagree
    for memory_limit in tier.memory_limits:
        for q in suite: append(QueryResult(ctx, q.name, q.sql_sha256, q.compile_ms,
                                           measure(q, warehouse, memory_limit, ...)), results_uri)
    """
    raise NotImplementedError


def launch_cmd(tier_name: str) -> int:
    """runner=local -> run(tier_name) here. runner=ec2 -> upload `git archive HEAD`, launch(), then poll
    S3 for results/run_id=.../_DONE and print the tier's rows from report()."""
    raise NotImplementedError


def report(pull_only: bool = False) -> int:
    """Reads every results.jsonl with DuckDB (s3 glob) and prints, per saved query, one row per tier:
    sf, oracle_match, warm p50, cold, peak RSS, spill, status. Also writes results/report.md locally."""
    raise NotImplementedError


def main() -> None:
    p = argparse.ArgumentParser(prog="slbench")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("launch", "run"):
        s = sub.add_parser(name)
        s.add_argument("--tier", required=True)
    r = sub.add_parser("report")
    r.add_argument("--pull-only", action="store_true")
    sub.add_parser("reap")
    a = p.parse_args()
    raise SystemExit({"launch": lambda: launch_cmd(a.tier), "run": lambda: run(a.tier),
                      "report": lambda: report(a.pull_only), "reap": lambda: 0}[a.cmd]())
