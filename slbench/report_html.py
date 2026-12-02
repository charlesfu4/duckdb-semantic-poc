"""One self-contained HTML page from the latest run of each tier. Pure: parsed rows in, a string out.

Rows come from record.read_latest; tiers from tiers.load_tiers. No network, no files, no clock.
"""
from __future__ import annotations

import json
import math
from html import escape
from types import SimpleNamespace

from slbench.tiers import parse_byte_size

INTERACTIVE_MS = 1000.0          # p50 at or under this counts as interactive
PALETTE_SLOTS = 8                # dataviz categorical slots; series past the 8th reuse colors (legend + table disambiguate)

ICONS = {"match": "✓", "MISMATCH": "✗", "oom": "▲", "timeout": "◷", "error": "!", "refused": "✓",
         "ANSWERED": "✗", "confirmed": "✓", "FALSIFIED": "✗", "pending": "–", "ok": "✓"}
BAD = {"MISMATCH", "ANSWERED", "FALSIFIED", "error"}
FINDING = {"oom", "timeout"}     # failures the benchmark treats as findings, not harness faults


# ---- formatting -----------------------------------------------------------------------------------------------
def fmt_ms(v: float | None) -> str:
    if v is None:
        return "–"
    if v < 10:
        return f"{v:.1f} ms"
    if v < 1000:
        return f"{v:.0f} ms"
    if v < 60_000:
        return f"{v / 1000:.1f} s"
    return f"{v / 60_000:.1f} min"


def fmt_bytes(v: float | None) -> str:
    if v is None:
        return "–"
    if v >= 2**30:
        return f"{v / 2**30:.1f} GiB"
    if v >= 2**20:
        return f"{v / 2**20:.0f} MiB"
    return f"{v / 2**10:.0f} KiB" if v else "0"


def scale_of(rows: list, tiers: dict, t: str) -> float:
    """x on the scale curve: the TPC-DS scale factor, or a taxi tier's measured row count."""
    return tiers[t].sf if tiers[t].sf is not None else next(x.lake_rows for x in rows if x.tier == t)


def fmt_scale(rows: list, tiers: dict, t: str, long: bool = False) -> str:
    tier = tiers[t]
    if tier.sf is not None:
        return f"SF{tier.sf:g}"
    n = f"{scale_of(rows, tiers, t) / 1e6:.1f}M rows"
    return f"{n}, {tier.window[0]} to {tier.window[1]}, {'+'.join(tier.fleets)}" if long else n


def fmt_x(rel: float) -> str:
    return f"{rel + 1:,.0f}×" if rel >= 10 else f"{rel * 100:.1f}%"


# ---- reading the rows -----------------------------------------------------------------------------------------
def cell_status(x: SimpleNamespace) -> str:
    if x.status == "ok":
        return "match" if x.oracle_match else "MISMATCH"
    return x.kind


def primary_rows(rows: list, tier: str) -> list:
    """The tier's query rows at its largest memory cap: the cap that answers 'does it work at all'."""
    q = [x for x in rows if x.record == "query" and x.tier == tier]
    if not q:
        return []
    top = max((x.memory_limit for x in q), key=parse_byte_size)
    return [x for x in q if x.memory_limit == top]


def tiers_with_rows(rows: list, tiers: dict) -> list[str]:
    seen = {x.tier for x in rows}
    return sorted((t for t in tiers if t in seen), key=lambda t: scale_of(rows, tiers, t))


def queries_of(rows: list) -> list[str]:
    return sorted({x.saved_query for x in rows if x.record == "query"})


def is_interactive(x: SimpleNamespace) -> bool:
    return x.status == "ok" and x.warm_ms_p50 <= INTERACTIVE_MS


# ---- verdict --------------------------------------------------------------------------------------------------
def verdict(rows: list, tiers: dict) -> tuple[str, str]:
    order = tiers_with_rows(rows, tiers)
    q = [x for x in rows if x.record == "query"]
    ok = [x for x in q if x.status == "ok"]
    matched = sum(bool(x.oracle_match) for x in ok)
    ref = [x for x in rows if x.record == "refusal"]
    held = sum(x.status == "refused_as_expected" for x in ref)
    unanswered = len(q) - len(ok)
    names = ", ".join(order)
    good = matched == len(ok) and held == len(ref)
    a = (f"The semantic layer gave correct answers at every tier measured ({names}): {matched} of {len(ok)} "
         f"answered query runs matched their hand-written oracle, and {held} of {len(ref)} refusal checks held")
    a += "." if not unanswered else f"; {unanswered} further run{'s' * (unanswered != 1)} produced no answer (oom, timeout or error), so {'they have' if unanswered != 1 else 'it has'} no oracle result."
    if not good:
        a = a.replace("gave correct answers at every tier", "did NOT give correct answers at every tier")

    last_ok, first_bad = None, None
    for t in order:
        rs = primary_rows(rows, t)
        slow = sorted((x for x in rs if not is_interactive(x)), key=lambda x: -(x.warm_ms_p50 or x.elapsed_ms or 0))
        if slow and first_bad is None:
            first_bad = (t, slow, rs)
        elif not slow and first_bad is None:
            last_ok = t
    if first_bad is None:
        t = order[-1]
        b = (f"Every query stayed interactive (p50 at or under {fmt_ms(INTERACTIVE_MS)}) through the largest tier "
             f"measured, {t} ({fmt_scale(rows, tiers, t)}, {_box(rows, t)}); DuckDB has not yet stopped being interactive on this hardware.")
    else:
        t, slow, rs = first_bad
        worst = ", ".join(f"{x.saved_query} ({_outcome_text(x)})" for x in slow[:3])
        before = (f"Every query was interactive (p50 at or under {fmt_ms(INTERACTIVE_MS)}) through {last_ok} "
                  f"({fmt_scale(rows, tiers, last_ok)}); " if last_ok else "")
        b = (f"{before}at {t} ({fmt_scale(rows, tiers, t)}, {_box(rows, t)}) {len(slow)} of {len(rs)} queries are no longer "
             f"interactive: {worst}{', and others' if len(slow) > 3 else ''}.")
        b = b[0].upper() + b[1:]
        top = order[-1]
        if top != t:
            tr = primary_rows(rows, top)
            b += f" At the largest tier, {top} ({fmt_scale(rows, tiers, top)}), {sum(map(is_interactive, tr))} of {len(tr)} are still interactive."
    return a, b


