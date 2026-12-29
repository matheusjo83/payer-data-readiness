"""Check the data quality history (make dq-check), after dq-snapshot, dq-history,
dq-report and dashboard-up. Every expected value is computed again from its source, not
taken from scripts/quality_history.py:

  snapshot   data/quality_snapshot.json has the run's fields and every area, and
             its metrics equal their sources: the API check and validator
             reports, the dbt results, the CDC reconciliation, the gold marts
             (linkage, data quality issues), the CDC changes in bronze, and the
             row counts;
  history    bronze._quality_runs has every snapshot collected and every
             finished CI run of main that GitHub lists (when a token is at
             hand); a run rebuilt from its reports has no lakehouse metric, and
             its values equal its reports artifact, downloaded again here (the
             archive's copy for a run re-run after it was archived); this
             run is there with all its metrics;
  archive    the archive branch (scripts/quality_archive.py) verifies; every
             archived snapshot is collected as archived; every finished run of
             main and of the scale benchmark is archived (finished before the
             latest sweep, or 26 hours ago), so the history can be rebuilt from
             it alone; the newest and oldest archived runs whose artifacts GitHub
             still has equal their artifacts, downloaded again. A re-run of a run
             the archive already holds (an earlier attempt finished and was
             archived, never changed after) is left out of the comparisons: this
             attempt's snapshot replaces the archived one in this run's history,
             and GitHub serves this attempt's artifacts. Before the archive's
             workflow is on main, there is no branch to check;
  gold       gold.quality_history has every metric once, and the previous value
             of a metric is the one the previous run of its series had;
  report     the static page (scripts/quality_report.py), read back from its HTML:
             it has no script and names nothing outside itself; it says which run,
             commit and rules it is of; every series and benchmark is there; every
             value it shows is gold's and none of a chart is missing; the headline
             numbers and all the metrics of this run equal gold and the snapshot;
             the same data gives the same bytes;
  dashboard  the container answers its health check, and the app, run headless
             in it (Streamlit AppTest), shows no error, and the headline numbers
             of the latest run of main and of this run's series equal gold; and
             each chart of those two series has the values that the report shows.

Writes data/quality_check.json.
"""

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestion"))
sys.path.insert(0, str(ROOT / "scripts"))

import lakehouse  # noqa: E402
import quality_archive as qa  # noqa: E402  (the archive's layout and its verification)
import quality_history as qh  # noqa: E402  (only for the GitHub client and paths)
import quality_report as qr  # noqa: E402  (its path, and the page made again)

DATA = ROOT / "data"
ARCHIVE_WORKFLOW = ".github/workflows/quality-history.yml"
REPORT = DATA / "quality_check.json"
CONTAINER = "payer-quality-dashboard"
DASHBOARD = "http://localhost:8501"
AREAS = {"load", "cdc", "fhir", "linkage", "data_quality", "tests", "performance", "volume"}
LAKEHOUSE_AREAS = {"load", "linkage", "data_quality"}
LEGACY_TABLES = ["pln", "mbr_mstr", "elig_span", "prv", "clm_hdr", "clm_ln", "pa_req", "pa_doc", "mbr_cnsnt",
                 "mbr_p2p_rvk"]


class Checks:
    def __init__(self):
        self.results, self.failed = [], []
        self.group = ""

    def check(self, name, expected, actual, passed=None):
        ok = expected == actual if passed is None else bool(passed)
        r = {"group": self.group, "check": name, "expected": expected, "actual": actual, "passed": ok}
        self.results.append(r)
        if not ok:
            self.failed.append(r)
        return ok


def load(path):
    f = DATA / path
    return json.loads(f.read_text()) if f.is_file() else None


def values(metrics):
    return {(m["area"], m["metric"], m["dimension"]): m["value"] for m in metrics}


def close(a, b):
    return a is not None and b is not None and abs(a - b) < 1e-6


