"""The quality report: the data quality history as one static HTML page (make dq-report).

    python scripts/quality_report.py                    from the lakehouse (gold.quality_runs, gold.quality_history)
    python scripts/quality_report.py --archive DIR      from the archive alone: a clone of the branch quality-history

It shows what the dashboard (dashboard/) shows, for every series and every scale benchmark: the headline numbers,
the same charts, each with its values in a table, and the runs with their commits. It adds what this run is, all of
its metrics and the traceability matrix.

The page is one file. It has no script, asks for nothing outside itself and needs no server: it opens from the disk.
It is written with Python's standard library, and DuckDB only reads the tables. The same data gives the same bytes:
the only times in it are those of the runs. The digest at the top is of the data, so a page made again from the
archive can be compared with this one.

scripts/quality_check.py reads the page back and compares it with gold and with the dashboard."""

import argparse
import hashlib
import json
import math
import re
import sys
from collections import defaultdict
from datetime import timezone
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestion"))
sys.path.insert(0, str(ROOT / "scripts"))

OUT = ROOT / "data" / "quality_report.html"
SNAPSHOT = ROOT / "data" / "quality_snapshot.json"
TRACEABILITY = ROOT / "data" / "traceability.json"
MODELS = ROOT / "dbt/models/marts/quality"
DEFAULT_SERIES = "ci · main · base"
DEFAULT_BENCHMARK = "ci · main"