def _box(rows: list, tier: str) -> str:
    x = next(x for x in rows if x.tier == tier)
    return "local laptop" if x.instance_type == "local" else x.instance_type


def _outcome_text(x: SimpleNamespace) -> str:
    return fmt_ms(x.warm_ms_p50) + " p50" if x.status == "ok" else f"{x.kind} after {fmt_ms(x.elapsed_ms)}"


# ---- tables ---------------------------------------------------------------------------------------------------
def badge(label: str, text: str | None = None) -> str:
    kind = "bad" if label in BAD else "find" if label in FINDING else "good" if label in ICONS else "none"
    return (f'<span class="b {kind}"><span class="ic" aria-hidden="true">{ICONS.get(label, "–")}</span>'
            f'{escape(text or label)}</span>')


def table(head: list[str], body: list[list[str]], cls: str = "", caption: str = "") -> str:
    """Cells are already-escaped HTML. Headings starting with '#' are right-aligned numeric columns."""
    th = "".join(f'<th scope="col"{" class=n" if h.startswith("#") else ""}>{escape(h.lstrip("#"))}</th>' for h in head)
    num = [h.startswith("#") for h in head]
    tr = "".join("<tr>" + "".join(f'<td{" class=n" if num[i] else ""}>{c}</td>' for i, c in enumerate(r)) + "</tr>"
                 for r in body)
    cap = f"<caption>{escape(caption)}</caption>" if caption else ""
    return f'<div class="scroll"><table class="{cls}">{cap}<thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'


def tier_head(rows: list, tiers: dict, order: list[str]) -> list[str]:
    return [f"{t} · {fmt_scale(rows, tiers, t)}" for t in order]


def matrix(rows: list, tiers: dict, order: list[str]) -> str:
    prim = {t: {x.saved_query: x for x in primary_rows(rows, t)} for t in order}
    body = []
    for name in queries_of(rows):
        cells = [f"<code>{escape(name)}</code>"]
        for t in order:
            x = prim[t].get(name)
            cells.append(badge("pending", "not run") if x is None else badge(cell_status(x)))
        body.append(cells)
    return table(["saved query"] + tier_head(rows, tiers, order), body, "matrix")


def refusals(rows: list, tiers: dict, order: list[str]) -> str:
    ref = {(x.saved_query, x.tier): x for x in rows if x.record == "refusal"}
    names = sorted({n for n, _ in ref})
    body = []
    for n in names:
        cells = [f"<code>{escape(n)}</code>"]
        for t in order:
            x = ref.get((n, t))
            if x is None:
                cells.append(badge("pending", "not run"))
            elif x.status == "refused_as_expected":
                cells.append(badge("refused"))
            else:
                cells.append(badge("ANSWERED", x.status.replace("_", " ")))
        body.append(cells)
    return table(["query MetricFlow must refuse"] + tier_head(rows, tiers, order), body)


def traps(rows: list, tiers: dict, order: list[str]) -> str:
    prim = {t: {x.saved_query: x for x in primary_rows(rows, t)} for t in order}
    names = [n for n in queries_of(rows)
             if any(prim[t].get(n) and (prim[t][n].trap_rel_error is not None or prim[t][n].trap_status) for t in order)]
    if not names:
        return "<p class=muted>No saved query has a trap SQL recorded.</p>"
    body = []
    for n in names:
        cells = [f"<code>{escape(n)}</code>"]
        for t in order:
            x = prim[t].get(n)
            if x is not None and x.trap_status == "timeout":
                cells.append(badge("timeout", "did not finish in 5 min"))
            else:
                cells.append("–" if x is None or x.trap_rel_error is None else f"<strong>{fmt_x(x.trap_rel_error)}</strong>")
        body.append(cells)
    return table(["saved query"] + [f"#{h}" for h in tier_head(rows, tiers, order)], body, "trap")


# ---- charts ---------------------------------------------------------------------------------------------------
W, H, ML, MR, MT, MB = 760, 340, 64, 18, 22, 54