def check_snapshot(checks, con, snap):
    checks.group = "snapshot"
    v = values(snap["metrics"])
    checks.check("run fields", [], [k for k in ("run_key", "run_at", "commit", "branch", "scenario", "source")
                                    if not snap.get(k)])
    checks.check("every area", sorted(AREAS), sorted({m["area"] for m in snap["metrics"]}))
    checks.check("one value per area, metric and dimension", len(snap["metrics"]), len(v))

    for path, suite in qh.API_CHECKS.items():
        report = load(Path(path).name)
        if report:
            checks.check(f"API checks passed, {suite}", float(report["passed"]),
                         v.get(("fhir", "api_checks_passed", suite)))
    summary = load("fhir_validation_carin-bb/summary.json")
    if summary:
        errors = sum(r["errors"] for r in summary["by_resource"].values())
        checks.check("validation errors, CARIN Blue Button", float(errors), v.get(("fhir", "validation_errors", "carin-bb")))
    for server in ("patient-access", "provider-access"):
        for stage in ("initial", "incremental"):
            report = load(f"fhir_reference_audit/{stage}/fhir_reference_audit_{server}.json")
            if not report:
                continue
            dim = f"{server}:{stage}"
            checks.check(f"reference audit passed, {dim}", float(report["status"] == "passed"),
                         v.get(("fhir", "reference_audit_passed", dim)))
            coverage = (report.get("integrity") or {}).get("coverage") or []
            if coverage:
                references = sum(r["instances"] for r in coverage if r["kind"] == "reference")
                checks.check(f"reference audit references, {dim}", float(references),
                             v.get(("fhir", "reference_audit_references", dim)))
    results = load("dbt_run_results.json")
    if not checks.check("dbt results kept (data/dbt_run_results.json)", True, results is not None):
        results = {"results": []}
    passing = sum(1 for r in results["results"] if r["unique_id"].startswith("test.") and r["status"] == "pass")
    checks.check("dbt tests passing", float(passing), v.get(("tests", "dbt_tests", "pass")))
    reconcile = load("cdc_reconcile.json")
    if reconcile:
        mismatched = sum(t["only_in_source"] + t["only_in_lakehouse"] for t in reconcile)
        checks.check("rows differing from Postgres", float(mismatched), v.get(("cdc", "reconcile_mismatched_rows", "")))

    for method, precision, recall in con.execute(
            "select method, precision, recall from gold.identity_match_quality where scope = 'all'").fetchall():
        checks.check(f"linkage precision and recall, {method}", [precision, recall],
                     [v.get(("linkage", "match_precision", method)), v.get(("linkage", "match_recall", method))])
    for task, level, method, precision, recall, f1 in con.execute(
            "select task, level, method, precision, recall, f1 from gold.identity_eval_metrics "
            "where scope = 'all'").fetchall():
        checks.check(f"identity evaluation {task} {level}, {method}", [precision, recall, f1],
                     [v.get(("linkage", f"eval_{task}_{level}_{k}", method)) for k in ("precision", "recall", "f1")])
    for name, count in con.execute("select check_name, issue_count from gold.dq_issue_summary").fetchall():
        checks.check(f"data quality issues, {name}", float(count), v.get(("data_quality", "issue_count", name)))

    # The CDC changes in bronze now: the snapshot must have read marts rebuilt
    # after the last sync, not the ones the full dbt build left.
    changes = sum(con.execute(f"select count(*) from bronze.legacy_{t}_changes where _op <> 'S'").fetchall()[0][0]
                  for t in LEGACY_TABLES)
    checks.check("CDC changes equal bronze now", float(changes), v.get(("cdc", "cdc_changes", "")))
    checks.check("CDC latency recorded", True, v.get(("cdc", "cdc_p95_latency_seconds", "")) is not None)
    members = con.execute("select count(*) from silver.stg_legacy__members").fetchall()[0][0]
    checks.check("volume: legacy members", float(members), v.get(("volume", "legacy_members", "")))
    loads = con.execute("select count(*), count(*) filter (where status = 'success') from bronze._load_log").fetchall()[0]
    checks.check("load steps", [float(loads[0]), round(100.0 * loads[1] / loads[0], 1)],
                 [v.get(("load", "load_runs", "")), v.get(("load", "load_success_rate_pct", ""))])


