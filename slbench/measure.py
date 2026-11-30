"""Executes one compiled query against the marts and returns an Outcome. Owns every timing and resource
number in the results; nothing else measures."""
from __future__ import annotations

import hashlib
import math
import multiprocessing as mp
import resource
import signal
import statistics
import sys
import time
from pathlib import Path

import psutil

from slbench.record import Failed, Ok, Outcome
from slbench.suite import SuiteQuery

REL_TOL = 1e-9
SAMPLE_S = 0.1


def _is_metric(name: str) -> bool:
    """MetricFlow names every group-by column `entity__dim` or `metric_time__grain`; metric names never hold `__`."""
    return "__" not in name


def _num_eq(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=REL_TOL, abs_tol=REL_TOL)


def rows_match(a: tuple[list[tuple[str, str]], list[tuple]], b: tuple[list[tuple[str, str]], list[tuple]]) -> bool:
    """Row-for-row equality by column name. Each side is ([(name, duckdb type)], rows).

    Non-numeric columns form the key (null-safe: None equals None); numeric columns compare with 1e-9
    relative tolerance. Duplicate keys or a different key set is a mismatch.
    """
    (ca, ra), (cb, rb) = a, b
    if {n for n, _ in ca} != {n for n, _ in cb}:
        return False
    def keyed(cols, rows):
        idx = {n: i for i, (n, _) in enumerate(cols)}
        keys = sorted(n for n, _ in cols if not _is_metric(n))
        metrics = sorted(n for n, _ in cols if _is_metric(n))
        d = {tuple(r[idx[k]] for k in keys): tuple(r[idx[m]] for m in metrics) for r in rows}
        return keys, metrics, d
    ka, ma, da = keyed(ca, ra)
    kb, mb, db = keyed(cb, rb)
    if ka != kb or ma != mb or len(da) != len(ra) or len(db) != len(rb) or da.keys() != db.keys():
        return False
    return all(all(_num_eq(x, y) for x, y in zip(da[k], db[k])) for k in da)


def result_digest(cols: list[tuple[str, str]], rows: list[tuple]) -> str:
    """Order-insensitive hash; numerics rounded to 6 significant digits."""
    order = sorted(range(len(cols)), key=lambda i: cols[i][0])
    def canon(v, n):
        return "null" if v is None else f"{float(v):.6g}" if _is_metric(n) else str(v)
    lines = sorted("|".join(canon(r[i], cols[i][0]) for i in order) for r in rows)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _fetch(con, sql: str):
    cur = con.execute(sql)
    return [(d[0], str(d[1])) for d in cur.description], cur.fetchall()


def _trap_rel_error(oracle, trap) -> float | None:
    """|sum(trap) - sum(oracle)| / |sum(oracle)| over the first numeric column both share."""
    on = {n for n, _ in oracle[0] if _is_metric(n)}
    col = next((n for n, _ in trap[0] if _is_metric(n) and n in on), None)
    if col is None:
        return None
    def total(side):
        i = [n for n, _ in side[0]].index(col)
        return sum(float(r[i]) for r in side[1] if r[i] is not None)
    base = total(oracle)
    return abs(total(trap) - base) / abs(base) if base else None


def _child(conn, q: SuiteQuery, warehouse: str, memory_limit: str, threads: int | None, spill_dir: str,
           warm_repeats: int) -> None:
    import duckdb
    try:
        con = duckdb.connect(warehouse, read_only=True)
        con.execute(f"SET memory_limit='{memory_limit}'; SET temp_directory='{spill_dir}'; SET enable_progress_bar=false")
        if threads:
            con.execute(f"SET threads={threads}")
        t0 = time.perf_counter()
        cols, rows = _fetch(con, q.sql)
        cold_ms = (time.perf_counter() - t0) * 1000
        warm, cpu0, wall0 = [], time.process_time(), time.perf_counter()
        for _ in range(warm_repeats):
            t0 = time.perf_counter()
            con.execute(q.sql).fetchall()
            warm.append((time.perf_counter() - t0) * 1000)
        warm_cores = (time.process_time() - cpu0) / (time.perf_counter() - wall0)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
        conn.send(("warm_done", rss))
        oracle = _fetch(con, q.oracle_sql)
        trap_err = None
        if q.trap_sql:
            try:
                trap_err = _trap_rel_error(oracle, _fetch(con, q.trap_sql))
            except duckdb.Error:
                pass
        qs = statistics.quantiles(warm, n=20, method="inclusive") if len(warm) > 1 else warm * 19
        conn.send(("ok", dict(rows=len(rows), result_sha256=result_digest(cols, rows),
                              oracle_match=rows_match((cols, rows), oracle), trap_rel_error=trap_err,
                              cold_ms=cold_ms, warm_ms_p50=statistics.median(warm), warm_ms_p95=qs[18],
                              warm_cores=warm_cores)))
    except Exception as e:  # noqa: BLE001
        kind = "oom" if type(e).__name__ == "OutOfMemoryException" else "error"
        conn.send(("failed", (kind, f"{type(e).__name__}: {e}"[:500])))


def _dir_bytes(d: Path) -> int:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) if d.exists() else 0


def measure(q: SuiteQuery, warehouse: Path, memory_limit: str, threads: int | None,
            timeout_s: int, warm_repeats: int) -> Outcome:
    """Run in a child process so an OOM kill or a hang becomes Failed, not a dead harness.

    Order: fresh process -> cold run -> warm_repeats runs -> oracle run -> optional trap run -> compare.
    Oracle and trap runs are not timed. (Dropping the OS page cache before the cold run is EC2-only, root.)
    RSS and spill peaks are parent-sampled every 100 ms and frozen when the warm runs end, so they describe
    the query, not the oracle.
    """
    spill = warehouse.parent / "spill"
    parent, child_end = mp.get_context("spawn").Pipe()
    proc = mp.get_context("spawn").Process(
        target=_child, args=(child_end, q, str(warehouse), memory_limit, threads, str(spill), warm_repeats))
    t0 = time.perf_counter()
    proc.start()
    ps = psutil.Process(proc.pid)
    rss = spill_peak = 0
    frozen: tuple[int, int] | None = None
    msg = None
    while msg is None or msg[0] == "warm_done":
        try:
            if frozen is None:
                rss = max(rss, ps.memory_info().rss)
                spill_peak = max(spill_peak, _dir_bytes(spill))
        except psutil.Error:
            pass
        if parent.poll(SAMPLE_S):
            try:
                msg = parent.recv()
            except EOFError:
                msg = ("died", None)
            if msg[0] == "warm_done":
                rss = max(rss, msg[1])
                frozen = (rss, spill_peak)
        elif not proc.is_alive():
            msg = ("died", None)
        if time.perf_counter() - t0 > timeout_s:
            msg = ("timeout", None)
        if msg is not None and msg[0] in ("ok", "failed", "died", "timeout"):
            break
    elapsed_ms = (time.perf_counter() - t0) * 1000
    if proc.is_alive():
        proc.kill()
    proc.join()
    rss, spill_peak = frozen or (rss, spill_peak)
    kind, payload = msg
    if kind == "ok":
        return Ok(peak_rss_bytes=rss, peak_spill_bytes=spill_peak, **payload)
    if kind == "timeout":
        return Failed("timeout", f"exceeded {timeout_s}s", elapsed_ms, rss, spill_peak)
    if kind == "failed":
        return Failed(payload[0], payload[1], elapsed_ms, rss, spill_peak)
    killed = proc.exitcode == -signal.SIGKILL
    return Failed("oom" if killed else "error", f"child exited with code {proc.exitcode}", elapsed_ms, rss,
                  spill_peak)