class Axis:
    def __init__(self, lo: float, hi: float, log: bool, a: float, b: float):
        self.lo, self.hi, self.log, self.a, self.b = lo, hi, log, a, b

    def __call__(self, v: float) -> float:
        f = math.log10 if self.log else float
        return self.a + (f(v) - f(self.lo)) / (f(self.hi) - f(self.lo)) * (self.b - self.a)


def line_chart(cid: str, series: list[dict], xticks: list[tuple[float, str]], xlog: bool, ylog: bool,
               ytick_fmt, ytitle: str, guide: tuple[float, str] | None = None, h: int = H, W: int = W) -> str:
    """series: {name, slot, points: [{x, y, kind: ok|timeout|oom|error, text}]}. Server-drawn SVG; the tooltip data
    rides along as JSON so the page needs script only for hover."""
    pts = [p for s in series for p in s["points"] if p["y"] is not None]
    xs = [x for x, _ in xticks]
    if xlog:
        xlo, xhi = min(xs) / 1.8, max(xs) * 1.8
    else:
        xlo, xhi = 0, max(xs) * 1.05
    ys = [p["y"] for p in pts] + ([guide[0]] if guide else [])
    if ylog:
        ylo = 10 ** math.floor(math.log10(min(ys)))
        yhi = 10 ** math.ceil(math.log10(max(ys) * 1.05))
        yt = [10 ** k for k in range(int(math.log10(ylo)), int(math.log10(yhi)) + 1)]
    else:
        ylo, yhi = 0, max(ys) * 1.1
        step = 10 ** math.floor(math.log10(yhi / 4))
        step *= next(m for m in (1, 2, 2.5, 5, 10) if yhi / (step * m) <= 5)
        yt = [i * step for i in range(int(yhi / step) + 1)]
        yhi = max(yhi, yt[-1])
    X, Y = Axis(xlo, xhi, xlog, ML, W - MR), Axis(ylo, yhi, ylog, h - MB, MT)
    o = [f'<svg class="chart" id="{cid}" viewBox="0 0 {W} {h}" role="img" tabindex="0" aria-label="{escape(ytitle)}">']
    for v in yt:
        o.append(f'<line class="grid" x1="{ML}" x2="{W - MR}" y1="{Y(v):.1f}" y2="{Y(v):.1f}"/>'
                 f'<text class="tick" x="{ML - 8}" y="{Y(v) + 4:.1f}" text-anchor="end">{escape(ytick_fmt(v))}</text>')
    o.append(f'<line class="axis" x1="{ML}" x2="{W - MR}" y1="{h - MB}" y2="{h - MB}"/>')
    for v, label in xticks:
        top, _, bottom = label.partition("\n")
        o.append(f'<line class="axis" x1="{X(v):.1f}" x2="{X(v):.1f}" y1="{h - MB}" y2="{h - MB + 4}"/>'
                 f'<text class="tick" x="{X(v):.1f}" y="{h - MB + 18}" text-anchor="middle">{escape(top)}</text>'
                 f'<text class="tick sub" x="{X(v):.1f}" y="{h - MB + 33}" text-anchor="middle">{escape(bottom)}</text>')
    if guide:
        gy = Y(guide[0])
        o.append(f'<line class="guide" x1="{ML}" x2="{W - MR}" y1="{gy:.1f}" y2="{gy:.1f}"/>'
                 f'<text class="tick guide-l" x="{W - MR - 4}" y="{gy - 5:.1f}" text-anchor="end">{escape(guide[1])}</text>')
    o.append(f'<text class="tick" x="6" y="11">{escape(ytitle)}</text>')
    for s in series:
        c = f'var(--series-{s["slot"] % PALETTE_SLOTS + 1})'
        ok = [p for p in s["points"] if p["kind"] == "ok"]
        d = " ".join(f'{"M" if i == 0 else "L"}{X(p["x"]):.1f},{Y(p["y"]):.1f}' for i, p in enumerate(ok))
        o.append(f'<g class="ser" data-s="{escape(s["name"])}" style="--c:{c}">')
        if len(ok) > 1:
            o.append(f'<path class="ln" d="{d}"/>')
        for p in s["points"]:
            if p["y"] is None:
                continue
            cx, cy = X(p["x"]), Y(p["y"])
            o.append(_marker(p["kind"], cx, cy))
        o.append("</g>")
    o.append(f'<line class="xh" x1="0" x2="0" y1="{MT}" y2="{h - MB}" visibility="hidden"/></svg>')
    tip = [{"px": round(X(x), 1), "title": label.replace("\n", " "),
            "rows": sorted(([s["name"], s["slot"] % PALETTE_SLOTS + 1, p["text"], p["y"] or 0] for s in series
                            for p in s["points"] if p["x"] == x), key=lambda r: -r[3])}
           for x, label in xticks]
    data = json.dumps(tip).replace("</", "<\\/")
    return (f'<div class="chartbox" data-chart="{cid}"><div class="tip" hidden></div>{"".join(o)}'
            f'<script type="application/json" id="{cid}-data">{data}</script></div>')