AUDITS = [f"{server}:{stage}" for server in ("patient-access", "provider-access") for stage in ("initial", "incremental")]
METHODS = ["deterministic", "splink", "splink_reviewed"]
TOTAL = [""]
# Tab, then (title, area, metric, unit, dimensions, format). Dimensions: TOTAL is the one without a name, None is all the others.
CHARTS = [
    ("Load reliability", [
        ("Load success rate, all sources", "load", "load_success_rate_pct", "%", TOTAL, ".1f"),
        ("Failed load steps, all sources", "load", "load_failed_runs", "steps", TOTAL, ".0f"),
        ("Rows loaded into bronze", "load", "load_rows", "rows", TOTAL, ",.0f")]),
    ("CDC latency", [
        ("CDC p95 latency, slowest table", "cdc", "cdc_p95_latency_seconds", "seconds", TOTAL, ".2f"),
        ("CDC maximum latency", "cdc", "cdc_max_latency_seconds", "seconds", TOTAL, ".2f"),
        ("Rows differing from Postgres after CDC", "cdc", "reconcile_mismatched_rows", "rows", TOTAL, ",.0f"),
        ("Changes captured", "cdc", "cdc_changes", "changes", TOTAL, ",.0f")]),
    ("FHIR conformance", [
        ("API checks passed, per suite", "fhir", "api_checks_passed", "checks", ["patient-access", "provider-access", "security", "prior-auth"], ".0f"),
        ("HL7 validation errors, per implementation guide", "fhir", "validation_errors", "errors", None, ".0f"),
        ("HL7 validation warnings, per implementation guide", "fhir", "validation_warnings", "warnings", None, ",.0f"),
        ("SQL on FHIR tests passed", "fhir", "sof_tests_passed", "tests", ["shareable", "experimental"], ".0f"),
        ("ViewDefinition rows differing from their table", "fhir", "view_parity_mismatched_rows", "rows", TOTAL, ",.0f"),
        ("HAPI reference audit: invalid references and resources, per destination and stage", "fhir", "reference_audit_violations", "instances", AUDITS, ",.0f"),
        ("HAPI reference audit: references checked, per destination and stage", "fhir", "reference_audit_references", "references", AUDITS, ",.0f")]),
    ("Linkage quality", [
        ("PBM to legacy linkage: precision", "linkage", "match_precision", "precision", METHODS, ".4f"),
        ("PBM to legacy linkage: recall", "linkage", "match_recall", "recall", METHODS, ".4f"),
        ("PBM deduplication: precision", "linkage", "dedupe_precision", "precision", METHODS[1:], ".4f"),
        ("PBM deduplication: recall", "linkage", "dedupe_recall", "recall", METHODS[1:], ".4f")]),
    ("Data quality and tests", [
        ("Legacy issues detected, share of the population", "data_quality", "issue_rate_pct", "%", None, ".2f"),
        ("dbt tests by result", "tests", "dbt_tests", "tests", ["pass", "warn", "fail", "error"], ".0f")]),
    ("Performance", [
        ("CI run duration", "performance", "ci_run_minutes", "minutes", TOTAL, ".1f"),
        ("dbt build", "performance", "dbt_build_seconds", "seconds", TOTAL, ".0f"),
        ("Bulk export", "performance", "bulk_export_seconds", "seconds", ["patient-access", "payer-to-payer"], ".1f"),
        ("HAPI reference audit, per destination and stage", "performance", "reference_audit_seconds", "seconds", None, ".0f")]),
]
# The scale benchmarks: the latest run of each factor. The last field: a logarithmic axis.
SCALE_CHARTS = [
    ("Initial load: time per step", "scale", "step_seconds", "seconds", ["seed", "pbm", "cdc_initial_load", "pbm_load", "dbt_build"], ",.1f", False),
    ("Incremental refresh: time per step", "scale", "step_seconds", "seconds", ["change_batch", "cdc_incremental_sync", "dbt_incremental", "dbt_rebuild"], ",.1f", False),
    ("Peak memory of the pipeline's processes", "scale", "step_peak_rss_mb", "MB",
     ["cdc_initial_load", "pbm_load", "dbt_build", "dbt_incremental", "blocking_analysis", "cdc_reconcile"], ",.0f", False),
    ("Size on disk", "scale", "disk_mb", "MB", ["lakehouse_parquet", "lakehouse_catalog", "legacy_db", "legacy_wal", "pbm_feed"], ",.1f", False),
    ("Splink linkage: candidate pairs each blocking rule adds", "scale", "candidate_pairs", "pairs (log)",
     ["link:birth_date", "link:first_name_canonical+last_name", "link:last_name+zip_code", "link:first_name_canonical+zip_code"], ",.0f", True),
    ("Splink: candidate pairs and pairs kept (probability ≥ 0.01)", "scale", "pairs", "pairs (log)",
     ["link candidates", "link kept", "dedupe candidates", "dedupe kept"], ",.0f", True),
    ("PBM to legacy linkage: precision", "linkage", "match_precision", "precision", METHODS[:2], ".4f", False),
    ("PBM to legacy linkage: recall", "linkage", "match_recall", "recall", METHODS[:2], ".4f", False),
]
PAIRS = {"candidate_pairs": "candidates", "scored_pairs": "kept"}
RUN_COLUMNS = ["run_at", "commit", "branch", "metrics_from", "conclusion", "duration_seconds", "metrics", "areas", "legacy_members", "legacy_claims",
               "fhir_resources_published", "release", "ci_run_id", "run_key"]


# --- The data -------------------------------------------------------------------

def rows(con, sql: str) -> list[dict]:
    done = con.execute(sql)
    names = [d[0] for d in done.description]
    return [dict(zip(names, r)) for r in done.fetchall()]


def load(con) -> tuple[list[dict], list[dict]]:
    runs = rows(con, "select * from gold.quality_runs order by run_at, run_key")
    history = rows(con, "select run_key, area, metric, dimension, value, change from gold.quality_history order by run_at, run_key, area, metric, dimension")
    for r in runs:
        r["series"] = f"{r['source']} · {r['branch'] or '?'} · {r['scenario']}"
        r["benchmark"] = f"{r['source']} · {r['branch'] or '?'}"
        r["label"] = f"#{r['run_number']} {r['short_commit'] or '?'}"
        r["when"] = f"{r['run_at'].astimezone(timezone.utc):%Y-%m-%d %H:%M}"
    return runs, history


