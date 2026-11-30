"""slbench launch|run|report|reap. The Makefile calls only these."""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import duckdb

from slbench import aws, launch
from slbench.lake import ensure_tpcds
from slbench.measure import measure
from slbench.record import Failed, Ok, QueryResult, RunContext, append, append_refusal, classify_limiter
from slbench.suite import SuiteError, check_refusals, load_suite, release_warehouse
from slbench.tiers import Ec2Runner, load_tiers

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"


def _git_sha() -> str:
    if sha := os.environ.get("SL_GIT_SHA"):        # set by user-data: the code tarball has no .git
        return sha
    r = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    return r.stdout.strip() or "nogit"


def _dbt_build(tier, warehouse_dir: Path) -> float:
    lake_root = tier.lake_prefix.rsplit("/", 1)[0]   # not Path: it would turn s3:// into s3:/
    cmd = [str(Path(sys.executable).parent / "dbt"), "build", "--vars",
           json.dumps({"lake_root": lake_root, "sf": f"{tier.sf:g}"})]
    t0 = time.perf_counter()
    r = subprocess.run(cmd, cwd=ROOT / "dbt", capture_output=True, text=True)
    if r.returncode:
        sys.stderr.write(r.stdout + r.stderr)
        raise SystemExit(f"dbt build failed ({r.returncode})")
    return time.perf_counter() - t0


def _new_run_id(tier_name: str, sha: str) -> str:
    return f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}-{tier_name}-{sha}"


def run(tier_name: str, update_golden: bool = False) -> int:
    """On the box that has the data disk. Exit code != 0 if any oracle mismatches, a refusal is answered,
    or a query fails with a plain error (oom and timeout are findings, not harness failures).

    tier = load_tiers(...)[tier_name]
    ensure_tpcds(tier, scratch)                       # idempotent, skips when manifest exists
    dbt build --vars {lake_root, sf} with SL_WAREHOUSE_DIR=/mnt/nvme (or ./.warehouse), timed -> dbt_build_s
    suite = load_suite(dbt_dir, golden_dir)          # raises before timing if suite and oracles disagree
    for memory_limit in tier.memory_limits:
        for q in suite: append(QueryResult(ctx, q.name, q.sql_sha256, q.compile_ms,
                                           measure(q, warehouse, memory_limit, ...)), results_uri)
    """
    tier = load_tiers(ROOT / "tiers.yml", account_id=os.environ.get("SL_ACCOUNT_ID", ""))[tier_name]
    on_box = isinstance(tier.runner, Ec2Runner)
    if on_box and os.environ.get(aws.ON_EC2_VAR) != "1":
        raise SystemExit(f"tier {tier_name} runs on AWS: use `slbench launch --tier {tier_name}`")
    warehouse_dir = Path(os.environ.get("SL_WAREHOUSE_DIR") or ROOT / ".warehouse")   # /mnt/nvme/warehouse on the box
    warehouse_dir.mkdir(parents=True, exist_ok=True)
    threads = tier.threads or os.cpu_count() or 1
    os.environ.update(SL_WAREHOUSE_DIR=str(warehouse_dir), SL_THREADS=str(threads),
                      SL_MEMORY_LIMIT=tier.memory_limits[0])
    ensure_tpcds(tier, str(warehouse_dir / "gen"))
    dbt_build_s = _dbt_build(tier, warehouse_dir)
    warehouse = warehouse_dir / "warehouse.duckdb"
    try:
        suite = load_suite(ROOT / "dbt", ROOT / "golden_sql", update_golden=update_golden)
        refusals = check_refusals(ROOT / "dbt")
    except SuiteError as e:
        print(f"SuiteError: {e}", file=sys.stderr)
        return 2
    finally:
        release_warehouse(ROOT / "dbt")
    sha = _git_sha()
    run_id = os.environ.get("SL_RUN_ID") or _new_run_id(tier_name, sha)
    ctx = RunContext(run_id, tier_name, tier.sf, tier.runner.instance_type if on_box else "local", tier.memory_limits[0], threads, duckdb.__version__,
                     version("metricflow"), sha, dbt_build_s, warehouse.stat().st_size)
    bad = 0
    for r in refusals:
        append_refusal(ctx, r.refusal.name, r.outcome, r.detail, str(RESULTS))
        bad += r.outcome != "refused_as_expected"
    for memory_limit in tier.memory_limits:
        mctx = dataclasses.replace(ctx, memory_limit=memory_limit)
        for q in suite:
            o = measure(q, warehouse, memory_limit, tier.threads, tier.query_timeout_s, tier.warm_repeats)
            append(QueryResult(mctx, q.name, q.sql_sha256, q.compile_ms, o, classify_limiter(o, threads)),
                   str(RESULTS))
            bad += (isinstance(o, Ok) and not o.oracle_match) or (isinstance(o, Failed) and o.kind == "error")
    print(f"run_id={run_id} dbt_build_s={dbt_build_s:.1f} failures={bad}")
    return report(tier=tier_name) or int(bad > 0)