def _marker(kind: str, x: float, y: float) -> str:
    if kind == "ok":
        return f'<circle class="pt" cx="{x:.1f}" cy="{y:.1f}" r="4.5"/>'
    if kind == "timeout":      # cross
        return (f'<path class="fail" d="M{x - 5.5:.1f},{y - 5.5:.1f}L{x + 5.5:.1f},{y + 5.5:.1f}'
                f'M{x - 5.5:.1f},{y + 5.5:.1f}L{x + 5.5:.1f},{y - 5.5:.1f}"/>')
    if kind == "oom":          # hollow square
        return f'<rect class="fail" x="{x - 5:.1f}" y="{y - 5:.1f}" width="10" height="10" rx="1"/>'
    return f'<path class="fail" d="M{x:.1f},{y - 6:.1f}L{x + 6:.1f},{y + 5:.1f}L{x - 6:.1f},{y + 5:.1f}Z"/>'   # error


def legend(series: list[dict]) -> str:
    items = "".join(f'<button type="button" class="lg" data-s="{escape(s["name"])}" style="--c:var(--series-{s["slot"] % PALETTE_SLOTS + 1})">'
                    f'<i></i>{escape(s["name"])}</button>' for s in series)
    return f'<div class="legend">{items}</div>'


MARK_KEY = ('<p class="muted key"><svg width="12" height="12" viewBox="-6 -6 12 12" aria-hidden="true"><circle r="4.5" class="k"/></svg> measured p50 '
            '<svg width="12" height="12" viewBox="-6 -6 12 12" aria-hidden="true"><path class="kf" d="M-5.5,-5.5L5.5,5.5M-5.5,5.5L5.5,-5.5"/></svg> timeout (plotted at the time limit) '
            '<svg width="12" height="12" viewBox="-6 -6 12 12" aria-hidden="true"><rect class="kf" x="-5" y="-5" width="10" height="10" rx="1"/></svg> oom '
            '<svg width="12" height="12" viewBox="-6 -6 12 12" aria-hidden="true"><path class="kf" d="M0,-6L6,5L-6,5Z"/></svg> error</p>')


def scale_curve(rows: list, tiers: dict, order: list[str]) -> str:
    names = queries_of(rows)
    prim = {t: {x.saved_query: x for x in primary_rows(rows, t)} for t in order}
    series = []
    for i, n in enumerate(names):
        pts = []
        for t in order:
            x = prim[t].get(n)
            if x is None:
                continue
            if x.status == "ok":
                pts.append({"x": scale_of(rows, tiers, t), "y": max(x.warm_ms_p50, 0.1), "kind": "ok", "text": fmt_ms(x.warm_ms_p50) + " p50"})
            else:
                pts.append({"x": scale_of(rows, tiers, t), "y": max(x.elapsed_ms or 0.1, 0.1), "kind": x.kind,
                            "text": f"{x.kind} after {fmt_ms(x.elapsed_ms)}"})
        series.append({"name": n, "slot": i, "points": pts})
    ticks = [(scale_of(rows, tiers, t), f"{t}\n{fmt_scale(rows, tiers, t)}") for t in order]
    svg = line_chart("scale", series, ticks, True, True, lambda v: f"{v:g} ms" if v < 1000 else f"{v / 1000:,g} s",
                     "p50 latency", guide=(INTERACTIVE_MS, "1 s: interactive"))
    return svg + legend(series) + MARK_KEY


def sweep_tiers(rows: list, order: list[str]) -> list[str]:
    return [t for t in order if len({x.memory_limit for x in rows if x.record == "query" and x.tier == t}) > 1]


def squeeze(rows: list, tiers: dict, order: list[str]) -> str:
    sw = sweep_tiers(rows, order)
    if not sw:
        return ("<p class=muted>No tier in this run has a memory-limit sweep yet. Tiers with a "
                "<code>memory_limit_sweep</code> in tiers.yml (m, l) will appear here once they have run.</p>")
    out = []
    for t in sw:
        q = [x for x in rows if x.record == "query" and x.tier == t]
        caps = sorted({x.memory_limit for x in q}, key=parse_byte_size, reverse=True)
        cell = {(x.saved_query, x.memory_limit): x for x in q}
        body = []
        for n in queries_of(q):
            cells = [f"<code>{escape(n)}</code>"]
            for c in caps:
                x = cell.get((n, c))
                if x is None:
                    cells.append(badge("pending", "not run"))
                    continue
                main = (f"<strong>{fmt_ms(x.warm_ms_p50)}</strong>" + ("" if x.oracle_match else " " + badge("MISMATCH"))
                        if x.status == "ok" else badge(x.kind, f"{x.kind} after {fmt_ms(x.elapsed_ms)}"))
                sub = f"RSS {fmt_bytes(x.peak_rss_bytes)} · spill {fmt_bytes(x.peak_spill_bytes)}" + (f" · {x.limiter}" if x.status == "ok" and x.limiter != "none" else "")
                cells.append(f'{main}<div class="sub">{escape(sub)}</div>')
            body.append(cells)
        out.append(f"<h3>{escape(t)} · {fmt_scale(rows, tiers, t)} · {escape(_box(rows, t))}</h3>"
                   + table(["saved query, p50 at each memory_limit"] + caps, body, "squeeze"))
    return "".join(out)