def check_history(checks, con, snap):
    checks.group = "history"
    runs = {r[0]: r for r in con.execute(
        "select run_key, source, metrics_from, ci_run_id, commit from bronze._quality_runs").fetchall()}
    files = {r["run_key"] for r in qh.snapshot_files()} | {snap["run_key"]}
    checks.check("every snapshot collected", sorted(files), sorted(runs))

    count = dict(con.execute("select run_key, count(*) from bronze._quality_metrics group by run_key").fetchall())
    checks.check("this run, from its snapshot, with all its metrics", ["snapshot", len(snap["metrics"])],
                 [runs.get(snap["run_key"], [None] * 3)[2], count.get(snap["run_key"])])

    repo, tok = qh.repository(), qh.token()
    if not (repo and tok):
        checks.check("GitHub token (CI runs of main not checked)", True, False)
        return
    gh = qh.GitHub(repo, tok)
    # Only the runs finished before the collection listed them: one that finishes in
    # between (another run of main ending during this one) is in the next collection.
    listed_at = datetime.fromisoformat(qh.LISTED_AT.read_text().strip()) if qh.LISTED_AT.is_file() else None
    expected = sorted(f"ci-{r['id']}" for r in gh.main_runs()
                      if listed_at is None or datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00")) < listed_at)
    checks.check("every finished CI run of main", [], [k for k in expected if k not in runs])

    rebuilt = [k for k, r in runs.items() if r[2] == "reports"]
    checks.check("runs from before the snapshot rebuilt from their reports", True, len(rebuilt) > 0)
    areas = defaultdict(set)
    for key, area in con.execute("select distinct run_key, area from bronze._quality_metrics").fetchall():
        areas[key].add(area)
    checks.check("rebuilt runs have no lakehouse metric", [],
                 [k for k in rebuilt if areas[k] & LAKEHOUSE_AREAS])

    # The oldest and the latest rebuilt runs against their reports artifacts,
    # downloaded again (the oldest validated base FHIR, with warnings).
    if not rebuilt:
        return
    by_id = sorted(rebuilt, key=lambda k: runs[k][3])
    for key in dict.fromkeys([by_id[0], by_id[-1]]):
        check_rebuilt(checks, con, gh, key, runs[key][3])


def reports_zip(gh, run_id):
    """A run's reports artifact: from GitHub while it keeps it, then the archive's
    copy. A run re-run after it was archived is collected from the archive, the
    earlier attempt, while GitHub serves the later attempt's: the archive's copy."""
    archived_at = archived_attempt(qa.ARCHIVE_DIR, f"ci-{run_id}")
    if archived_at is not None and gh.json(f"actions/runs/{run_id}").get("run_attempt") != archived_at:
        return (qa.ARCHIVE_DIR / "ci" / str(run_id) / "reports.zip").read_bytes()
    live = [a for a in gh.json(f"actions/runs/{run_id}/artifacts")["artifacts"]
            if a["name"] == "reports" and not a["expired"]]
    if live:
        return gh.download(live[0]["id"])
    return (qa.ARCHIVE_DIR / "ci" / str(run_id) / "reports.zip").read_bytes()


def check_rebuilt(checks, con, gh, key, run_id):
    z = zipfile.ZipFile(io.BytesIO(reports_zip(gh, run_id)))
    names = set(z.namelist())
    stored = {(m, d): val for m, d, val in con.execute(
        "select metric, dimension, value from bronze._quality_metrics where run_key = ?", [key]).fetchall()}
    expected, actual = {}, {}
    for path, suite in qh.API_CHECKS.items():
        if path in names:
            expected[f"checks {suite}"] = float(json.loads(z.read(path))["passed"])
            actual[f"checks {suite}"] = stored.get(("api_checks_passed", suite))
    for path, ig in qh.VALIDATIONS.items():
        if path in names:
            rows = json.loads(z.read(path))["by_resource"].values()
            for k in ("validated", "errors", "warnings"):
                expected[f"{k} {ig}"] = float(sum(r[k] for r in rows))
                actual[f"{k} {ig}"] = stored.get((f"validation_{k}", ig))
    results = next((json.loads(z.read(p)) for p in ("data/dbt_run_results.json", "dbt/target/run_results.json")
                    if p in names), None)
    if results and not results.get("args", {}).get("select"):
        expected["dbt tests passing"] = float(sum(1 for r in results["results"]
                                                  if r["unique_id"].startswith("test.") and r["status"] == "pass"))
        actual["dbt tests passing"] = stored.get(("dbt_tests", "pass"))
    checks.check(f"{key} equal to its reports artifact", expected, actual, passed=expected and expected == actual)


def archive_workflow_on_main(gh):
    """Whether the archive's workflow is on main: until it is, nothing can have
    written the branch (a pull request's CI runs before the merge)."""
    try:
        gh.json(f"contents/{ARCHIVE_WORKFLOW}?ref=main")
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def archive_dir(run_key):
    """The archive directory a collected CI run comes from: ci-<id> is a run of
    main, ci-<id>-<factor> one factor of a scale benchmark run."""
    m = re.fullmatch(r"ci-(\d+)(-.+)?", run_key)
    return None if m is None else f"{'scale' if m.group(2) else 'ci'}/{m.group(1)}"


def archived_attempt(clone, run_key):
    """The attempt of a CI run of main the archive holds (None: not archived)."""
    d = archive_dir(run_key)
    f = clone / d / qa.RUN_FILE if d and d.startswith("ci/") else None
    return json.loads(f.read_text())["run"].get("run_attempt") if f and f.is_file() else None


def check_archive(checks, con, snap):
    checks.group = "archive"
    clone = qa.ARCHIVE_DIR
    repo, tok = qh.repository(), qh.token()
    gh = qh.GitHub(repo, tok) if repo and tok else None
    if not (clone / ".git").is_dir():
        if gh is not None and not archive_workflow_on_main(gh):
            checks.check(f"no archive yet ({ARCHIVE_WORKFLOW} is not on main)", True, True)
        else:
            checks.check(f"the {qa.BRANCH} branch cloned into data/quality_history/archive", True, False)
        return

    problems = qa.verify(clone)
    checks.check("the archive verifies: sums, GitHub digests, snapshots rebuilt from the zips, "
                 "commits that only add one run each", [], problems[:20])
    archived = {r["run_key"]: r for r in qa.records(clone)}
    # This run re-runs one the archive holds from an earlier attempt: its own
    # snapshot is collected in place of the archived one.
    attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    rerun = archived_attempt(clone, snap["run_key"]) not in (None, attempt)
    if rerun:
        print(f"{snap['run_key']} is attempt {attempt}; the archive holds attempt "
              f"{archived_attempt(clone, snap['run_key'])}: left out of the archive comparisons")
    bronze = defaultdict(dict)
    for key, area, metric, dim, value in con.execute(
            "select run_key, area, metric, dimension, value from bronze._quality_metrics").fetchall():
        bronze[key][(area, metric, dim)] = value
    checks.check(f"every archived snapshot collected as archived ({len(archived)})", [],
                 [k for k, r in archived.items()
                  if not (rerun and k == snap["run_key"]) and values(r["metrics"]) != bronze.get(k, {})][:10])

    cached = {}
    for f in sorted(qh.CI_DIR.glob("*.json")):
        content = json.loads(f.read_text())
        for r in content if isinstance(content, list) else [content]:
            cached[r["run_key"]] = r
    both = sorted(set(cached) & set(archived))
    checks.check(f"archived snapshots equal to the ones downloaded before ({len(both)})", [],
                 [k for k in both if cached[k] != archived[k]])

    if gh is None:
        return
    expected = qa.expected_runs(gh, clone)
    checks.check("every finished run of main and of the scale benchmark archived "
                 "(finished before the latest sweep, or 26 hours ago)", [],
                 [d for d in expected if not (clone / d).is_dir()])
    collected = [k for (k,) in con.execute("select run_key from bronze._quality_runs where source = 'ci'").fetchall()]
    checks.check("every collected CI run can be rebuilt from the archive alone, "
                 "apart from the ones not expected in it yet", [],
                 [k for k in collected if k != snap["run_key"] and archive_dir(k) in expected and k not in archived])

    # The newest and the oldest archived runs of main whose artifacts GitHub still
    # has, rebuilt here from the artifacts downloaded again. A run re-run after it
    # was archived has the later attempt's artifacts on GitHub: passed over.
    live, now = [], datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for kind, d in qa.run_dirs(clone):
        meta = json.loads((d / qa.RUN_FILE).read_text())
        if kind == "ci" and f"ci-{d.name}" in archived and any(
                a["archived"] and (a.get("expires_at") or "") > now for a in meta["artifacts"]):
            live.append((int(d.name), meta["run"].get("run_attempt")))
    live.sort()
    picked = {}
    for order in (live[::-1], live):
        for run_id, archived_at in order:
            run = picked.get(run_id) or gh.json(f"actions/runs/{run_id}")
            if run.get("run_attempt") == archived_at:
                picked[run_id] = run
                break
    for run_id, run in picked.items():
        checks.check(f"ci-{run_id} archived equal to its artifacts on GitHub", True,
                     qh.ci_record(gh, run) == archived[f"ci-{run_id}"])


def check_gold(checks, con):
    checks.group = "gold"
    bronze = con.execute("select count(*) from bronze._quality_metrics").fetchall()[0][0]
    gold = con.execute("select count(*) from gold.quality_history").fetchall()[0][0]
    checks.check("every metric in gold.quality_history", bronze, gold)
    runs = con.execute("select count(*) from bronze._quality_runs").fetchall()[0][0]
    checks.check("every run in gold.quality_runs", runs, con.execute("select count(*) from gold.quality_runs").fetchall()[0][0])

    # The two latest runs of main, ordered here from bronze.
    main = [k for (k,) in con.execute(
        "select run_key from bronze._quality_runs where source = 'ci' and branch = 'main' and scenario = 'base' "
        "order by run_at desc limit 2").fetchall()]
    if len(main) < 2:
        checks.check("two runs of main (previous value not checked)", True, False)
        return
    pairs = con.execute("""
        select m.metric, m.dimension, m.value, p.value
        from bronze._quality_metrics m
        left join bronze._quality_metrics p
          on p.run_key = ? and p.area = m.area and p.metric = m.metric and p.dimension = m.dimension
        where m.run_key = ? order by 1, 2""", [main[1], main[0]]).fetchall()
    in_gold = {(r[0], r[1]): (r[2], r[3], r[4]) for r in con.execute(
        "select metric, dimension, previous_run_key, previous_value, change from gold.quality_history "
        "where run_key = ?", [main[0]]).fetchall()}
    wrong = [(m, d) for m, d, val, prev in pairs
             if in_gold.get((m, d), (None,))[0] != main[1]
             or in_gold[(m, d)][1] != prev
             or (prev is not None and val is not None and not close(in_gold[(m, d)][2], val - prev))]
    checks.check(f"previous values of {main[0]} are {main[1]}'s", [], wrong[:10])


class Page(HTMLParser):
    """What the report says, read from the HTML and nothing else."""
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.outside, self.policy = [], None
        self.run, self.facts, self.tiles, self.charts, self.metrics = None, {}, defaultdict(dict), defaultdict(dict), {}
        self.where = self.chart = self.row = self.kpi = self.term = self.into = None
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "iframe", "object", "embed", "link", "img", "form", "base", "a", "video", "audio", "source", "use", "image", "foreignobject") \
                or {"src", "href", "xlink:href", "srcset", "action", "style", "background", "poster"} & set(a) or any(k.startswith("on") for k in a):
            self.outside.append(f"{tag} {sorted(a)}")
        if tag == "meta" and a.get("http-equiv") == "Content-Security-Policy":
            self.policy = a["content"]
        if tag == "dl" and "data-run" in a:
            self.run = a["data-run"]
        for kind in ("series", "benchmark"):
            if f"data-{kind}" in a:
                self.where = (kind, a[f"data-{kind}"])
        if "data-run-metrics" in a:
            self.where = ("metrics", a["data-run-metrics"])
        if "data-title" in a:
            self.chart = a["data-title"]
            self.charts[self.where][self.chart] = []
        if tag == "tr":
            self.row = (a["data-run"], a["data-of"]) if "data-of" in a else tuple(json.loads(a["data-metric"])) if "data-metric" in a else None
        if tag == "data" and self.row:
            value = float(a["value"]) if a["value"] else None
            if len(self.row) == 2:
                self.charts[self.where][self.chart].append((*self.row, value))
            else:
                self.metrics[self.row] = value
        if "data-kpi" in a:
            self.kpi = a["data-kpi"]
        self.into = {"b": "kpi", "dt": "term", "dd": "fact", "style": "style"}.get(tag)

    def handle_data(self, data):
        if self.into == "kpi" and self.kpi:
            self.tiles[self.where or ("run", self.run)][self.kpi] = data
            self.kpi = None
        elif self.into == "term":
            self.term = data
        elif self.into == "fact":
            self.facts[self.term] = data
        elif self.into == "style" and re.search(r"url\(|@import|https?:", data):
            self.outside.append("style")
        self.into = None


