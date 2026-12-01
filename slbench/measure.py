"""Executes one compiled query against the marts and returns an Outcome. Owns every timing and resource
number in the results; nothing else measures."""
from __future__ import annotations

import hashlib
import math
import multiprocessing as mp
import random
import resource
import signal
import statistics
import sys
import time
from pathlib import Path

import psutil

from slbench.record import Concurrent, Failed, Ok, Outcome
from slbench.suite import SuiteQuery
from slbench.tiers import parse_byte_size

REL_TOL = 1e-9
SAMPLE_S = 0.1
TRAP_TIMEOUT_S = 300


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


def _has_s3_views(con) -> bool:
    """Taxi's raw_* views read the lake directly, so on EC2 the oracles need the same S3 access dbt had."""
    return con.execute("SELECT count(*) FROM duckdb_views() WHERE NOT internal AND sql LIKE '%s3://%'").fetchone()[0] > 0


def _connect(warehouse: str, memory_limit: str, threads: int | None, spill_dir: str):
    """The one way every measuring process opens the warehouse: read_only, capped."""
    import duckdb
    con = duckdb.connect(warehouse, read_only=True)
    if _has_s3_views(con):
        con.execute("INSTALL httpfs; LOAD httpfs")
        con.execute("CREATE SECRET (TYPE s3, PROVIDER credential_chain, REGION 'eu-north-1')")
    con.execute(f"SET memory_limit='{memory_limit}'; SET temp_directory='{spill_dir}'; SET enable_progress_bar=false")
    if threads:
        con.execute(f"SET threads={threads}")
    return con


def _failure_kind(e: Exception) -> str:
    return "oom" if type(e).__name__ == "OutOfMemoryException" else "error"


def _child(conn, q: SuiteQuery, warehouse: str, memory_limit: str, threads: int | None, spill_dir: str,
           warm_repeats: int) -> None:
    import duckdb
    try:
        con = _connect(warehouse, memory_limit, threads, spill_dir)
        t0 = time.perf_counter()
        cols, rows = _fetch(con, q.sql)
        cold_ms = (time.perf_counter() - t0) * 1000
        warm, cpu0, wall0 = [], time.process_time(), time.perf_counter()
        for _ in range(warm_repeats):
            t0 = time.perf_counter()
            con.execute(q.sql).fetchall()
            warm.append((time.perf_counter() - t0) * 1000)
        warm_cores = (time.process_time() - cpu0) / (time.perf_counter() - wall0)
        conn.send(("warm_done", _own_peak_rss()))
        oracle = _fetch(con, q.oracle_sql)
        qs = statistics.quantiles(warm, n=20, method="inclusive") if len(warm) > 1 else warm * 19
        conn.send(("ok", dict(rows=len(rows), result_sha256=result_digest(cols, rows),
                              oracle_match=rows_match((cols, rows), oracle), trap_rel_error=None, trap_status=None,
                              cold_ms=cold_ms, warm_ms_p50=statistics.median(warm), warm_ms_p95=qs[18],
                              warm_cores=warm_cores)))
    except Exception as e:  # noqa: BLE001
        conn.send(("failed", (_failure_kind(e), f"{type(e).__name__}: {e}"[:500])))
        return
    if q.trap_sql:
        try:
            conn.send(("trap", ("ok", _trap_rel_error(oracle, _fetch(con, q.trap_sql)))))
        except duckdb.Error:
            conn.send(("trap", ("error", None)))


def _own_peak_rss() -> int:
    """This process's peak RSS. Linux keeps ru_maxrss across exec, so a spawned child would report its parent's
    peak; VmHWM belongs to the process's own address space."""
    try:
        hwm = next(l for l in Path("/proc/self/status").read_text().splitlines() if l.startswith("VmHWM:"))
        return int(hwm.split()[1]) * 1024
    except OSError:
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def _dir_bytes(d: Path) -> int:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) if d.exists() else 0