def concurrency_rows(rows: list, tiers: dict, order: list[str]) -> list[dict]:
    """Per (tier, N): total qps over the suite (each row carries its own query's share), worst p95, errors."""
    out = []
    for t in order:
        c = [x for x in rows if x.record == "concurrency" and x.tier == t]
        if not c:
            continue
        cap = max((x.memory_limit for x in c), key=parse_byte_size)
        for n in sorted({x.readers for x in c}):
            g = [x for x in c if x.readers == n and x.memory_limit == cap]
            ok = [x for x in g if x.status == "ok"]
            out.append({"tier": t, "n": n, "cap": cap, "qps": sum(x.qps for x in ok) if ok else None,
                        "p95": max((x.lat_ms_p95 for x in ok), default=None), "queries": len(g), "ok": len(ok),
                        "errors": sum(x.errors or 0 for x in ok), "rss": max((x.peak_rss_bytes or 0 for x in g), default=None),
                        "per_reader": ok[0].reader_memory_limit if ok else None})
    return out


def concurrency(rows: list, tiers: dict, order: list[str]) -> str:
    cr = concurrency_rows(rows, tiers, order)
    if not cr:
        return "<p class=muted>No tier ran the multi-reader phase.</p>"
    cts = sorted({r["tier"] for r in cr}, key=lambda t: scale_of(rows, tiers, t))
    ns = sorted({r["n"] for r in cr})
    ticks = [(n, f"{n}\nreader{'s' * (n != 1)}") for n in ns]

    def build(cid, key, fmt, title, ylog):
        series = [{"name": t, "slot": i, "points": [
            {"x": r["n"], "y": r[key], "kind": "ok" if r[key] is not None else "error",
             "text": fmt(r[key]) if r[key] is not None else "no query completed"} for r in cr if r["tier"] == t]}
            for i, t in enumerate(cts)]
        return line_chart(cid, series, ticks, False, ylog, fmt, title, h=260, W=400), series
    c1, s1 = build("conc-qps", "qps", lambda v: f"{v:.2f}/s" if v < 10 else f"{v:.0f}/s", "total qps", False)
    c2, _ = build("conc-p95", "p95", lambda v: f"{v:g} ms" if v < 1000 else f"{v / 1000:,g} s", "worst p95", True)
    tb = table(["tier", "#readers", "memory per reader", "#total qps", "#worst p95", "#errors", "#peak RSS (all readers)"],
               [[escape(r["tier"]), str(r["n"]), escape(str(r["per_reader"] or "–")), "–" if r["qps"] is None else f"{r['qps']:.2f}",
                 fmt_ms(r["p95"]), str(r["errors"]), fmt_bytes(r["rss"])] for r in cr])
    leg = legend(s1) if len(cts) > 1 else ""
    return (f'<div class="pair"><figure><figcaption>Total queries per second, suite summed</figcaption>{c1}</figure>'
            f'<figure><figcaption>Worst p95 latency across the suite (log scale)</figcaption>{c2}</figure></div>{leg}'
            f'<details><summary>Rows behind these charts</summary>{tb}</details>')


def predictions(rows: list, tiers: dict) -> str:
    body = []
    for t, tier in tiers.items():
        if not tier.enabled and not any(x.tier == t for x in rows):
            continue
        q = [x for x in rows if x.record == "query" and x.tier == t]
        for e in tier.expect:
            m = [x for x in q if x.saved_query == e.query and e.memory_limit in (None, x.memory_limit)]
            got = sorted({"ok" if x.status == "ok" else x.kind for x in m})
            verdict_ = "pending" if not m else "confirmed" if got == [e.outcome] else "FALSIFIED"
            body.append([escape(t), f"<code>{escape(e.query)}</code>", escape(e.memory_limit or "any cap"), escape(e.outcome),
                         escape(", ".join(got) or "not run"), badge(verdict_, "not run yet" if verdict_ == "pending" else None)])
    return table(["tier", "saved query", "cap", "expected", "observed", "verdict"], body)


def details(rows: list, tiers: dict, order: list[str]) -> str:
    body = []
    for t in order:
        x = next(x for x in rows if x.tier == t)
        sweep = sorted({r.memory_limit for r in rows if r.record == "query" and r.tier == t}, key=parse_byte_size, reverse=True)
        body.append([escape(t), fmt_scale(rows, tiers, t, long=True), f"<code>{escape(x.run_id)}</code>", f"<code class=nw>{escape(x.git_sha)}</code>",
                     escape(x.instance_type), str(x.threads), escape(" / ".join(sweep)), f"DuckDB {escape(x.duckdb_version)}, MetricFlow {escape(x.metricflow_version)}",
                     f"{x.dbt_build_s:.1f} s", fmt_bytes(x.warehouse_bytes)])
    return table(["tier", "scale", "run_id", "git sha", "instance", "#threads", "memory_limit", "versions", "#dbt build", "#warehouse file"], body)


def raw_rows(rows: list, tiers: dict) -> str:
    q = sorted((x for x in rows if x.record == "query"), key=lambda x: (x.saved_query, scale_of(rows, tiers, x.tier), -parse_byte_size(x.memory_limit)))
    body = [[f"<code>{escape(x.saved_query)}</code>", escape(x.tier), fmt_scale(rows, tiers, x.tier), escape(x.memory_limit), badge(cell_status(x)),
             fmt_ms(x.cold_ms), fmt_ms(x.warm_ms_p50), fmt_ms(x.warm_ms_p95), fmt_bytes(x.peak_rss_bytes),
             fmt_bytes(x.peak_spill_bytes), escape(x.limiter or "–")] for x in q]
    return table(["saved query", "tier", "scale", "memory_limit", "result", "#cold", "#p50", "#p95", "#peak RSS", "#spill", "limiter"], body)