def chart_values(con, kind, name):
    """What each chart should have, by the report's own list of charts, from gold by SQL."""
    if kind == "series":
        where = "run_key in (select run_key from gold.quality_runs where source || ' · ' || coalesce(branch, '?') || ' · ' || scenario = ?)"
        charts = [c[:5] for _, group in qr.CHARTS for c in group]
    else:
        where = ("run_key in (select run_key from (select run_key, row_number() over (partition by scenario order by run_at desc) as n from gold.quality_runs "
                 "where source || ' · ' || coalesce(branch, '?') = ? and run_key in (select run_key from gold.quality_history where area = 'scale')) where n = 1)")
        charts = [c[:5] for c in qr.SCALE_CHARTS]
    out = {}
    for title, area, metric, _, dimensions in charts:
        if metric == "ci_run_minutes":
            found = con.execute(f"select run_key, '', duration_seconds / 60 from gold.quality_runs where duration_seconds is not null and {where}", [name]).fetchall()
        elif metric == "pairs":
            found = con.execute("select run_key, dimension || case metric when 'scored_pairs' then ' kept' else ' candidates' end, value from gold.quality_history "
                                f"where area = 'scale' and metric in ('candidate_pairs', 'scored_pairs') and dimension in ('link', 'dedupe') and value > 0 and {where}", [name]).fetchall()
        else:
            found = con.execute(f"select run_key, dimension, value from gold.quality_history where area = '{area}' and metric = '{metric}' and value is not null and {where}",
                                [name]).fetchall()
            found = [f for f in found if (f[1] != "" if dimensions is None else f[1] in dimensions) and not (metric == "candidate_pairs" and f[2] <= 0)]
        out[title] = sorted(found)
    return out