def launch_cmd(tier_name: str, update_golden: bool = False) -> int:
    """runner=local -> run(tier_name) here. runner=ec2 -> upload `git archive HEAD`, launch(), then poll
    S3 for results/run_id=.../_DONE and print the tier's rows from report()."""
    tier = load_tiers(ROOT / "tiers.yml", account_id="")[tier_name]
    if isinstance(tier.runner, Ec2Runner):
        return _launch_ec2(tier_name)
    return run(tier_name, update_golden)


def _launch_ec2(tier_name: str) -> int:
    sess = aws.session()                           # fails fast when SL_AWS_PROFILE is unset
    acct = aws.account_id(sess)
    bucket = aws.bucket_name(acct)
    tier = load_tiers(ROOT / "tiers.yml", account_id=acct)[tier_name]
    sha = _git_sha()
    run_id = _new_run_id(tier_name, sha)
    s3 = sess.client("s3")
    if subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True,
                      text=True).stdout.strip():
        print("warning: uncommitted changes are NOT shipped; the box runs `git archive HEAD`", file=sys.stderr)
    code_uri = aws.upload_code(s3, bucket, f"code/{run_id}.tar.gz", ROOT)
    box = launch.launch(sess, tier, tier.runner, run_id=run_id, git_sha=sha, bucket=bucket, account_id=acct,
                        code_uri=code_uri)
    print(f"run_id={run_id} instance={box.instance_id} ({box.market}, {tier.runner.instance_type}); "
          f"waiting for _DONE, the dead-man switch stops it after {launch.DEADMAN_MINUTES} min")
    done = launch.wait_done(lambda: aws.read_text(s3, bucket, f"results/run_id={run_id}/_DONE"),
                            lambda: launch.instance_state(sess, box.instance_id),
                            timeout_s=(launch.DEADMAN_MINUTES + 10) * 60)
    aws.pull_results(s3, bucket, RESULTS)
    if done is None:
        print(f"no _DONE for {run_id}: the instance ended or the wait timed out. Log: "
              f"s3://{bucket}/results/run_id={run_id}/run.log; `make reap` to be sure nothing is left", file=sys.stderr)
        return 3
    box_rc = int(done.strip().removeprefix("rc="))
    return report(tier=tier_name) or int(box_rc != 0)


_LATEST = """
with r as (select * from read_json($glob, format='newline_delimited', union_by_name=true)),
latest as (select tier, max(run_id) as run_id from r group by tier)
select r.* from r join latest using (tier, run_id)"""