def from_records(records: list[dict]):
    """The two tables of gold, from snapshots and nothing else: dbt's own models, in a DuckDB in memory."""
    import duckdb
    import quality_history as qh
    con = duckdb.connect()
    con.execute("create schema bronze; create schema gold")
    con.execute("create table bronze._quality_runs (run_key varchar, run_at timestamptz, commit varchar, branch varchar, scenario varchar, source varchar, "
                "ci_run_id bigint, ci_event varchar, conclusion varchar, duration_seconds double, metrics_from varchar, release varchar, seeds varchar, "
                "rules_version varchar)")
    con.execute("create table bronze._quality_metrics (run_key varchar, area varchar, metric varchar, dimension varchar, value double)")
    fields = [d[0] for d in con.execute("select * from bronze._quality_runs").description]
    for r in records:
        con.execute(f"insert into bronze._quality_runs values ({', '.join('?' * len(fields))})",
                    [json.dumps(r[f]) if f == "seeds" and r.get(f) else r.get(f) for f in fields])
    qh.insert_metrics(con, records)
    for model in ("quality_runs", "quality_history"):
        sql = re.sub(r"\{\{ source\('ops', '(\w+)'\) \}\}", r"bronze._\1", (MODELS / f"{model}.sql").read_text())
        con.execute(f"create table gold.{model} as {re.sub(r'{{ ref\(.(\w+).\) }}', r'gold.\1', sql)}")
    return con


def digest(runs: list[dict], history: list[dict]) -> str:
    """Of the data, not of the page: every run and every value, in one order."""
    h = hashlib.sha256()
    for r in sorted(runs, key=lambda r: r["run_key"]):
        h.update(json.dumps([r["run_key"], r["when"], r["commit"], r["series"], r["metrics_from"], r["conclusion"], r["duration_seconds"]]).encode())
    for m in sorted(history, key=lambda m: (m["run_key"], m["area"], m["metric"], m["dimension"])):
        h.update(json.dumps([m["run_key"], m["area"], m["metric"], m["dimension"], m["value"]]).encode())
    return h.hexdigest()


class Data:
    def __init__(self, runs, history):
        self.runs, self.history = runs, history
        self.by_key = {r["run_key"]: r for r in runs}
        self.values = defaultdict(dict)       # run → (area, metric) → dimension → (value, change)
        for m in history:
            self.values[m["run_key"]].setdefault((m["area"], m["metric"]), {})[m["dimension"]] = (m["value"], m["change"])
        self.series = defaultdict(list)
        for r in sorted(runs, key=lambda r: r["run_number"]):
            self.series[r["series"]].append(r)
        for these in self.series.values():    # the duration is of the run, not one of its metrics
            before = None
            for r in these:
                minutes = None if r["duration_seconds"] is None else r["duration_seconds"] / 60
                if minutes is not None:
                    change = None if before is None else minutes - before
                    self.values[r["run_key"]][("performance", "ci_run_minutes")] = {"": (minutes, change)}
                    before = minutes
        self.benchmarks = defaultdict(dict)   # benchmark → scenario → its latest run
        for r in runs:
            if any(area == "scale" for area, _ in self.values[r["run_key"]]):
                self.benchmarks[r["benchmark"]][r["scenario"]] = r
                pairs = {f"{task} {PAIRS[m]}": self.values[r["run_key"]].get(("scale", m), {}).get(task)
                         for task in ("link", "dedupe") for m in PAIRS}
                self.values[r["run_key"]][("scale", "pairs")] = {k: v for k, v in pairs.items() if v}

    def of(self, run, area, metric) -> dict:
        return self.values[run["run_key"]].get((area, metric), {})

    def one(self, run, area, metric, dimension=""):
        return self.of(run, area, metric).get(dimension, (None, None))[0]

    def total(self, run, area, metric):
        found = [v for v, _ in self.of(run, area, metric).values() if v is not None]
        return sum(found) if found else None

    def factors(self, benchmark) -> list[dict]:
        return sorted(self.benchmarks[benchmark].values(), key=lambda r: self.one(r, "scale", "scale_factor") or 0)

    def points(self, runs, area, metric, dimensions, log=False) -> tuple[list[str], list[tuple]]:
        """What a chart shows: its dimensions, and (run, dimension, value, change) for each value."""
        found = [(r, d, v, c) for r in runs for d, (v, c) in sorted(self.of(r, area, metric).items())
                 if v is not None and (d != "" if dimensions is None else d in dimensions) and not (log and v <= 0)]
        present = {d for _, d, _, _ in found}
        return [d for d in (sorted(present) if dimensions is None else dimensions) if d in present], found


