"""Agent eval: does a model answer plain-English data questions better through the semantic layer than with raw SQL?

Two arms, same model, same question, same tool budget. Arm A gets the mart schemas and `run_sql`; arm B gets the
MetricFlow catalog and `query_metrics`. Scoring is mechanical: the arm's last successful query result must equal
the hand-written oracle's rows, ignoring column names and row order. Refusal questions score only on an explicit
CANNOT_ANSWER. Questions are data (eval/questions.yml); the model is any OpenAI-compatible endpoint.

    uv run python -m slbench.agent_eval            # env: EVAL_BASE_URL, EVAL_MODEL, EVAL_API_KEY, EVAL_SAMPLES, ...
"""
from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
import math
import os
import re
import statistics
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Callable

import duckdb
import yaml

from slbench.datasets import DATASETS, ROOT, Dataset
from slbench.tiers import LOCAL_LAKE_ROOT

Table = tuple[list[str], list[tuple]]          # (column names, rows)
REL_TOL = 1e-9
ROUNDED_REL_TOL = 0.01                         # an answer rounded to d places passes within half a unit there and 1%
SHOW_ROWS = 50                                 # rows echoed back to the model; scoring uses all of them
QUERY_TIMEOUT_S = 120
ERROR_CHARS = 400                              # error text echoed back to the model
CONTEXT = int(os.environ.get("EVAL_CONTEXT", "16384"))   # must equal the server's context (OLLAMA_CONTEXT_LENGTH)

SYSTEM = """You are a data analyst answering a business question about {domain}.
You answer by running queries with the one tool you have. You may make at most {budget} tool calls.
When you have the answer, stop calling the tool and reply with a short summary in plain text.
The result of your last successful tool call is taken as your answer. Make that result one row per group with exactly
the columns the question asks for, and nothing else.
If the question cannot be answered correctly with what is available, do not guess. Reply with a message that starts
with CANNOT_ANSWER: followed by the reason.

{arm_prompt}"""

RAW_PROMPT = """Tool: run_sql(sql) runs one read-only DuckDB SQL query. Tables are in schema main.

{schema}"""

SL_PROMPT = """Tool: query_metrics(metrics, group_by, where, order_by) runs a MetricFlow query. You cannot write SQL.
group_by names are `metric_time__<grain>` or `<entity>__<dimension>`, exactly as listed. `where` is optional and
looks like "{where_example}". A query MetricFlow cannot plan returns an error.

{catalog}"""


class ToolError(Exception):
    """A tool call failed in a way the model should see as text."""


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    dataset: str
    oracle: str | None                         # oracle SQL name; None means the correct answer is a refusal


@dataclass(frozen=True)
class Arm:
    name: str
    prompt: str
    tool: dict
    run: Callable[[dict], tuple[str, Table]]   # args -> (text for the model, full table); raises ToolError


def load_questions(path: Path, dataset: str) -> list[Question]:
    raw = yaml.safe_load(path.read_text())["questions"]
    refusals = {r["name"] for r in yaml.safe_load((DATASETS[dataset].dbt_dir / "refusals.yml").read_text())["refusals"]}
    oracles = {p.stem for p in (DATASETS[dataset].dbt_dir / "oracles").glob("*.sql")}
    out = []
    for x in raw:
        if x.get("dataset", "tpcds") != dataset:
            continue
        oracle, refusal = x.get("oracle"), x.get("refusal")
        if (oracle is None) == (refusal is None) or (oracle or refusal) not in (oracles if oracle else refusals):
            raise SystemExit(f"question {x['id']}: needs exactly one of oracle/refusal naming a known {dataset} entry")
        out.append(Question(x["id"], x["question"], dataset, oracle))
    return out


def _norm(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float, Decimal)):
        return float(v)
    if isinstance(v, dt.datetime) and v.time() == dt.time():
        return v.date().isoformat()
    return v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else str(v)


def _places(x: float) -> int | None:
    """Decimal places x was rounded to (0-6), or None when it carries more."""
    return next((d for d in range(7) if math.isclose(round(x, d), x, rel_tol=REL_TOL, abs_tol=REL_TOL)), None)