# ---- page -----------------------------------------------------------------------------------------------------
LEGEND = [
    ("oracle match", "The semantic-layer SQL's result equals a hand-written oracle query's result (null-safe, numerics to 6 significant digits). The correctness claim."),
    ("refusal", "A question MetricFlow must reject because answering it would fan out and double count. <em>refused</em> is the pass; <em>ANSWERED</em> is the failure."),
    ("trap error", "|naive SQL − correct| ÷ |correct| on the first metric, from the hand-written naive query. “4,788×” means the naive answer is wrong by 4,788 times the right value."),
    ("cold / p50 / p95", "Cold: first run in a fresh process after dropping the page cache. p50 and p95: median and 95th percentile of the warm repeats. “Interactive” here means p50 at or under 1 s."),
    ("peak RSS, spill", "Highest resident memory of the process, and the most bytes DuckDB wrote to its temp directory, sampled every 100 ms."),
    ("limiter", "A guess at what bounded the query from numbers already measured: cpu, io, spill, single_thread, or none (too quick to say)."),
    ("status", "<em>ok</em>: answered. <em>oom</em>: out of memory (DuckDB or the kernel). <em>timeout</em>: hit the tier's time limit. <em>error</em>: any other failure. oom and timeout are findings, not harness faults."),
    ("readers, qps, p95", "N read-only processes each run the suite repeatedly with the memory cap split N ways. qps: completed queries per second, summed over the suite. p95: the worst per-query p95."),
]

CSS = """
:root{color-scheme:light;--bg:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--muted:#6b6a65;--grid:#e1e0d9;--axis:#c3c2b7;
--ring:rgba(11,11,11,.10);--good:#006300;--find:#8a5a00;--bad:#d03b3b;
--series-1:#2a78d6;--series-2:#eb6834;--series-3:#1baf7a;--series-4:#eda100;--series-5:#e87ba4;--series-6:#008300;--series-7:#6250d6;--series-8:#e34948}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){color-scheme:dark;--bg:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--muted:#a09f98;--grid:#2c2c2a;--axis:#383835;--ring:rgba(255,255,255,.10);--good:#0ca30c;--find:#fab219;--bad:#ec6a6a;
--series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;--series-4:#c98500;--series-5:#d55181;--series-6:#008300;--series-7:#9085e9;--series-8:#e66767}}
:root[data-theme=dark]{color-scheme:dark;--bg:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--muted:#a09f98;--grid:#2c2c2a;--axis:#383835;--ring:rgba(255,255,255,.10);--good:#0ca30c;--find:#fab219;--bad:#ec6a6a;
--series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;--series-4:#c98500;--series-5:#d55181;--series-6:#008300;--series-7:#9085e9;--series-8:#e66767}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:62rem;margin:0 auto;padding:1.5rem 16px 4rem}h1{font-size:1.5rem;margin:.2rem 0 .2rem}h2{font-size:1.15rem;margin:2.4rem 0 .6rem;padding-top:.8rem;border-top:1px solid var(--ring)}
h3{font-size:.95rem;margin:1.2rem 0 .4rem;color:var(--ink2)}p{margin:.4rem 0}.muted,.sub{color:var(--muted);font-size:.85rem}.lede{color:var(--ink2);margin-bottom:1rem}
code.nw{white-space:nowrap}code{font:.82rem ui-monospace,Menlo,monospace;overflow-wrap:anywhere}
.verdict{display:grid;gap:.6rem;margin:1rem 0}.verdict p{background:var(--surface);border:1px solid var(--ring);border-radius:8px;padding:.8rem 1rem;font-size:1.02rem}
.verdict .tag{display:block;font-size:.78rem;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;margin-bottom:.2rem}
dl{display:grid;grid-template-columns:max-content 1fr;gap:.35rem 1rem;margin:0}dt{font-weight:600}dd{margin:0;color:var(--ink2)}
.scroll{overflow-x:auto;background:var(--surface);border:1px solid var(--ring);border-radius:8px}
table{border-collapse:collapse;width:100%;font-size:.88rem}th,td{padding:.45rem .7rem;text-align:left;vertical-align:top;border-bottom:1px solid var(--grid)}
tr:last-child td{border-bottom:0}th{font-weight:600;color:var(--ink2);white-space:nowrap}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.b{display:inline-flex;gap:.35rem;align-items:baseline;white-space:nowrap}.ic{font-weight:700;width:1em;text-align:center}
.b.good .ic{color:var(--good)}.b.find .ic{color:var(--find)}.b.bad .ic{color:var(--bad)}.b.bad{font-weight:600}.b.none{color:var(--muted)}
figure{margin:0}figcaption{font-size:.85rem;color:var(--ink2);margin:.2rem 0}.pair{display:grid;grid-template-columns:1fr 1fr;gap:1rem}
@media (max-width:760px){.pair{grid-template-columns:1fr}}
.chartbox{position:relative;background:var(--surface);border:1px solid var(--ring);border-radius:8px;padding:6px}svg.chart{display:block;width:100%;height:auto;outline-offset:2px}
.chart .grid{stroke:var(--grid);stroke-width:1}.chart .axis{stroke:var(--axis);stroke-width:1}.chart .tick{fill:var(--muted);font-size:12px}.chart .tick.sub{font-size:11px}
.chart .guide{stroke:var(--ink2);stroke-width:1;opacity:.55}.chart .guide-l{fill:var(--ink2)}
.chart .ln{fill:none;stroke:var(--c);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}.chart .pt{fill:var(--c);stroke:var(--surface);stroke-width:2}
.chart .fail{fill:var(--surface);stroke:var(--c);stroke-width:2.2}.chart .xh{stroke:var(--ink2);stroke-width:1;opacity:.6}
.chart .ser{transition:opacity .12s}.chart.dim .ser:not(.on){opacity:.15}
.tip{position:absolute;z-index:2;pointer-events:none;background:var(--surface);border:1px solid var(--axis);border-radius:6px;padding:.4rem .6rem;font-size:.8rem;box-shadow:0 2px 8px rgba(0,0,0,.18);max-width:22rem}
.tip b{display:block;margin-bottom:.2rem;color:var(--ink2);font-weight:600}.tip div{display:flex;gap:.45rem;align-items:center;white-space:nowrap}
.tip i{width:14px;height:0;border-top:2px solid var(--c);flex:none}.tip strong{min-width:5.2rem;text-align:right;font-variant-numeric:tabular-nums}.tip span{color:var(--ink2)}
.legend{display:flex;flex-wrap:wrap;gap:.3rem .9rem;margin:.6rem 0 .2rem}.lg{all:unset;cursor:pointer;display:inline-flex;gap:.4rem;align-items:center;font-size:.82rem;color:var(--ink2);padding:2px 4px;border-radius:4px}
.lg:hover,.lg:focus-visible{background:var(--grid);color:var(--ink)}.lg i{width:16px;border-top:2px solid var(--c)}
.key svg{vertical-align:-2px;margin-left:.6rem}.key .k{fill:var(--ink2)}.key .kf{fill:none;stroke:var(--ink2);stroke-width:2}
details{margin-top:.8rem}summary{cursor:pointer;color:var(--ink2);font-size:.88rem}details[open] summary{margin-bottom:.5rem}
.squeeze td{min-width:9rem}.matrix td:first-child,.trap td:first-child{min-width:15rem}
"""