def headline(data: Data, run: dict) -> list[tuple]:
    passed, checks = data.total(run, "fhir", "api_checks_passed"), data.total(run, "fhir", "api_checks_total")
    failing = data.one(run, "tests", "dbt_tests", "fail")
    return [("API checks failed", None if passed is None else checks - passed, "{:.0f}", False),
            ("HL7 validation errors", data.total(run, "fhir", "validation_errors"), "{:.0f}", False),
            ("dbt tests failing", None if failing is None else failing + (data.one(run, "tests", "dbt_tests", "error") or 0), "{:.0f}", False),
            ("Load success rate", data.one(run, "load", "load_success_rate_pct"), "{:.1f}%", True),
            ("CDC p95 latency", data.one(run, "cdc", "cdc_p95_latency_seconds"), "{:.2f} s", False),
            ("Linkage recall (Splink, reviewed)", data.one(run, "linkage", "match_recall", "splink_reviewed"), "{:.4f}", True)]


# --- The page -------------------------------------------------------------------

STYLE = """
:root{color-scheme:light dark;--ink:#1f1f1d;--soft:#52514e;--faint:#75736c;--page:#f4f3f0;--card:#fcfcfb;--grid:#e7e6e2;--good:#1c6b3c;--bad:#a3271f;
--c0:#2a78d6;--c1:#eb6834;--c2:#1baf7a;--c3:#eda100;--c4:#e87ba4;--c5:#008300;--c6:#6250d6;--c7:#e34948}
@media (prefers-color-scheme:dark){:root{--ink:#eceae4;--soft:#c3c2b7;--faint:#98968c;--page:#111110;--card:#1a1a19;--grid:#3a3a38;--good:#5fc48a;--bad:#f08a83;
--c0:#3987e5;--c1:#d95926;--c2:#199e70;--c3:#c98500;--c4:#d55181;--c5:#0ca30c;--c6:#9085e9;--c7:#e66767}}
*{box-sizing:border-box}body{margin:0 auto;padding:28px 20px 60px;max-width:1240px;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,sans-serif}
h1{font-size:28px;line-height:1.2;margin:0 0 6px}h2{font-size:21px;margin:36px 0 8px}h3{font-size:16px;margin:26px 0 8px}h4{font-size:14px;margin:0 0 4px}
p{margin:6px 0;max-width:78ch}.soft{color:var(--soft)}a{color:inherit}
dl.facts{display:grid;grid-template-columns:max-content 1fr;gap:3px 18px;margin:14px 0}dl.facts dt{color:var(--soft)}dl.facts dd{margin:0;overflow-wrap:anywhere}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:12px;margin:12px 0}
.tile,.chart{background:var(--card);border:1px solid var(--grid);border-radius:8px;padding:12px 14px}.tile b{display:block;font-size:25px;font-weight:600}
.tile span{color:var(--soft);font-size:13px}.good{color:var(--good)!important}.bad{color:var(--bad)!important}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:12px}.chart{min-width:0}
svg{display:block;width:100%;height:auto}svg text{fill:var(--soft);font:11px system-ui,sans-serif}.g{stroke:var(--grid)}
.l{fill:none;stroke-width:2}.p{stroke:var(--card);stroke-width:1.5}.h{fill:transparent}
.legend{display:flex;flex-wrap:wrap;gap:2px 14px;margin:0;padding:0;list-style:none;font-size:12.5px;color:var(--soft)}.legend svg{display:inline-block;width:12px;height:12px;vertical-align:-1px;margin-right:5px}
details>summary{cursor:pointer}details.series{border-top:1px solid var(--grid);padding:10px 0}details.series>summary{font-weight:600}
.values{margin-top:6px;font-size:13px}.values>summary{color:var(--soft)}
.scroll{overflow:auto;max-height:420px}table{border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}
th,td{padding:4px 10px 4px 0;text-align:left;border-bottom:1px solid var(--grid);vertical-align:top;white-space:nowrap}th{color:var(--soft);font-weight:600}
td.n,th.n{text-align:right}td.w{white-space:normal;min-width:22ch}
@media print{body{max-width:none;background:none}.scroll{max-height:none;overflow:visible}.chart,.tile{break-inside:avoid}}
"""
SHAPES = ["M-4 0A4 4 0 1 0 4 0A4 4 0 1 0-4 0Z", "M-3.6-3.6H3.6V3.6H-3.6Z", "M0-4.8L4.6 3.6H-4.6Z", "M0-5L5 0L0 5L-5 0Z"]
W, H, LEFT, RIGHT, TOP, BOTTOM = 560, 250, 58, 14, 10, 62