def check_report(checks, con, snap):
    checks.group = "report"
    if not checks.check("the page is there", True, qr.OUT.is_file()):
        return None
    text = qr.OUT.read_text()
    page = Page(text)
    checks.check("no script, and nothing outside the page", [], page.outside + re.findall(r"https?://\S{1,60}|//[a-z0-9-]+\.[a-z]{2,}\S{0,40}", text))
    checks.check("the page's own policy lets nothing in", True, (page.policy or "").startswith("default-src 'none'"))
    checks.check("no path, address or credential of the machine", [],
                 sorted(set(re.findall(r"/home/\w+|/Users/\w+|/tmp/\S+|\bgh[pousr]_\w+|password=\S+|[\w.+-]+@[\w-]+\.\w+", text)))[:5])
    checks.check("the run, its commit and its rules", [snap["run_key"], snap["commit"] or "not recorded", snap.get("rules_version") or "not recorded"],
                 [page.run, page.facts.get("Commit"), page.facts.get("Rules (dbt project)")])
    checks.check("the packages are those of requirements.lock", f"sha256:{hashlib.sha256((ROOT / 'requirements.lock').read_bytes()).hexdigest()}",
                 page.facts.get("Packages (requirements.lock)"))
    expected = values(snap["metrics"])
    differ = [" ".join(k) for k in sorted(expected.keys() | page.metrics.keys()) if k not in expected or k not in page.metrics or expected[k] != page.metrics[k]]
    checks.check(f"every metric of this run ({len(expected)}), as the snapshot has it", [], differ[:10], passed=not differ and bool(expected))

    series = [s for (s,) in con.execute("select distinct source || ' · ' || coalesce(branch, '?') || ' · ' || scenario from gold.quality_runs order by 1").fetchall()]
    benchmarks = [b for (b,) in con.execute("select distinct r.source || ' · ' || coalesce(r.branch, '?') from gold.quality_runs r "
                                            "where r.run_key in (select run_key from gold.quality_history where area = 'scale') order by 1").fetchall()]
    shown = {kind: sorted(n for k, n in page.charts if k == kind) for kind in ("series", "benchmark")}
    checks.check(f"every series ({len(series)}) and scale benchmark ({len(benchmarks)})", {"series": series, "benchmark": benchmarks}, shown)
    wrong = [f"{name}: {title}" for kind, names in shown.items() for name in names for title, expected in chart_values(con, kind, name).items()
             if sorted(page.charts[kind, name].get(title, [("absent", "", 0.0)])) != expected]
    drawn = sum(len(v) for charts in page.charts.values() for v in charts.values())
    checks.check(f"every value of every chart equals gold, and none is missing ({drawn})", [], wrong[:10], passed=not wrong and drawn > 0)
    latest = {s: k for s, k in con.execute("select source || ' · ' || coalesce(branch, '?') || ' · ' || scenario, max_by(run_key, run_number) from gold.quality_runs group by 1").fetchall()}
    headlines = {s: expected_headline(con, latest[s]) for s in series}
    differ = [s for s, expected in headlines.items() if {k: page.tiles["series", s].get(k) for k in expected} != expected]
    checks.check("headline numbers of the latest run of every series", [], differ)
    again = qr.render(*qr.load(con), snap["run_key"], load("traceability.json"), page.facts.get("Packages (requirements.lock)"))
    checks.check("the same data gives the same bytes", hashlib.sha256(text.encode()).hexdigest(), hashlib.sha256(again.encode()).hexdigest())
    return page