def report(pull_only: bool = False, tier: str | None = None) -> int:
    """Reads every results.jsonl with DuckDB (s3 glob) and prints, per saved query, one row per tier:
    sf, oracle_match, warm p50, cold, peak RSS, spill, status. Also writes results/report.md locally.

    Shows the latest run of each tier (or only `tier`). Then refusal outcomes, then every prediction in
    tiers.yml that the run falsified. Nonzero if a refusal was answered or an oracle mismatched.
    """
    if pull_only:
        sess = aws.session()
        n = aws.pull_results(sess.client("s3"), aws.bucket_name(aws.account_id(sess)), RESULTS)
        print(f"pulled {n} files into {RESULTS}")
        return 0
    if not list(RESULTS.glob("run_id=*/results.jsonl")):
        print("no results yet: run `make bench TIER=xs`")
        return 1
    cur = duckdb.connect().execute(_LATEST + (" where r.tier = $tier" if tier else ""),
                                   {"glob": str(RESULTS / "**/*.jsonl"), **({"tier": tier} if tier else {})})
    names = [d[0] for d in cur.description]
    absent = dict.fromkeys(["kind", "oracle_match", "cold_ms", "warm_ms_p50", "peak_rss_bytes", "peak_spill_bytes"])
    rows = [SimpleNamespace(**{**absent, **dict(zip(names, r))}) for r in cur.fetchall()]
    tiers = load_tiers(ROOT / "tiers.yml", account_id="")
    order = list(tiers)
    q = sorted((x for x in rows if x.record == "query"),
               key=lambda x: (x.saved_query, order.index(x.tier), x.memory_limit))
    mb = lambda v: "-" if v is None else f"{v / 2**20:.0f}"  # noqa: E731
    ms = lambda v: "-" if v is None else f"{v:.0f}"          # noqa: E731
    lines = [f"{'saved_query':36} {'tier':5} {'sf':>5} {'mem':>6} {'oracle':>7} {'cold_ms':>8} {'p50_ms':>7} "
             f"{'rss_mb':>7} {'spill_mb':>8} {'limiter':>13}  status"]
    bad = 0
    for x in q:
        oracle = "match" if x.status == "ok" and x.oracle_match else "MISMATCH" if x.status == "ok" else "-"
        status = "ok" if x.status == "ok" else f"{x.kind} @{x.memory_limit}"
        bad += oracle == "MISMATCH"
        lines.append(f"{x.saved_query:36} {x.tier:5} {x.sf:>5g} {x.memory_limit:>6} {oracle:>7} {ms(x.cold_ms):>8} "
                     f"{ms(x.warm_ms_p50):>7} {mb(x.peak_rss_bytes):>7} {mb(x.peak_spill_bytes):>8} "
                     f"{x.limiter:>13}  {status}")
    lines.append("")
    for x in (x for x in rows if x.record == "refusal"):
        lines.append(f"refusal {x.saved_query}: {x.status}")
        bad += x.status != "refused_as_expected"
    for x in q:
        for e in tiers[x.tier].expect:
            got = "ok" if x.status == "ok" else x.kind
            if e.query == x.saved_query and e.memory_limit in (None, x.memory_limit) and got != e.outcome:
                lines.append(f"FALSIFIED {x.tier} {e.query} @{x.memory_limit}: expected {e.outcome}, got {got}")
    out = "\n".join(lines)
    print(out)
    (RESULTS / "report.md").write_text("```\n" + out + "\n```\n")
    return int(bad > 0)


def _reap_cmd() -> int:
    ids = launch.reap(aws.session())
    print(f"terminated {len(ids)}: {' '.join(ids)}" if ids else "no sl-poc instances running")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(prog="slbench")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("launch", "run"):
        s = sub.add_parser(name)
        s.add_argument("--tier", required=True)
        s.add_argument("--update-golden", action="store_true", help="rewrite golden_sql/ from MetricFlow output")
    r = sub.add_parser("report")
    r.add_argument("--pull-only", action="store_true")
    sub.add_parser("reap")
    sub.add_parser("tiers", help="names of enabled tiers, for `make bench-all`")
    a = p.parse_args()
    raise SystemExit({"launch": lambda: launch_cmd(a.tier, a.update_golden),
                      "run": lambda: run(a.tier, a.update_golden),
                      "report": lambda: report(a.pull_only), "reap": _reap_cmd,
                      "tiers": lambda: print(*(n for n, t in load_tiers(ROOT / "tiers.yml", "").items() if t.enabled)) or 0}[a.cmd]())
