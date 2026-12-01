"""Cheap behavior tests for measure outcomes and oracle comparison. Run: uv run --with pytest pytest tests"""
import signal
import threading
import time
from pathlib import Path

import duckdb
import psutil

from slbench.measure import measure, rows_match
from slbench.record import Failed, Ok, classify_limiter
from slbench.suite import SuiteQuery

N, S = ("store_net_paid", "DECIMAL(38,2)"), ("store__state", "VARCHAR")


def test_rows_match_is_null_safe_and_tolerant():
    a = ([S, N], [("x", 1.0), (None, 2.0)])
    assert rows_match(a, ([N, S], [(2.0 * (1 + 1e-12), None), (1.0, "x")]))
    assert not rows_match(a, ([S, N], [("x", 1.0), (None, 2.001)]))
    assert not rows_match(a, ([S, N], [("x", 1.0)]))
    assert not rows_match(a, ([S, N], [("x", 1.0), ("y", 2.0)]))


def _q(sql: str) -> SuiteQuery:
    return SuiteQuery("t", sql, "h", 0.0, sql, None)


def _db(tmp_path: Path) -> Path:
    p = tmp_path / "w" / "warehouse.duckdb"
    p.parent.mkdir()
    duckdb.connect(str(p)).close()
    return p


def test_ok_and_timeout_and_oom(tmp_path):
    w = _db(tmp_path)
    ok = measure(_q("select 1 as a"), w, "1GB", 1, 60, 2)
    assert isinstance(ok, Ok) and ok.oracle_match
    slow = "select count(*) from range(3000000000) a, range(1000) b"
    t = measure(_q(slow), w, "1GB", 1, 1, 1)
    assert isinstance(t, Failed) and t.kind == "timeout"
    big = "select a, count(*) from (select random() a from range(50000000)) group by a"
    m = measure(_q(big), w, "50MB", 1, 120, 1)
    assert isinstance(m, Failed) and m.kind == "oom"


def test_a_slow_trap_never_fails_the_query(tmp_path):
    w = _db(tmp_path)
    q = SuiteQuery("t", "select 1 as a", "h", 0.0, "select 1 as a",
                   "select sum(hash(x.range + y.range)) as a from range(3000000000) x, range(1000) y")
    o = measure(q, w, "1GB", 1, 60, 1, trap_timeout_s=1)
    assert isinstance(o, Ok) and o.oracle_match
    assert o.trap_status == "timeout" and o.trap_rel_error is None


def test_kernel_kill_is_oom(tmp_path):
    w = _db(tmp_path)
    out = []
    th = threading.Thread(target=lambda: out.append(
        measure(_q("select count(*) from range(3000000000) a, range(1000) b"), w, "1GB", 1, 60, 1)))
    th.start()
    deadline = time.time() + 30
    while time.time() < deadline and not (kids := [c for c in psutil.Process().children()
                                                    if "spawn_main" in " ".join(c.cmdline())]):
        time.sleep(0.05)
    time.sleep(1.0)
    for k in kids:
        k.send_signal(signal.SIGKILL)
    th.join()
    assert isinstance(out[0], Failed) and out[0].kind == "oom"


def test_classify_limiter():
    ok = dict(rows=1, result_sha256="", oracle_match=True, trap_rel_error=None, trap_status=None, cold_ms=100.0, warm_ms_p50=100.0,
              warm_ms_p95=100.0, peak_rss_bytes=1, peak_spill_bytes=0, warm_cores=4.0)
    assert classify_limiter(Ok(**ok), 4) == "cpu"
    assert classify_limiter(Ok(**{**ok, "warm_cores": 1.0}), 4) == "single_thread"
    assert classify_limiter(Ok(**{**ok, "peak_spill_bytes": 5}), 4) == "spill"
    assert classify_limiter(Ok(**{**ok, "warm_cores": 2.0, "cold_ms": 400.0}), 8) == "io"
    assert classify_limiter(Ok(**{**ok, "warm_ms_p50": 5.0}), 4) == "none"


READER = """
import sys, duckdb
con = duckdb.connect(sys.argv[1], read_only=True)
print(con.execute("select v from t").fetchone()[0], flush=True)
for line in sys.stdin:
    if line.strip() == "query":
        print(con.execute("select v from t").fetchone()[0], flush=True)
    else:
        con.close()
        con = duckdb.connect(sys.argv[1], read_only=True)
        print(con.execute("select v from t").fetchone()[0], flush=True)
"""