JS = """
(function(){
document.querySelectorAll('.chartbox').forEach(function(box){
  var svg=box.querySelector('svg.chart'),tip=box.querySelector('.tip'),xh=svg.querySelector('.xh');
  var data=JSON.parse(document.getElementById(box.dataset.chart+'-data').textContent),cur=-1;
  function show(i){
    var d=data[i];cur=i;xh.setAttribute('x1',d.px);xh.setAttribute('x2',d.px);xh.setAttribute('visibility','visible');
    tip.textContent='';var t=document.createElement('b');t.textContent=d.title;tip.appendChild(t);
    d.rows.forEach(function(r){var row=document.createElement('div'),k=document.createElement('i'),v=document.createElement('strong'),n=document.createElement('span');
      k.style.setProperty('--c','var(--series-'+r[1]+')');v.textContent=r[2];n.textContent=r[0];row.append(k,v,n);tip.appendChild(row);});
    tip.hidden=false;var vb=svg.viewBox.baseVal,k2=svg.clientWidth/vb.width,x=d.px*k2+svg.offsetLeft+10;
    if(x+tip.offsetWidth>box.clientWidth-4)x=d.px*k2+svg.offsetLeft-tip.offsetWidth-10;
    tip.style.left=Math.max(4,x)+'px';tip.style.top='12px';}
  function hide(){tip.hidden=true;xh.setAttribute('visibility','hidden');cur=-1;}
  svg.addEventListener('pointermove',function(e){var vb=svg.viewBox.baseVal,px=(e.clientX-svg.getBoundingClientRect().left)*vb.width/svg.clientWidth,b=0;
    data.forEach(function(d,i){if(Math.abs(d.px-px)<Math.abs(data[b].px-px))b=i;});if(b!==cur)show(b);});
  svg.addEventListener('pointerleave',hide);svg.addEventListener('blur',hide);
  svg.addEventListener('focus',function(){show(cur<0?0:cur)});
  svg.addEventListener('keydown',function(e){if(e.key==='ArrowRight')show(Math.min(data.length-1,cur+1));else if(e.key==='ArrowLeft')show(Math.max(0,cur-1));else if(e.key==='Escape')hide();else return;e.preventDefault();});
  box.parentNode.querySelectorAll('.lg').forEach(function(b){function on(f){svg.classList.toggle('dim',f);svg.querySelectorAll('.ser').forEach(function(g){g.classList.toggle('on',f&&g.dataset.s===b.dataset.s)});}
    b.addEventListener('pointerenter',function(){on(true)});b.addEventListener('pointerleave',function(){on(false)});b.addEventListener('focus',function(){on(true)});b.addEventListener('blur',function(){on(false)});});
});})();
"""


TITLES = {"tpcds": "TPC-DS", "taxi": "NYC taxi"}
X_NAME = {"tpcds": "TPC-DS scale factor", "taxi": "raw trip rows"}