def shown(value, fmt: str) -> str:
    return "—" if value is None else format(value, fmt)


def number(value) -> str:
    """A value as it is, for whoever reads the page with a program."""
    return "" if value is None else repr(float(value))


def plain(value) -> str:
    if value is None:
        return "—"
    return f"{value:,.4f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)


def when(value) -> str:
    return f"{value.astimezone(timezone.utc):%Y-%m-%d %H:%M}"


def ticks(low: float, high: float, log: bool) -> list[float]:
    if log:
        return [10.0 ** e for e in range(math.floor(math.log10(low)), math.ceil(math.log10(high)) + 1)] if high > low else [low / 10, low, low * 10]
    if high == low:
        low, high = min(0.0, low), max(1.0, high) if high >= 0 else 0.0
    elif low > 0 and low < 0.6 * high:
        low = 0.0
    raw = (high - low) / 4
    step = 10.0 ** math.floor(math.log10(raw))
    step *= next(m for m in (1, 2, 5, 10) if raw <= m * step * 1.0000001)
    first, last = math.floor(low / step + 1e-9), math.ceil(high / step - 1e-9)
    return [i * step for i in range(first, last + 1)]


def tick_label(value: float, step: float) -> str:
    if abs(value) >= 1e6:
        return f"{value / 1e6:,.10g}M"
    decimals = max(0, -math.floor(math.log10(step) + 1e-9)) if step else 0
    return f"{value:,.{decimals}f}"