def measure(q: SuiteQuery, warehouse: Path, memory_limit: str, threads: int | None,
            timeout_s: int, warm_repeats: int, trap_timeout_s: int = TRAP_TIMEOUT_S) -> Outcome:
    """Run in a child process so an OOM kill or a hang becomes Failed, not a dead harness.

    Order: fresh process -> cold run -> warm_repeats runs -> oracle run -> compare -> optional trap run.
    Oracle and trap runs are not timed. timeout_s bounds everything up to the oracle; the trap gets its own
    trap_timeout_s, because naive SQL can be quadratic and must not turn a fast query into a timeout. (Dropping the OS page cache before the cold run is EC2-only, root.)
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
    if msg[0] == "ok" and q.trap_sql:
        trap = parent.recv() if parent.poll(trap_timeout_s) else ("trap", ("timeout", None))
        msg[1]["trap_status"], msg[1]["trap_rel_error"] = trap[1]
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


def _reader_child(conn, suite: list[SuiteQuery], warehouse: str, memory_limit: str, threads: int | None,
                  spill_dir: str, rounds: int, seed: int, check_oracle: bool) -> None:
    """One of N concurrent readers. Phases: connect, (reader 0 only) oracle-check each query untimed, report
    "ready", wait for "go", then run the whole suite `rounds` times, each round in a fresh shuffled order."""
    import duckdb
    try:
        con = _connect(warehouse, memory_limit, threads, spill_dir)
        checks: dict[str, tuple[int, bool] | None] = {}
        for q in suite if check_oracle else []:
            try:
                got = _fetch(con, q.sql)
                checks[q.name] = (len(got[1]), rows_match(got, _fetch(con, q.oracle_sql)))
            except duckdb.Error:
                checks[q.name] = None
        conn.send(("ready", checks))
        conn.recv()
        rng = random.Random(seed)
        lat: dict[str, list[float]] = {q.name: [] for q in suite}
        errs: dict[str, list[tuple[str, str]]] = {q.name: [] for q in suite}
        for _ in range(rounds):
            order = list(suite)
            rng.shuffle(order)
            for q in order:
                t0 = time.perf_counter()
                try:
                    con.execute(q.sql).fetchall()
                    lat[q.name].append((time.perf_counter() - t0) * 1000)
                except duckdb.Error as e:
                    errs[q.name].append((_failure_kind(e), f"{type(e).__name__}: {e}"[:500]))
        conn.send(("done", (lat, errs)))
    except Exception as e:  # noqa: BLE001
        conn.send(("failed", (_failure_kind(e), f"{type(e).__name__}: {e}"[:500])))


def _p50_p95(lat: list[float]) -> tuple[float, float]:
    qs = statistics.quantiles(lat, n=20, method="inclusive") if len(lat) > 1 else lat * 19
    return statistics.median(lat), qs[18]


def measure_readers(suite: list[SuiteQuery], warehouse: Path, memory_limit: str, n: int, threads: int | None,
                    timeout_s: int, rounds: int) -> dict[str, Outcome]:
    """N read_only reader processes, each with memory_limit / n, each running the whole suite `rounds` times.

    Same child-process and 100 ms sampling machinery as `measure`, so an OOM kill is a Failed result, not a
    dead harness. Readers start the timed phase together (a "go" after all are connected), so qps is
    completions / wall seconds of that phase. RSS is the peak of the sum across live readers.
    """
    per = f"{parse_byte_size(memory_limit) // n // 10**6}MB"
    spill = warehouse.parent / "spill"
    ctx = mp.get_context("spawn")
    pipes, procs = [], []
    for i in range(n):
        parent, child_end = ctx.Pipe()
        proc = ctx.Process(target=_reader_child, args=(child_end, suite, str(warehouse), per, threads, str(spill),
                                                       rounds, i, i == 0))
        proc.start()
        pipes.append(parent)
        procs.append(proc)
    pss = [psutil.Process(p.pid) for p in procs]
    peaks = {"rss": 0, "spill": 0}

    def sample() -> None:
        total = 0
        for ps, proc in zip(pss, procs):
            try:
                total += ps.memory_info().rss if proc.is_alive() else 0
            except psutil.Error:
                pass
        peaks["rss"], peaks["spill"] = max(peaks["rss"], total), max(peaks["spill"], _dir_bytes(spill))

    def gather(waiting: set[int], into: list, t_end: float) -> None:
        """Fill into[i] with reader i's next message, or ("died" | "timeout", None)."""
        while waiting:
            sample()
            for i in list(waiting):
                if pipes[i].poll(0):
                    try:
                        into[i] = pipes[i].recv()
                    except EOFError:
                        into[i] = ("died", None)
                elif not procs[i].is_alive():
                    into[i] = ("died", None)
                elif time.perf_counter() > t_end:
                    into[i] = ("timeout", None)
                else:
                    continue
                waiting.discard(i)
            time.sleep(SAMPLE_S)

    t0 = time.perf_counter()
    ready: list = [None] * n
    gather(set(range(n)), ready, t0 + timeout_s)
    go = [i for i in range(n) if ready[i][0] == "ready"]
    for i in go:
        pipes[i].send("go")
    t_go = time.perf_counter()
    done = list(ready)
    gather(set(go), done, t_go + timeout_s)
    wall = time.perf_counter() - t_go
    for p in procs:
        if p.is_alive():
            p.kill()
        p.join()
    return _summarize(suite, done, procs, ready[0][1] if ready[0][0] == "ready" else {}, per, wall, peaks["rss"],
                      peaks["spill"], rounds, (time.perf_counter() - t0) * 1000)


def _summarize(suite, done, procs, checks, per, wall, rss, spill, rounds, elapsed_ms) -> dict[str, Outcome]:
    """Fold the readers' final messages into one outcome per saved query. A reader that did not finish
    ("failed" before timing, killed, timed out) loses all its executions: they count as errors."""
    out: dict[str, Outcome] = {}
    for q in suite:
        lat: list[float] = []
        errs: list[tuple[str, str]] = []
        for st, proc in zip(done, procs):
            if st[0] == "done":
                lat += st[1][0][q.name]
                errs += st[1][1][q.name]
            elif st[0] == "failed":
                errs += [st[1]] * rounds
            elif st[0] == "timeout":
                errs += [("timeout", f"reader exceeded the run timeout")] * rounds
            else:
                kind = "oom" if proc.exitcode == -signal.SIGKILL else "error"
                errs += [(kind, f"reader exited with code {proc.exitcode}")] * rounds
        if not lat:
            kind, msg = errs[-1]
            out[q.name] = Failed(kind, msg, elapsed_ms, rss, spill)
            continue
        p50, p95 = _p50_p95(lat)
        chk = checks.get(q.name)
        out[q.name] = Concurrent(per, chk[0] if chk else 0, chk[1] if chk else None, len(lat), len(errs), p50, p95,
                                 len(lat) / wall, rss, spill)
    return out