def _build(path: Path, v: int) -> None:
    con = duckdb.connect(str(path))
    con.execute(f"create table t as select {v} as v")
    con.close()


def test_publish_never_disturbs_a_reader(tmp_path):
    import subprocess
    import sys

    from slbench.publish import LIVE, NEXT, clear_next, publish

    _build(tmp_path / NEXT, 1)
    publish(tmp_path)
    assert not (tmp_path / NEXT).exists()
    reader = subprocess.Popen([sys.executable, "-c", READER, str(tmp_path / LIVE)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    ask = lambda cmd: (reader.stdin.write(cmd + "\n"), reader.stdin.flush(), reader.stdout.readline().strip())[2]  # noqa: E731
    try:
        assert reader.stdout.readline().strip() == "1"
        clear_next(tmp_path)
        _build(tmp_path / NEXT, 2)          # the rebuild takes the write lock on NEXT only
        publish(tmp_path)
        assert ask("query") == "1"          # the open reader still works, on the old file
        assert ask("reconnect") == "2"      # a reconnecting reader sees the new file
    finally:
        reader.kill()


def test_publish_refuses_a_dirty_build(tmp_path):
    import pytest

    from slbench.publish import NEXT, publish

    _build(tmp_path / NEXT, 1)
    (tmp_path / (NEXT + ".wal")).write_bytes(b"x")
    with pytest.raises(RuntimeError):
        publish(tmp_path)


def test_measure_readers_reports_per_query_and_isolates_failures(tmp_path):
    from slbench.measure import measure_readers
    from slbench.record import Concurrent

    w = tmp_path / "w" / "warehouse.duckdb"
    w.parent.mkdir()
    _build(w, 7)
    fast = SuiteQuery("fast", "select v from t", "h", 0.0, "select v from t", None)
    wrong = SuiteQuery("wrong", "select v from t", "h", 0.0, "select v + 1 as v from t", None)
    big = SuiteQuery("big", "select a, count(*) from (select random() a from range(50000000)) group by a", "h",
                     0.0, "select 1 as v", None)
    out = measure_readers([fast, wrong, big], w, "100MB", 2, 1, 120, 3)
    assert isinstance(out["fast"], Concurrent) and out["fast"].oracle_match and out["fast"].completed == 6
    assert out["fast"].reader_memory_limit == "50MB" and out["fast"].qps > 0 and out["fast"].peak_rss_bytes > 0
    assert out["wrong"].oracle_match is False
    assert isinstance(out["big"], Failed) and out["big"].kind == "oom"


def test_tier_readers_default_and_validation(tmp_path):
    import pytest

    from slbench.tiers import load_tiers

    def tiers(extra: str):
        f = tmp_path / "t.yml"
        f.write_text("defaults: {query_timeout_s: 1, warm_repeats: 1}\ntiers:\n  a: {sf: 1, runner: local, "
                     f"memory_limit: 1GB{extra}}}\n")
        return load_tiers(f, "")["a"]
    assert tiers("").readers == (1,)
    assert tiers(", readers: [1, 4]").readers == (1, 4)
    with pytest.raises(ValueError):
        tiers(", readers: [0]")


def test_readers_only_run_queries_that_were_interactive_alone():
    from slbench.cli import READER_MAX_P50_MS, _interactive
    fast, slow, dead = (SuiteQuery(n, "select 1", "h", 0.0, "select 1", None) for n in ("fast", "slow", "dead"))
    ok = dict(rows=1, result_sha256="", oracle_match=True, trap_rel_error=None, trap_status=None, cold_ms=1.0,
              warm_ms_p95=1.0, peak_rss_bytes=1, peak_spill_bytes=0, warm_cores=1.0)
    swept = {"fast": Ok(warm_ms_p50=5.0, **ok), "slow": Ok(warm_ms_p50=READER_MAX_P50_MS + 1, **ok),
             "dead": Failed("timeout", "", 1.0, 1, 0)}
    assert [q.name for q in _interactive([fast, slow, dead], swept)] == ["fast"]


def test_tier_dataset_validation(tmp_path):
    import pytest

    from slbench.tiers import load_tiers

    def tiers(body: str):
        f = tmp_path / "t.yml"
        f.write_text("defaults: {lake_root: 's3://b', query_timeout_s: 1, warm_repeats: 1}\ntiers:\n"
                     f"  a: {{runner: local, memory_limit: 1GB, {body}}}\n")
        return load_tiers(f, "")["a"]
    t = tiers("dataset: taxi, window: [2024-12, 2025-01], fleets: [yellow, green]")
    assert (t.dataset, t.sf, t.window, t.fleets) == ("taxi", None, ("2024-12", "2025-01"), ("yellow", "green"))
    assert t.lake_prefix.endswith(".lake/taxi/v1")
    d = tiers("sf: 0.1")
    assert (d.dataset, d.sf, d.window) == ("tpcds", 0.1, None) and d.lake_prefix.endswith(".lake/tpcds/v2/sf=0.1")
    for bad in ("dataset: nope, sf: 1",
                "dataset: taxi, sf: 1, window: [2024-12, 2025-01], fleets: [yellow]",     # sf is tpcds-only
                "sf: 1, fleets: [yellow]",                                                # window/fleets are taxi-only
                "dataset: taxi, fleets: [yellow]",                                        # window required
                "dataset: taxi, window: [2024-12, 2025-01]",                              # fleets required
                "dataset: taxi, window: [2025-01, 2024-12], fleets: [yellow]",            # last before first
                "dataset: taxi, window: [2024-12, 2025-13], fleets: [yellow]",
                "dataset: taxi, window: [2024-12, 2025-01], fleets: [uber]"):
        with pytest.raises(ValueError):
            tiers(bad)


def test_ensure_taxi_downloads_each_month_once(tmp_path, monkeypatch):
    import io
    import urllib.request

    from slbench.lake import ensure_taxi
    from slbench.tiers import LocalRunner, Tier

    src = tmp_path / "src.parquet"
    duckdb.connect().execute(f"copy (select range as a from range(5)) to '{src}' (format parquet)")
    fetched = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda url: (fetched.append(url), io.BytesIO(src.read_bytes()))[1])
    tier = Tier("t", None, LocalRunner(), ("1GB",), None, str(tmp_path / "lake"), 1, 1,
                dataset="taxi", window=("2024-12", "2025-01"), fleets=("green",))
    got = ensure_taxi(tier, str(tmp_path / "scratch"))
    assert len(fetched) == 3 and got["green/month=2025-01"].rows == 5       # two months + the zone lookup
    assert (tmp_path / "lake/green/month=2024-12/green_tripdata_2024-12.parquet").exists()
    ensure_taxi(tier, str(tmp_path / "scratch"))
    assert len(fetched) == 3


def test_connect_detects_views_reading_s3(tmp_path):
    from slbench.measure import _has_s3_views
    con = duckdb.connect(str(tmp_path / "w.duckdb"))
    con.execute("create view local_v as select 'local' as p")
    assert not _has_s3_views(con)
    con.execute("create view raw_v as select 's3://bucket/taxi/v1/' as p")
    assert _has_s3_views(con)


def test_ensure_taxi_s3_branch_uploads_file_then_manifest(tmp_path, monkeypatch):
    import io
    import urllib.request

    from botocore.exceptions import ClientError

    from slbench.lake import ensure_taxi
    from slbench.tiers import LocalRunner, Tier

    class FakeS3:
        def __init__(self):
            self.objs = {}
        def get_object(self, Bucket, Key):
            if Key not in self.objs:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            return {"Body": io.BytesIO(self.objs[Key])}
        def upload_file(self, path, Bucket, Key):
            self.objs[Key] = Path(path).read_bytes()
        def put_object(self, Bucket, Key, Body):
            self.objs[Key] = Body

    src = tmp_path / "src.parquet"
    duckdb.connect().execute(f"copy (select range as a from range(5)) to '{src}' (format parquet)")
    monkeypatch.setattr(urllib.request, "urlopen", lambda url: io.BytesIO(src.read_bytes()))
    tier = Tier("t", None, LocalRunner(), ("1GB",), None, "s3://b/taxi/v1", 1, 1,
                dataset="taxi", window=("2025-01", "2025-01"), fleets=("green",))
    s3 = FakeS3()
    got = ensure_taxi(tier, str(tmp_path / "scratch"), s3)
    assert got["green/month=2025-01"].rows == 5
    assert set(s3.objs) == {"taxi/v1/zones/taxi_zone_lookup.csv", "taxi/v1/zones/_manifest.json",
                            "taxi/v1/green/month=2025-01/green_tripdata_2025-01.parquet",
                            "taxi/v1/green/month=2025-01/_manifest.json"}
    assert not list((tmp_path / "scratch/stage").rglob("*.parquet"))
    ensure_taxi(tier, str(tmp_path / "scratch"), s3)
