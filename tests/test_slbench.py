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
    ok = dict(rows=1, result_sha256="", oracle_match=True, trap_rel_error=None, cold_ms=100.0, warm_ms_p50=100.0,
              warm_ms_p95=100.0, peak_rss_bytes=1, peak_spill_bytes=0, warm_cores=4.0)
    assert classify_limiter(Ok(**ok), 4) == "cpu"
    assert classify_limiter(Ok(**{**ok, "warm_cores": 1.0}), 4) == "single_thread"
    assert classify_limiter(Ok(**{**ok, "peak_spill_bytes": 5}), 4) == "spill"
    assert classify_limiter(Ok(**{**ok, "warm_cores": 2.0, "cold_ms": 400.0}), 8) == "io"
    assert classify_limiter(Ok(**{**ok, "warm_ms_p50": 5.0}), 4) == "none"