APP_TEST = """
import io, json, sys
import pyarrow
from streamlit.testing.v1 import AppTest

def charts(node, out):
    # What each chart was given to draw, under the title above it: the rows, not the picture.
    for child in getattr(node, "children", {}).values():
        kind = getattr(child, "type", "")
        if kind == "markdown" and child.value.startswith("**"):
            out.append([child.value.strip("*"), []])
        elif "vega" in kind:
            tables = [pyarrow.ipc.open_stream(io.BytesIO(b)).read_all() for b in [d.data.data for d in child.proto.datasets] or [child.proto.data.data] if b]
            rows = max(tables, key=lambda t: t.num_rows).select(["run_key", "dimension", "value"]).to_pylist()
            out[-1][1] = [[r["run_key"], r["dimension"], r["value"]] for r in rows]
        charts(child, out)
    return out

def show(at):
    return {"exceptions": [e.message for e in at.exception], "metrics": {m.label: m.value for m in at.metric}, "charts": charts(at._tree, [])}

at = AppTest.from_file("app.py", default_timeout=90).run()
out = {**show(at), "series": list(at.selectbox[0].options), "selected": at.selectbox[0].value,
       "benchmark": next((b.value for b in at.selectbox if b.key == "benchmark"), None)}
if len(sys.argv) > 1:
    at.selectbox[0].set_value(sys.argv[1]).run()
    out["other"] = show(at)
print("APPTEST" + json.dumps(out))
"""