def _sections(rows: list, tiers: dict, ds: str, prefix: bool) -> str:
    """One dataset's sections. With several datasets on the page, each title and id carries the dataset."""
    order = tiers_with_rows(rows, tiers)
    pending = [t for t, v in tiers.items() if v.enabled and t not in order]
    a, b = verdict(rows, tiers)
    leg = "".join(f"<dt>{escape(k)}</dt><dd>{v}</dd>" for k, v in LEGEND)
    pend = f"<p class=muted>Tiers not run yet, so absent below: {escape(', '.join(pending))}.</p>" if pending else ""
    sections = [
        ("verdict", "Verdict", f'<div class="verdict"><p><span class="tag">Claim 1 · correctness</span>{escape(a)}</p>'
                               f'<p><span class="tag">Claim 2 · where DuckDB stops being interactive</span>{escape(b)}</p></div>{pend}'),
        ("measure", "What we measure", f"<dl>{leg}</dl>"),
        ("correctness", "Correctness matrix",
         "<p class=muted>Each cell is the saved query at that tier, at the tier's largest memory cap.</p>" + matrix(rows, tiers, order)
         + "<h3>Refusals</h3>" + refusals(rows, tiers, order)
         + "<h3>Trap errors: how wrong naive SQL is</h3><p class=muted>Relative error of the hand-written naive query against the oracle. Only saved queries with a trap appear.</p>"
         + traps(rows, tiers, order)),
        ("scale", "Scale curve",
         f"<p class=muted>Warm p50 against {X_NAME[ds]}, log-log, at each tier's largest memory cap. Hover or use the arrow keys for every value at a tier.</p>"
         + scale_curve(rows, tiers, order)
         + f"<details><summary>Rows behind this chart</summary>{raw_rows(rows, tiers)}</details>"),
        ("squeeze", "Memory squeeze", squeeze(rows, tiers, order)),
        ("concurrency", "Concurrency", concurrency(rows, tiers, order)),
        ("predictions", "Predictions", "<p class=muted>Every <code>expect:</code> entry in tiers.yml against what the run observed.</p>" + predictions(rows, tiers)),
        ("details", "Run details", details(rows, tiers, order)),
    ]
    return "".join(f'<section id="{ds + "-" if prefix else ""}{i}"><h2>{TITLES[ds] + " · " if prefix else ""}{escape(t)}</h2>{c}</section>'
                   for i, t, c in sections)


def agent_eval(evals: list[dict]) -> str:
    """Raw SQL vs semantic layer, per dataset: passes per run, pooled, and per question pooled over runs."""
    out = ['<p class=muted>The same local model answers plain-English questions twice: once writing SQL against the marts, '
           'once through MetricFlow. An answer passes only when it equals the oracle; a refusal question passes only on '
           'an explicit refusal. Rescored runs use the current scorer. See DESIGN.md, Agent eval.</p>']
    arms = ("raw_sql", "semantic_layer")
    frac = lambda xs: f"{sum(r['correct'] for r in xs)}/{len(xs)}"   # noqa: E731
    for ds in dict.fromkeys(r["run_id"].split("-")[1] for r in evals):
        rs = [r for r in evals if r["run_id"].split("-")[1] == ds]
        runs = list(dict.fromkeys(r["run_id"] for r in rs))
        body = [[escape(run), *(frac([r for r in rs if r["run_id"] == run and r["arm"] == a]) for a in arms)] for run in runs]
        if len(runs) > 1:
            body.append(["<b>all runs</b>", *(f"<b>{frac([r for r in rs if r['arm'] == a])}</b>" for a in arms)])
        out.append(f"<h3>{escape(TITLES.get(ds, ds))}</h3>" + table(["run", "#raw SQL", "#semantic layer"], body))
        qs = list(dict.fromkeys(r["question"] for r in rs))
        out.append(table(["question", "#raw SQL", "#semantic layer"],
                         [[escape(q), *(frac([r for r in rs if r["question"] == q and r["arm"] == a]) for a in arms)] for q in qs],
                         caption=f"Per question, all {escape(TITLES.get(ds, ds))} runs"))
    return "".join(out)


def render(rows: list, tiers: dict, evals: list[dict] = ()) -> str:
    """The whole page. `rows` is record.read_latest output, already the latest run per tier."""
    if not rows:
        return "<!doctype html><meta charset=utf-8><title>Semantic layer PoC report</title><p>No results yet.</p>"
    present = [ds for ds in TITLES if any(x.dataset == ds for x in rows)]
    by_ds = {ds: ([x for x in rows if x.dataset == ds], {t: v for t, v in tiers.items() if v.dataset == ds}) for ds in present}
    body = "".join(_sections(r, t, ds, len(present) > 1) for ds, (r, t) in by_ds.items())
    if evals:
        body += f'<section id="agent-eval"><h2>Agent eval: raw SQL vs semantic layer</h2>{agent_eval(list(evals))}</section>'
    run_ids = ", ".join(next(x.run_id for x in r if x.tier == t) for r, ts in by_ds.values() for t in tiers_with_rows(r, ts))
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Semantic layer PoC report</title><style>{CSS}</style></head><body><main>'
            f'<h1>Semantic layer on DuckDB: proof of concept</h1>'
            f'<p class="lede">Latest run of each tier: {escape(run_ids)}.</p>'
            f'{body}</main><script>{JS}</script></body></html>')
