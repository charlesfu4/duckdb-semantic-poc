"""report_html renders the page from a small fixture of results.jsonl files. Run: uv run --with pytest pytest tests"""
import json
from pathlib import Path

from slbench.record import read_latest
from slbench.report_html import render
from slbench.tiers import load_tiers

TIERS = """
defaults: {lake_root: "s3://b/{account_id}", query_timeout_s: 1800, warm_repeats: 5}
tiers:
  xs: {sf: 0.1, runner: local, memory_limit: 4GB, threads: 4, readers: [1, 4],
       expect: [{query: fast, outcome: ok}]}
  m:  {sf: 10, runner: ec2, instance_type: r7gd.xlarge, memory_limit_sweep: [24GB, 1GB],
       expect: [{query: slow, outcome: timeout, memory_limit: 24GB}, {query: slow, outcome: oom, memory_limit: 1GB}]}
  l:  {sf: 100, runner: ec2, instance_type: r7gd.xlarge, memory_limit: 24GB}
"""


def _ctx(run_id, tier, sf, mem, itype):
    return dict(run_id=run_id, tier=tier, sf=sf, instance_type=itype, memory_limit=mem, threads=4, duckdb_version="2.0.1",
                metricflow_version="0.2", git_sha="abc1234", dbt_build_s=3.5, warehouse_bytes=12_000_000)


def _ok(q, p50, match=True, trap=None):
    return dict(record="query", saved_query=q, status="ok", oracle_match=match, trap_rel_error=trap, cold_ms=p50, warm_ms_p50=p50,
                warm_ms_p95=p50, peak_rss_bytes=2**28, peak_spill_bytes=0, limiter="none", rows=1, readers=1)


def _fail(q, kind, ms):
    return dict(record="query", saved_query=q, status="failed", kind=kind, message="", elapsed_ms=ms, peak_rss_bytes=2**30,
                peak_spill_bytes=2**20, limiter="spill", readers=1)


def _write(tmp: Path, ctx, rows):
    f = tmp / "results" / f"run_id={ctx['run_id']}" / "results.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text("".join(json.dumps({**ctx, **r}) + "\n" for r in rows))


def _page(tmp_path):
    ref = lambda s: dict(record="refusal", saved_query="bad_q", status=s, message="")  # noqa: E731
    conc = lambda n, qps: {**_ok("fast", 5), "record": "concurrency", "readers": n, "qps": qps, "lat_ms_p95": 9.0 * n,  # noqa: E731
                           "lat_ms_p50": 5.0, "completed": 5, "errors": 0, "reader_memory_limit": "1GB"}
    _write(tmp_path, _ctx("20260101T000000Z-xs-old0000", "xs", 0.1, "4GB", "local"), [_ok("fast", 1.0, match=False)])  # stale: ignored
    _write(tmp_path, _ctx("20260102T000000Z-xs-abc1234", "xs", 0.1, "4GB", "local"),
           [ref("refused_as_expected"), _ok("fast", 5, trap=4787.0), _ok("slow", 90), conc(1, 1.5), conc(4, 2.5)])
    m = lambda mem: _ctx("20260102T010000Z-m-abc1234", "m", 10, mem, "r7gd.xlarge")  # noqa: E731
    f = tmp_path / "results" / "run_id=20260102T010000Z-m-abc1234" / "results.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text("".join(json.dumps({**m(mem), **r}) + "\n" for mem, r in [
        ("24GB", ref("refused_as_expected")), ("24GB", _ok("fast", 40)), ("24GB", _fail("slow", "timeout", 1_800_000)),
        ("1GB", _ok("fast", 400)), ("1GB", _fail("slow", "oom", 5000))]))
    (tmp_path / "tiers.yml").write_text(TIERS)
    tiers = load_tiers(tmp_path / "tiers.yml", "")
    return render(read_latest(tmp_path / "results"), tiers)


def test_page_sections_and_verdict_numbers(tmp_path):
    html = _page(tmp_path)
    for h in ("Verdict", "What we measure", "Correctness matrix", "Scale curve", "Memory squeeze", "Concurrency",
              "Predictions", "Run details"):
        assert f"<h2>{h}</h2>" in html
    assert "4 of 4 answered query runs matched their hand-written oracle" in html      # xs: 2 ok, m: fast at both caps
    assert "2 of 2 refusal checks held" in html
    assert "2 further runs produced no answer" in html
    assert "old0000" not in html                                                       # stale xs run ignored
    assert "slow (timeout after 30.0 min)" in html                                     # first non-interactive tier is m
    assert "4,788×" in html                                                            # trap error
    assert "FALSIFIED" not in html and html.count("confirmed") == 3
    assert "<script" in html and "http://" not in html and "https://" not in html


def test_mismatch_and_falsified_are_loud(tmp_path):
    html = _page(tmp_path).replace("confirmed", "x")
    assert "✗" not in html
    (tmp_path / "tiers.yml").write_text(TIERS.replace("outcome: timeout", "outcome: ok"))
    tiers = load_tiers(tmp_path / "tiers.yml", "")
    bad = render(read_latest(tmp_path / "results"), tiers)
    assert "FALSIFIED" in bad


def test_two_datasets_get_their_own_sections_and_scale_labels(tmp_path):
    taxi = "  taxi_xs: {dataset: taxi, window: [2024-12, 2025-01], fleets: [yellow, green], runner: local, memory_limit: 4GB}\n"
    (tmp_path / "tiers.yml").write_text(TIERS.replace("  m:  {", taxi + "  m:  {"))
    _write(tmp_path, _ctx("20260102T000000Z-xs-abc1234", "xs", 0.1, "4GB", "local"), [_ok("fast", 5)])
    _write(tmp_path, {**_ctx("20260103T000000Z-taxi_xs-abc1234", "taxi_xs", None, "4GB", "local"), "dataset": "taxi",
                      "lake_rows": 7_245_917}, [_ok("fares", 40)])
    html = render(read_latest(tmp_path / "results"), load_tiers(tmp_path / "tiers.yml", ""))
    assert "<h2>TPC-DS · Verdict</h2>" in html and "<h2>NYC taxi · Verdict</h2>" in html
    assert 'id="taxi-scale"' in html and "7.2M rows" in html and "SF0.1" in html
    assert "7.2M rows, 2024-12 to 2025-01, yellow+green" in html


def test_agent_eval_section_counts_passes_per_run_and_question(tmp_path):
    (tmp_path / "tiers.yml").write_text(TIERS)
    _write(tmp_path, _ctx("20260102T000000Z-xs-abc1234", "xs", 0.1, "4GB", "local"), [_ok("fast", 5)])
    rows, tiers = read_latest(tmp_path / "results"), load_tiers(tmp_path / "tiers.yml", "")
    attempt = lambda run, arm, q, ok: {"run_id": run, "arm": arm, "question": q, "correct": ok}   # noqa: E731
    evals = [attempt("20260101T000000Z-tpcds-m", "raw_sql", "q1", False), attempt("20260101T000000Z-tpcds-m", "semantic_layer", "q1", True),
             attempt("20260102T000000Z-tpcds-m", "raw_sql", "q1", True), attempt("20260102T000000Z-tpcds-m", "semantic_layer", "q1", True)]
    html = render(rows, tiers, evals)
    section = html[html.index('id="agent-eval"'):]
    assert "<b>1/2</b>" in section and "<b>2/2</b>" in section          # pooled raw, pooled semantic
    assert "Per question, all TPC-DS runs" in section
    assert 'id="agent-eval"' not in render(rows, tiers)