def differing_charts(page, series, benchmark, drawn):
    """The charts in which the dashboard and the report do not have the same values. The dashboard's come in its order: a series, then the benchmark."""
    titles = [c[0] for _, group in qr.CHARTS for c in group]
    ours = [(t, page.charts["series", series].get(t)) for t in titles]
    ours += [(c[0], page.charts["benchmark", benchmark].get(c[0])) for c in qr.SCALE_CHARTS] if benchmark else []
    theirs = [(t, sorted(map(tuple, rows))) for t, rows in drawn]
    if [t for t, _ in ours] != [t for t, _ in theirs]:
        return ["not the same charts"]
    return [t for (t, a), (_, b) in zip(ours, theirs) if a is None or [x[:2] for x in sorted(a)] != [x[:2] for x in b]
            or any(not close(x[2], y[2]) for x, y in zip(sorted(a), b))]


def app_test(series=None):
    cmd = ["docker", "exec", CONTAINER, "python", "-c", APP_TEST] + ([series] if series else [])
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=300).stdout
    line = next((l for l in out.splitlines() if l.startswith("APPTEST")), None)
    return json.loads(line.removeprefix("APPTEST")) if line else None


def expected_headline(con, run_key):
    """The headline numbers the dashboard should show for a run, from gold."""
    def one(sql):
        r = con.execute(sql, [run_key]).fetchall()
        return None if not r or r[0][0] is None else float(r[0][0])
    failed = one("select sum(value) filter (where metric = 'api_checks_total') - "
                 "sum(value) filter (where metric = 'api_checks_passed') from gold.quality_history "
                 "where run_key = ? and area = 'fhir'")
    errors = one("select sum(value) from gold.quality_history where run_key = ? and metric = 'validation_errors'")
    recall = one("select value from gold.quality_history where run_key = ? and metric = 'match_recall' "
                 "and dimension = 'splink_reviewed'")
    return {"API checks failed": "—" if failed is None else f"{failed:.0f}",
            "HL7 validation errors": "—" if errors is None else f"{errors:.0f}",
            "Linkage recall (Splink, reviewed)": "—" if recall is None else f"{recall:.4f}"}