def svg(names: list[str], points: list[tuple], runs: list[dict], label: str, title: str, unit: str, fmt: str, log: bool) -> str:
    present = {p[0]["run_key"] for p in points}
    order = [r for r in runs if r["run_key"] in present]
    values = [p[2] for p in points]
    marks = ticks(min(values), max(values), log)
    scale = math.log10 if log else float
    low, high = scale(marks[0]), scale(marks[-1])
    x = {r["run_key"]: LEFT + (W - LEFT - RIGHT) * ((i + 0.5) / len(order)) for i, r in enumerate(order)}

    def y(value):
        return TOP + (H - TOP - BOTTOM) * (1 - (scale(value) - low) / (high - low))
    out = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{escape(f"{title}, {unit}")}">']
    step = marks[1] - marks[0]
    for m in marks:
        out.append(f'<path class="g" d="M{LEFT} {y(m):.1f}H{W - RIGHT}"/><text x="{LEFT - 6}" y="{y(m) + 4:.1f}" text-anchor="end">'
                   f'{tick_label(m, m if log else step)}</text>')
    every = math.ceil(len(order) / 16)
    for i, r in enumerate(order):
        if (len(order) - 1 - i) % every == 0:     # always the latest
            at = x[r["run_key"]]
            text = escape(str(r[label]))
            out.append(f'<text x="{at:.1f}" y="{H - BOTTOM + 16}" text-anchor="middle">{text}</text>' if label == "scenario" else
                       f'<text transform="translate({at + 4:.1f} {H - BOTTOM + 14}) rotate(-40)" text-anchor="end">{text}</text>')
    hits = []
    for i, name in enumerate(names):
        line = [(x[r["run_key"]], y(v), r, v) for r, d, v, _ in points if d == name]
        color = f"var(--c{i % 8})"
        if len(line) > 1:
            out.append(f'<path class="l" stroke="{color}" d="M' + "L".join(f"{a:.1f} {b:.1f}" for a, b, _, _ in line) + '"/>')
        shape = SHAPES[(i + i // 8) % 4]
        for a, b, r, v in line:
            out.append(f'<path class="p" fill="{color}" transform="translate({a:.1f} {b:.1f})" d="{shape}"/>')
            hits.append(f'<circle class="h" cx="{a:.1f}" cy="{b:.1f}" r="9"><title>{escape(str(r[label]))}{escape(f" · {name}") if name else ""}: '
                        f'{shown(v, fmt)} {escape(unit)}</title></circle>')
    return "".join([*out, *hits, "</svg>"])


def chart(data, runs, label, title, area, metric, unit, dimensions, fmt, log=False) -> str:
    names, points = data.points(runs, area, metric, dimensions, log)
    head = f'<section class="chart" data-title="{escape(title)}" data-area="{area}" data-metric="{metric}"><h4>{escape(title)}</h4>'
    if not points:
        return head + '<p class="soft">No values: only runs that took their own snapshot have it, not those rebuilt from their CI reports.</p></section>'
    legend = ""
    if len(names) > 1:
        legend = '<ul class="legend">' + "".join(
            f'<li><svg viewBox="-6 -6 12 12" aria-hidden="true"><path fill="var(--c{i % 8})" d="{SHAPES[(i + i // 8) % 4]}"/></svg>{escape(n)}</li>'
            for i, n in enumerate(names)) + "</ul>"
    first = "Scale" if label == "scenario" else "Run"
    body = "".join(f'<tr data-run="{escape(r["run_key"])}" data-of="{escape(d)}"><td>{escape(str(r[label]))}<td>{r["when"]}<td>{escape(d) or "all"}'
                   f'<td class="n"><data value="{number(v)}">{shown(v, fmt)}</data><td class="n">{shown(c, "+" + fmt)}' for r, d, v, c in reversed(points))
    return (f'{head}{legend}{svg(names, points, runs, label, title, unit, fmt, log)}<details class="values"><summary>Values ({len(points)})</summary><div class="scroll"><table>'
            f'<thead><tr><th>{first}<th>When (UTC)<th>Of<th class="n">{escape(unit)}<th class="n">Change</thead><tbody>{body}</tbody></table></div></details></section>')


def tiles(data, run, before) -> str:
    out = ['<div class="tiles">']
    earlier = {n: v for n, v, _, _ in headline(data, before)} if before else {}
    for name, value, fmt, more_is_better in headline(data, run):
        note = '<span>not in this run\'s metrics</span>' if value is None else ""
        if value is not None and earlier.get(name) is not None and (delta := value - earlier[name]):
            good = (delta > 0) == more_is_better
            note = (f'<span class="{"good" if good else "bad"}">{"▲" if delta > 0 else "▼"} {fmt.format(abs(delta)).replace("%", " pts")} '
                    f'{"better" if good else "worse"} than the run before</span>')
        out.append(f'<div class="tile" data-kpi="{escape(name)}"><span>{escape(name)}</span><b>{"—" if value is None else fmt.format(value)}</b>{note}</div>')
    return "".join(out) + "</div>"


def table(head: list[str], lines: list[list], wide=(), name="") -> str:
    body = "".join("<tr>" + "".join(
        f'<td{" class=n" if isinstance(v, (int, float)) else " class=w" if i in wide else ""}>{escape(plain(v))}' for i, v in enumerate(line)) for line in lines)
    return (f'<div class="scroll"><table{f" data-table={chr(34)}{name}{chr(34)}" if name else ""}><thead><tr>{"".join(f"<th>{escape(h)}" for h in head)}</thead>'
            f'<tbody>{body}</tbody></table></div>')


def series_section(data, name, runs, first) -> str:
    latest, before = runs[-1], runs[-2] if len(runs) > 1 else None
    origin = f" · GitHub run {latest['ci_run_id']}" if latest["ci_run_id"] else ""
    out = [f'<details class="series" data-series="{escape(name)}"{" open" if first else ""}><summary>{escape(name)} <span class="soft">({len(runs)} '
           f'run{"s" if len(runs) > 1 else ""}, latest {latest["when"]} UTC)</span></summary>',
           f'<h3>Latest run: {escape(latest["label"])}</h3><p class="soft">{latest["when"]} UTC · from its {escape(latest["metrics_from"])} · {latest["metrics"]} metrics{origin}</p>',
           tiles(data, latest, before)]
    for tab, charts in CHARTS:
        out.append(f'<h3>{escape(tab)}</h3><div class="charts">{"".join(chart(data, runs, "label", *c) for c in charts)}</div>')
    lines = [[r["label"]] + [when(r[c]) if c == "run_at" else r[c] for c in RUN_COLUMNS] for r in reversed(runs)]
    out.append(f'<h3>Runs</h3>{table(["run", *RUN_COLUMNS], lines, name="runs")}</details>')
    return "".join(out)


def benchmark_section(data, name, first) -> str:
    runs = data.factors(name)

    def peak(r):
        found = [v for v, _ in data.of(r, "scale", "step_peak_rss_mb").values() if v is not None]
        return max(found) if found else None
    lines = [[r["scenario"], data.one(r, "volume", "legacy_members"), data.one(r, "volume", "legacy_claims"), data.one(r, "volume", "pbm_members"),
              (data.one(r, "scale", "total_seconds") or 0) / 60, peak(r), data.one(r, "scale", "disk_mb", "lakehouse_parquet"),
              data.one(r, "scale", "candidate_pairs", "link"), data.one(r, "linkage", "match_precision", "splink"),
              data.one(r, "linkage", "match_recall", "splink"), data.one(r, "cdc", "reconcile_mismatched_rows"), r["commit"], r["run_key"]] for r in runs]
    head = ["scale", "legacy members", "legacy claims", "PBM cardholders", "pipeline minutes", "peak process memory (MB)", "Parquet (MB)",
            "linkage candidate pairs", "Splink precision", "Splink recall", "rows differing after CDC", "commit", "run"]
    return (f'<details class="series" data-benchmark="{escape(name)}"{" open" if first else ""}><summary>{escape(name)} <span class="soft">('
            f'{", ".join(escape(r["scenario"]) for r in runs)})</span></summary>{table(head, lines, name="scale")}'
            f'<div class="charts">{"".join(chart(data, runs, "scenario", *c) for c in SCALE_CHARTS)}</div></details>')


def this_run(data, run) -> str:
    lines = "".join(f'<tr data-metric="{escape(json.dumps([m["area"], m["metric"], m["dimension"]]))}"><td>{escape(m["area"])}<td>{escape(m["metric"])}<td>{escape(m["dimension"]) or "all"}'
                    f'<td class="n"><data value="{number(m["value"])}">{plain(m["value"])}</data><td class="n">{plain(m["change"])}'
                    for m in sorted((m for m in data.history if m["run_key"] == run["run_key"]), key=lambda m: (m["area"], m["metric"], m["dimension"])))
    return (f'<details class="values" data-run-metrics="{escape(run["run_key"])}"><summary>All {run["metrics"]} metrics of this run</summary><div class="scroll"><table><thead><tr><th>Area<th>Metric<th>Of'
            f'<th class="n">Value<th class="n">Change</thead><tbody>{lines}</tbody></table></div></details>')


def traceability_section(report: dict | None) -> str:
    if not report:
        return '<p class="soft">Not made in this run (make traceability).</p>'
    counts = ", ".join(f"{n} {escape(k)}" for k, n in sorted(report["counts"].items()))
    lines = [[r["id"], f"{r['guide']} {r['version']}", r["requirement"], r["component"], r["result"], r["limitation"] or "none"] for r in report["requirements"]]
    return (f'<p>Each requirement the project implements, with the check that covers it: {counts}.</p><details class="values"><summary>All '
            f'{len(lines)} requirements</summary>{table(["id", "guide", "requirement", "component", "result", "limit"], lines, (2, 5), "traceability")}</details>')


def render(runs: list[dict], history: list[dict], run_key: str | None = None, traceability: dict | None = None, packages: str = "") -> str:
    if not runs:
        raise SystemExit("No runs yet: run make dq-snapshot dq-history first.")
    data = Data(runs, history)
    if run_key and run_key not in data.by_key:
        raise SystemExit(f"{run_key} is not in the history: run make dq-history first.")
    names = sorted(data.series, key=lambda s: (s != DEFAULT_SERIES, s))
    benchmarks = sorted(data.benchmarks, key=lambda b: (b != DEFAULT_BENCHMARK, b))
    run = data.by_key[run_key] if run_key else data.series[names[0]][-1]
    these = data.series[run["series"]]
    before = these[these.index(run) - 1] if these.index(run) else None
    facts = [("Run", run["run_key"]), ("Commit", run["commit"] or "not recorded"), ("Version", run["release"] or "none: this commit is not a release"),
             ("Series", run["series"]), ("When", f"{run['when']} UTC"), ("Origin of its values", f"its {run['metrics_from']}"),
             ("Rules (dbt project)", run["rules_version"] or "not recorded"), ("Packages (requirements.lock)", packages or "not recorded"),
             ("Data of this page", f"sha256:{digest(runs, history)}"), ("History", f"{len(runs)} runs, {len(names)} series, {len(history):,} values")]
    policy = "default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; form-action 'none'; base-uri 'none'"
    return "".join([
        f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{policy}">',
        '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">',
        f"<title>Quality report, {escape(run['label'])}</title><style>{STYLE}</style></head><body>",
        "<h1>Quality report</h1><p>Load reliability, CDC latency, FHIR conformance, linkage quality and scale, run by run. All of the data is synthetic.</p>",
        f'<dl class="facts" data-run="{escape(run["run_key"])}">', "".join(f"<dt>{escape(k)}<dd>{escape(str(v))}" for k, v in facts), "</dl>",
        '<p class="soft">This page is one file: it has no script and asks for nothing outside itself. It reports results and approves nothing. The FHIR servers (HAPI) and the '
        "Streamlit dashboard are experimental and are not approved components.</p>",
        "<h2>This run</h2>", tiles(data, run, before), this_run(data, run),
        "<h2>Traceability</h2>", traceability_section(traceability),
        "<h2>History</h2><p>A series is a source, a branch and a scenario. The runs that were rebuilt from their CI reports have no values of the lakehouse "
        "(load, CDC latency, linkage).</p>", *(series_section(data, n, data.series[n], i == 0) for i, n in enumerate(names)),
        "<h2>Scale benchmarks</h2><p>The latest run of each factor. Synthea and the FHIR APIs stay at the base volume; the linkage is the model's own decisions.</p>",
        *(benchmark_section(data, b, i == 0) for i, b in enumerate(benchmarks)),
        *(["<p>No scale benchmark in the history.</p>"] if not benchmarks else []), "</body></html>\n"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--archive", type=Path, help="a clone of the branch quality-history: the page is of its runs, and needs no lakehouse")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    run_key = traceability = None
    packages = f"sha256:{hashlib.sha256((ROOT / 'requirements.lock').read_bytes()).hexdigest()}"
    if args.archive:
        import quality_archive
        con = from_records(quality_archive.records(args.archive))
        packages = ""     # of the runs' own commits, not of this one
    else:
        import lakehouse
        con = lakehouse.connect(read_only=True)
        run_key = json.loads(SNAPSHOT.read_text())["run_key"] if SNAPSHOT.is_file() else None
        traceability = json.loads(TRACEABILITY.read_text()) if TRACEABILITY.is_file() else None
    try:
        runs, history = load(con)
    finally:
        con.close()
    page = render(runs, history, run_key, traceability, packages).encode()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(page)
    print(f"{args.out}: {len(runs)} runs, {len(history)} values, {len(page) / 1e6:.1f} MB, sha256 {hashlib.sha256(page).hexdigest()}")


if __name__ == "__main__":
    main()