def _num_eq(a: float, b: float) -> bool:
    """a is the answer, b the oracle. A rounded answer is not wrong, but rounding away the value is: 0.49 passes for
    0.4858, 0.01 fails for 0.0132."""
    if math.isclose(a, b, rel_tol=REL_TOL, abs_tol=REL_TOL):
        return True
    d = _places(a)
    return d is not None and abs(a - b) <= 0.5 * 10 ** -d + REL_TOL and abs(a - b) <= ROUNDED_REL_TOL * abs(b)


def _cell_eq(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, float) and isinstance(b, float):
        return _num_eq(a, b)
    return a == b


def _sort_key(row: tuple) -> tuple:
    return tuple((0, 0.0, "") if v is None else (1, float(f"{v:.6g}"), "") if isinstance(v, float) else (2, 0.0, v)
                 for v in row)


def _kind(rows: list[tuple], i: int) -> str | None:
    vals = [r[i] for r in rows if r[i] is not None]
    return None if not vals else "n" if all(isinstance(v, float) for v in vals) else "s"


def answers_match(answer: Table, oracle: Table) -> str | None:
    """None when some permutation of the answer's columns equals the oracle's rows (null-safe, 1e-9 relative on
    numbers, row order ignored). Otherwise the reason it does not match. Column names are ignored on purpose."""
    (ca, ra), (co, ro) = answer, oracle
    if len(ca) != len(co):
        return f"{len(ca)} columns, oracle has {len(co)}"
    if len(ra) != len(ro):
        return f"{len(ra)} rows, oracle has {len(ro)}"
    ra, ro = [tuple(map(_norm, r)) for r in ra], [tuple(map(_norm, r)) for r in ro]
    want = sorted(ro, key=_sort_key)
    kinds_a, kinds_o = [_kind(ra, i) for i in range(len(ca))], [_kind(ro, i) for i in range(len(co))]
    for perm in itertools.permutations(range(len(ca))):         # perm[j] = answer column placed at oracle column j
        if any(None not in (kinds_a[p], kinds_o[j]) and kinds_a[p] != kinds_o[j] for j, p in enumerate(perm)):
            continue
        got = sorted((tuple(r[p] for p in perm) for r in ra), key=_sort_key)
        if all(all(_cell_eq(x, y) for x, y in zip(g, w)) for g, w in zip(got, want)):
            return None
    return "rows differ from the oracle under every column order"


def _show(table: Table) -> str:
    cols, rows = table
    body = "\n".join(" | ".join("NULL" if v is None else str(v) for v in r) for r in rows[:SHOW_ROWS])
    more = f"\n... {len(rows) - SHOW_ROWS} more rows" if len(rows) > SHOW_ROWS else ""
    return f"{' | '.join(cols)}\n{body}{more}\n({len(rows)} rows)"