def check_dashboard(checks, con, snap, page):
    checks.group = "dashboard"
    try:
        with urllib.request.urlopen(f"{DASHBOARD}/_stcore/health", timeout=5) as r:
            health = r.read().decode()
    except OSError as e:
        health = str(e)
    checks.check("health check", "ok", health)

    series = con.execute("select source || ' · ' || coalesce(branch, '?') || ' · ' || scenario "
                         "from gold.quality_runs where run_key = ?", [snap["run_key"]]).fetchall()[0][0]
    result = app_test(series)
    if not checks.check("the app runs headless", True, result is not None):
        return
    checks.check("no error on the page (main)", [], result["exceptions"])
    checks.check("no error on the page (this run's series)", [], result["other"]["exceptions"])
    every = [s for (s,) in con.execute("select distinct source || ' · ' || coalesce(branch, '?') || ' · ' || scenario "
                                       "from gold.quality_runs order by 1").fetchall()]
    checks.check("every series offered", every, sorted(result["series"]))

    latest_main = con.execute("select run_key from gold.quality_runs where source = 'ci' and branch = 'main' "
                              "and scenario = 'base' order by run_at desc limit 1").fetchall()
    if latest_main:
        checks.check("main selected first", "ci · main · base", result["selected"])
        expected = expected_headline(con, latest_main[0][0])
        checks.check(f"headline numbers of {latest_main[0][0]}", expected,
                     {k: result["metrics"].get(k) for k in expected})
    latest_here = con.execute("select run_key from gold.quality_runs where source || ' · ' || coalesce(branch, '?') "
                              "|| ' · ' || scenario = ? order by run_at desc limit 1", [series]).fetchall()[0][0]
    expected = expected_headline(con, latest_here)
    checks.check(f"headline numbers of {latest_here}", expected,
                 {k: result["other"]["metrics"].get(k) for k in expected})
    if page:
        for name, drawn in ((result["selected"], result["charts"]), (series, result["other"]["charts"])):
            checks.check(f"the report has the values of each of the {len(drawn)} charts of {name}", [],
                         differing_charts(page, name, result["benchmark"], drawn), passed=bool(drawn) and not differing_charts(page, name, result["benchmark"], drawn))


def main():
    checks = Checks()
    snap = json.loads(qh.SNAPSHOT.read_text())
    con = lakehouse.connect(read_only=True)
    try:
        check_snapshot(checks, con, snap)
        check_history(checks, con, snap)
        check_archive(checks, con, snap)
        check_gold(checks, con)
        check_dashboard(checks, con, snap, check_report(checks, con, snap))
    finally:
        con.close()

    by_group = defaultdict(lambda: [0, 0])
    for r in checks.results:
        by_group[r["group"]][0] += r["passed"]
        by_group[r["group"]][1] += 1
    report = {"run_key": snap["run_key"], "passed": sum(r["passed"] for r in checks.results),
              "total": len(checks.results),
              "groups": {g: {"passed": p, "total": t} for g, (p, t) in by_group.items()},
              "failed": checks.failed, "checks": checks.results}
    REPORT.write_text(json.dumps(report, indent=2, default=str))
    for g, (p, t) in by_group.items():
        print(f"{g:12} {p:>4}/{t}")
    print(f"{report['passed']}/{report['total']} checks passed. Written to {REPORT.relative_to(ROOT)}")
    for r in checks.failed[:30]:
        print(f"  FAILED {r['group']} {r['check']}: expected {str(r['expected'])[:200]}, got {str(r['actual'])[:200]}")
    if checks.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