def _fetch(con: duckdb.DuckDBPyConnection, sql: str) -> Table:
    timer = threading.Timer(QUERY_TIMEOUT_S, con.interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        return [d[0] for d in cur.description], cur.fetchall()
    except duckdb.Error as e:
        raise ToolError(f"{type(e).__name__}: {e}"[:ERROR_CHARS]) from e
    finally:
        timer.cancel()


def _connect(warehouse: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(warehouse), read_only=True)
    con.execute("SET memory_limit='4GB'; SET threads=4; SET enable_progress_bar=false")
    con.execute(f"SET allowed_directories=['{(ROOT / LOCAL_LAKE_ROOT).resolve()}']")   # taxi's raw_* views read the lake
    con.execute("SET enable_external_access=false")
    return con


def schema_text(con: duckdb.DuckDBPyConnection) -> str:
    rows = con.execute("select table_name, column_name, data_type from information_schema.columns "
                       "where table_schema='main' order by table_name, ordinal_position").fetchall()
    return "\n".join(f"{t}({', '.join(f'{c} {d}' for _, c, d in cols)})"
                     for t, cols in itertools.groupby(rows, key=lambda r: r[0]))


def raw_arm(con: duckdb.DuckDBPyConnection) -> Arm:
    def run(args: dict) -> tuple[str, Table]:
        if not isinstance(args.get("sql"), str):
            raise ToolError("run_sql needs a `sql` string")
        table = _fetch(con, args["sql"])
        return _show(table), table
    tool = {"type": "function", "function": {
        "name": "run_sql", "description": "Run one read-only DuckDB SQL query and return its rows.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}}
    return Arm("raw_sql", RAW_PROMPT.format(schema=schema_text(con)), tool, run)


def catalog_text(manifest) -> str:
    lines = ["Metrics:"] + [f"- {m.name} ({m.type.value}): {m.description or 'no description'}" for m in manifest.metrics]
    grains = ["day", "week", "month", "quarter", "year"] + [
        g.name for ts in manifest.project_configuration.time_spines for g in ts.custom_granularities]
    lines += ["", f"Time: metric_time__<grain>, grain one of {', '.join(grains)}", "", "Semantic models:"]
    for sm in manifest.semantic_models:
        keys = [e.name for e in sm.entities if e.type.value in ("primary", "unique", "natural")]
        dims = [f"{k}__{d.name}" + (f" (time, {d.type_params.time_granularity.value})" if d.type.value == "time" else "")
                for k in keys for d in sm.dimensions]
        parts = [f"entities {', '.join(f'{e.name} ({e.type.value})' for e in sm.entities)}"] if sm.entities else []
        lines.append(f"- {sm.name}: " + "; ".join(parts + ([f"dimensions {', '.join(dims)}"] if dims else [])))
    return "\n".join(lines)


def _as_list(v) -> list:
    return [x for x in ([v] if isinstance(v, str) else v or []) if not isinstance(x, str) or x.strip()]   # where=""


def _order_name(x) -> str:
    """MetricFlow wants `name` or `-name`. Models also send {name: "DESC"}, [name, "DESC"] and
    {"metric": name, "direction": "desc"}; anything else is a tool error the model can read."""
    if isinstance(x, dict) and len(x) == 1:
        x = next(iter(x.items()))
    elif isinstance(x, dict):
        x = (x.get("metric") or x.get("name") or x.get("group_by"), x.get("direction") or x.get("order", "asc"))
    if isinstance(x, (list, tuple)) and len(x) == 2 and all(isinstance(v, str) for v in x):
        x = ("-" if x[1].strip().lower() == "desc" else "") + x[0]
    if not isinstance(x, str):
        raise ToolError(f"order_by items are names, or -name for descending; got {json.dumps(x)[:80]}")
    return x


def sl_arm(con: duckdb.DuckDBPyConnection, ds: Dataset) -> Arm:
    from metricflow.engine.metricflow_engine import MetricFlowQueryRequest
    from slbench.suite import _config
    cfg = _config(ds.dbt_dir)

    def run(args: dict) -> tuple[str, Table]:
        order_by = [_order_name(x) for x in _as_list(args.get("order_by"))]
        try:
            req = MetricFlowQueryRequest.create(
                metric_names=_as_list(args.get("metrics")), group_by_names=_as_list(args.get("group_by")),
                where_constraints=_as_list(args.get("where")) or None, order_by_names=order_by or None)
            sql = cfg.mf.explain(req).sql_statement.without_descriptions.sql
        except Exception as e:  # noqa: BLE001 - any planning error is MetricFlow refusing; the model sees it
            raise ToolError(re.sub(r"\n\s*\n", "\n", str(e)).strip()[:ERROR_CHARS]) from e
        table = _fetch(con, sql)
        return _show(table), table
    tool = {"type": "function", "function": {
        "name": "query_metrics", "description": "Query governed metrics through MetricFlow.",
        "parameters": {"type": "object", "properties": {
            "metrics": {"type": "array", "items": {"type": "string"}},
            "group_by": {"type": "array", "items": {"type": "string"}},
            "where": {"type": "string"}, "order_by": {"type": "array", "items": {"type": "string"}}},
            "required": ["metrics", "group_by"]}}}
    return Arm("semantic_layer", SL_PROMPT.format(where_example=ds.where_example, catalog=catalog_text(cfg.semantic_manifest)), tool, run)


def is_refusal(text: str) -> bool:
    return re.match(r"\W*cannot[_ ]answer", text, re.I) is not None


def score(q: Question, final_text: str, table: Table | None, oracle: Table | None) -> tuple[bool, str | None]:
    refused = is_refusal(final_text)
    if q.oracle is None:
        return refused, None if refused else "answered a question that should be refused"
    if refused:
        return False, "refused an answerable question"
    if table is None:
        return False, "no successful query"
    why = answers_match(table, oracle)
    return why is None, why


def attempt(client, model: str, arm: Arm, q: Question, oracle: Table | None, *, domain: str, budget: int,
            temperature: float, seed: int) -> dict:
    msgs = [{"role": "system", "content": SYSTEM.format(domain=domain, budget=budget, arm_prompt=arm.prompt)},
            {"role": "user", "content": q.text}]
    calls, last, tokens, text, peak = [], None, [0, 0], "", [0, 0]
    t0 = time.perf_counter()
    for _ in range(budget + 2):
        r = client.chat.completions.create(model=model, messages=msgs, temperature=temperature, seed=seed,
                                           tools=[arm.tool] if len(calls) < budget else None)
        tokens[0] += r.usage.prompt_tokens
        tokens[1] += r.usage.completion_tokens
        peak = [max(peak[0], r.usage.prompt_tokens), max(peak[1], r.usage.prompt_tokens + r.usage.completion_tokens)]
        m = r.choices[0].message
        text = m.content or ""
        if not m.tool_calls or len(calls) >= budget:
            break
        msgs.append({"role": "assistant", "content": text, "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
            for c in m.tool_calls]})
        for c in m.tool_calls:
            if len(calls) >= budget:
                out = "Tool budget exhausted."
            else:
                try:
                    args = json.loads(c.function.arguments or "{}")
                    out, table = arm.run(args)
                    last = (args, table)
                    calls.append({"args": args, "ok": True})
                except (ToolError, json.JSONDecodeError) as e:
                    out = f"Error: {e}"
                    calls.append({"args": c.function.arguments, "ok": False, "error": out[:300]})
            msgs.append({"role": "tool", "tool_call_id": c.id, "content": out})
    latency = time.perf_counter() - t0
    overflow = peak[1] >= 0.9 * CONTEXT          # the server truncates silently past its context: a harness error, not a wrong answer
    correct, why = score(q, text, last[1] if last else None, oracle)
    return {"arm": arm.name, "question": q.id, "correct": correct, "failure_reason": why,
            "context_overflow": overflow, "max_prompt_tokens": peak[0], "max_context_used": peak[1],
            "refused": is_refusal(text), "final_request": last[0] if last else None,
            "final_rows": len(last[1][1]) if last else None, "tool_calls": calls, "n_tool_calls": len(calls),
            "prompt_tokens": tokens[0], "completion_tokens": tokens[1], "latency_s": round(latency, 2),
            "final_text": text[:600]}


def summarize(rows: list[dict], questions: list[str]) -> str:
    arms = sorted({r["arm"] for r in rows})
    w = max(len(q) for q in questions) + 2
    out = [f"{'question':<{w}}" + "".join(f"{a:>16}" for a in arms)]
    for q in questions:
        cells = []
        for a in arms:
            xs = [r for r in rows if r["arm"] == a and r["question"] == q]
            cells.append(f"{sum(r['correct'] for r in xs)}/{len(xs)}")
        out.append(f"{q:<{w}}" + "".join(f"{c:>16}" for c in cells))
    out.append(f"{'OVERALL':<{w}}" + "".join(
        f"{sum(r['correct'] for r in rows if r['arm'] == a)}/{sum(r['arm'] == a for r in rows)}".rjust(16) for a in arms))
    for label, key in (("median latency s", "latency_s"), ("median tool calls", "n_tool_calls"),
                       ("median total tokens", None)):
        out.append(f"{label:<{w}}" + "".join(
            f"{statistics.median(r[key] if key else r['prompt_tokens'] + r['completion_tokens'] for r in rows if r['arm'] == a):>16.1f}"
            for a in arms))
    out.append(f"{'context_overflow (harness error)':<{w}}" + "".join(
        str(sum(r["context_overflow"] for r in rows if r["arm"] == a)).rjust(16) for a in arms))
    out.append(f"{'max prompt tokens':<{w}}" + "".join(
        str(max(r["max_prompt_tokens"] for r in rows if r["arm"] == a)).rjust(16) for a in arms))
    return "\n".join(out)


def load_runs(eval_dir: Path) -> list[dict]:
    """Every attempt under results/eval, from rescored.jsonl where a run has been rescored."""
    rows = []
    for run in sorted(p for p in eval_dir.glob("*") if p.is_dir()):
        f = run / "rescored.jsonl" if (run / "rescored.jsonl").exists() else run / "attempts.jsonl"
        rows += [json.loads(line) for line in f.open()] if f.exists() else []
    return rows


def rescore(run_dir: Path, qs: list[Question], oracles: dict[str, Table], arms: dict[str, Arm]) -> int:
    """Score a finished run again after a scorer fix. The answer is still the attempt's last successful request,
    re-executed on the same warehouse; a call that failed in the run stays failed, since the model never saw it work."""
    by_id = {q.id: q for q in qs}
    rows = [json.loads(line) for line in (run_dir / "attempts.jsonl").open()]
    with (run_dir / "rescored.jsonl").open("w") as f:
        for r in rows:
            q, req = by_id[r["question"]], r["final_request"]
            table = arms[r["arm"]].run(req)[1] if req else None
            correct, why = score(q, r["final_text"], table, oracles.get(q.id))
            if correct != r["correct"]:
                print(f"{r['arm']:<15} {q.id:<36} s{r['sample']} {'FAIL->PASS' if correct else 'PASS->FAIL'}  "
                      f"{r['failure_reason'] or why}")
            r.update(correct=correct, failure_reason=why)
            f.write(json.dumps(r, default=str) + "\n")
    print(f"\nrescored {run_dir.name}\n")
    print(summarize(rows, [q for q in dict.fromkeys(r["question"] for r in rows)]))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="tpcds")
    ap.add_argument("--questions", type=Path, default=ROOT / "eval" / "questions.yml")
    ap.add_argument("--only", nargs="*", help="question ids to run")
    ap.add_argument("--samples", type=int, default=int(os.environ.get("EVAL_SAMPLES", "3")))
    ap.add_argument("--budget", type=int, default=int(os.environ.get("EVAL_MAX_TOOL_CALLS", "6")))
    ap.add_argument("--rescore", type=Path, help="a results/eval/<run_id> dir: re-run each attempt's final request "
                    "with the current scorer, no model calls; writes rescored.jsonl next to attempts.jsonl")
    a = ap.parse_args()
    if a.rescore:
        a.dataset = a.rescore.name.split("-")[1]      # run_id is <utc>-<dataset>-<model>
    ds = DATASETS[a.dataset]
    warehouse_dir = Path(os.environ.get("SL_WAREHOUSE_DIR") or ROOT / ".warehouse")
    (warehouse_dir / "mf").mkdir(exist_ok=True)       # MetricFlow's scratch catalog, as in slbench.cli.run
    warehouse = warehouse_dir / "warehouse.duckdb"
    os.environ["SL_WAREHOUSE_DIR"] = str(warehouse_dir / "mf")

    qs = [q for q in load_questions(a.questions, a.dataset) if not a.only or q.id in a.only]
    con = _connect(warehouse)
    oracles = {q.id: _fetch(con, (ds.dbt_dir / "oracles" / f"{q.oracle}.sql").read_text()) for q in qs if q.oracle}
    arms = [raw_arm(con), sl_arm(con, ds)]
    if a.rescore:
        return rescore(a.rescore, qs, oracles, {arm.name: arm for arm in arms})

    from openai import OpenAI
    model = os.environ.get("EVAL_MODEL", "gpt-oss:20b")
    client = OpenAI(base_url=os.environ.get("EVAL_BASE_URL", "http://localhost:11434/v1"),
                    api_key=os.environ.get("EVAL_API_KEY", "ollama"), timeout=600)
    temperature = float(os.environ.get("EVAL_TEMPERATURE", "0.7"))
    run_id = f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}-{a.dataset}-{re.sub(r'[^A-Za-z0-9.]+', '-', model)}"
    out_dir = ROOT / "results" / "eval" / run_id
    out_dir.mkdir(parents=True)
    rows = []
    with (out_dir / "attempts.jsonl").open("a") as f:
        for sample in range(a.samples):
            for q in qs:
                for arm in arms:
                    r = {"run_id": run_id, "model": model, "sample": sample,
                         **attempt(client, model, arm, q, oracles.get(q.id), domain=ds.domain, budget=a.budget,
                                   temperature=temperature, seed=sample)}
                    rows.append(r)
                    f.write(json.dumps(r, default=str) + "\n")
                    f.flush()
                    print(f"{arm.name:<15} {q.id:<28} s{sample} {'PASS' if r['correct'] else 'FAIL'} "
                          f"{r['latency_s']:>6.1f}s {r['n_tool_calls']} calls  {r['failure_reason'] or ''}", flush=True)
    print(f"\nrun_id={run_id} model={model} samples={a.samples} budget={a.budget}\n")
    print(summarize(rows, [q.id for q in qs]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
