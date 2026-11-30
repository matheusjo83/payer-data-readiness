"""Checks of the scale benchmark (make scale-check): each scale factor's results
against its sources, their place in the quality history and the dashboard's
Scale tab.

    benchmark   per scale factor: every step finished; the legacy tables at
                the factor times the base volumes (plus the change batch); the
                PBM feed and its ground truth scaled with the members; Splink's
                inputs equal to the members and cardholders; the candidate
                pairs adding up, each total at most the possible pairs, the
                pairs kept at most the candidates; the CDC current state equal
                to Postgres after the change batch; no dbt test failing but
                the identity quality gates, whose outcome is recorded;
                precision and recall for both linkage methods
    evidence    per scale factor: its evidence package verifies (SHA256SUMS,
                the manifest's facts and their provenance); its results are the
                benchmark's and the snapshot's files; the seeds the same in the
                manifest, the report and the snapshot; the dataset fingerprint
                recomputes from its parts; the legacy tables as generated; the
                facts not recorded only the ones a local run cannot know; no
                secret left in its logs; the snapshot's release, seeds and rules
                version
    identity    per scale factor (item 8.4): the blocking's completeness, one
                row per rule, never falling; the evaluation's metrics as the
                snapshot recorded them; recall never rising with the threshold
    history     every scale snapshot in bronze._quality_runs and in
                gold.quality_history, with all its metrics; their release,
                seeds and rules version
    dashboard   the Scale tab (Streamlit AppTest, in the dashboard container):
                no error, the benchmark offered, one row per scale factor with
                the snapshot's values

Run after make scale, make dq-history and make dashboard-up. Writes
data/scale/check.json and exits with status 1 if a check fails.
"""

import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestion"))
sys.path.insert(0, str(ROOT / "scripts"))

import evidence  # noqa: E402
import lakehouse  # noqa: E402
import quality_check as qc  # noqa: E402
import scale_benchmark as sb  # noqa: E402

OUT = ROOT / "data" / "scale"
REPORT = OUT / "check.json"
STEPS = ["seed", "pbm", "cdc_initial_load", "pbm_load", "fhir_terminology_load", "dbt_build", "blocking_analysis",
         "change_batch", "cdc_incremental_sync", "dbt_incremental", "dbt_rebuild", "cdc_reconcile"]
# Rows the generator writes per unit of each base volume (scaled by the factor).
LEGACY_EXACT = {"prv": "providers", "elig_span": "members"}


def check_benchmark(checks, report, snap):
    scenario, factor = report["scenario"], report["factor"]
    checks.group = f"benchmark {scenario}"
    v = qc.values(snap["metrics"])
    volumes, rows, events = report["volumes"], report["legacy_rows"], report["change_batch_events"]

    # A dbt step exits 1 when only the identity quality gates fail: finished.
    checks.check("every step finished", STEPS,
                 [s["step"] for s in report["steps"]
                  if s["exit_code"] == 0 or (s.get("failed") and sb.only_identity_gates(s["failed"]))])
    checks.check("volumes are the factor times the base ones",
                 {k: b * factor for k, b in sb.BASE_VOLUMES.items()}, volumes)
    checks.check("providers and eligibility spans as generated",
                 {t: volumes[k] for t, k in LEGACY_EXACT.items()}, {t: rows[t] for t in LEGACY_EXACT})
    # Claims and prior authorizations: as generated, plus the ones the change batch
    # added (at most one per event), minus the voided claims it purged.
    for table, key in (("clm_hdr", "claims"), ("pa_req", "prior-auths")):
        checks.check(f"{table} within the change batch of the generated volume", True,
                     volumes[key] - events <= rows[table] <= volumes[key] + events)
    checks.check("legacy members in silver", float(volumes["members"]), v.get(("volume", "legacy_members", "")))
    pbm = v.get(("volume", "pbm_members", ""))
    share = pbm / volumes["members"] if pbm else None
    checks.check("PBM cardholders scaled with the members (0.6 to 0.75 of them)", True,
                 share is not None and 0.6 <= share <= 0.75)
    checks.check("Splink inputs: the members and the cardholders",
                 [float(volumes["members"]), pbm],
                 [v.get(("scale", "splink_records", "legacy")), v.get(("scale", "splink_records", "pbm"))])

    pairs = report["candidate_pairs"]
    n_legacy, n_pbm = pairs["records"]["legacy"], pairs["records"]["pbm"]
    checks.check("possible pairs: legacy x PBM, and PBM pairs",
                 [n_legacy * n_pbm, n_pbm * (n_pbm - 1) // 2],
                 [pairs["link"][-1]["possible"], pairs["dedupe"][-1]["possible"]])
    for kind in ("link", "dedupe"):
        rules = pairs[kind]
        running = [sum(r["marginal"] for r in rules[: i + 1]) for i in range(len(rules))]
        checks.check(f"{kind}: the pairs each rule adds sum to the running total",
                     [r["cumulative"] for r in rules], running)
        candidates, kept = v.get(("scale", "candidate_pairs", kind)), v.get(("scale", "scored_pairs", kind))
        checks.check(f"{kind}: pairs kept <= candidates <= possible pairs", True,
                     None not in (candidates, kept) and kept <= candidates <= rules[-1]["possible"])

    checks.check("CDC current state equal to Postgres after the change batch", 0.0,
                 v.get(("cdc", "reconcile_mismatched_rows", "")))
    checks.check("the change batch captured by CDC", True, (v.get(("cdc", "cdc_changes", "")) or 0) >= events * 0.9)
    # Of the first build. The identity quality gates may fail at another volume
    # (recorded as a result); nothing else may.
    gates = report["quality_gates_failed"]
    build = next(s for s in report["steps"] if s["step"] == "dbt_build")
    checks.check("no dbt test failing but the identity quality gates", len(build.get("failed", [])),
                 v.get(("tests", "dbt_tests", "fail"), 0) + v.get(("tests", "dbt_tests", "error"), 0))
    checks.check("no dbt failure in any step but the identity quality gates", [],
                 [f for s in report["steps"] for f in s.get("failed", [])
                  if not sb.only_identity_gates([f])])
    checks.check("the gates' outcome recorded", {g: float(g in gates) for g in sorted(sb.IDENTITY_GATES)},
                 {g: v.get(("scale", "quality_gate_failed", g)) for g in sorted(sb.IDENTITY_GATES)})
    found = {m: [v.get(("linkage", m, d)) is not None for d in ("deterministic", "splink")]
             for m in ("match_precision", "match_recall")}
    checks.check("precision and recall for both linkage methods",
                 {m: [True, True] for m in found}, found)
    checks.check("no reviewer decision (splink_reviewed left out)", [],
                 [k for k in v if k[2] == "splink_reviewed"])


# What a run outside GitHub Actions cannot know.
LOCAL_UNKNOWN = {"run.event", "run.ci_run_id", "run.ci_run_attempt", "run.ci_job", "runner.image", "runner.image_version",
                 "cache.terminology"}


def check_evidence(checks, report, snap):
    scenario = report["scenario"]
    checks.group = f"evidence {scenario}"
    pkg = OUT / scenario / "evidence"
    checks.check("the package verifies", [], evidence.verify(pkg))
    manifest = json.loads((pkg / evidence.MANIFEST).read_text())
    facts = manifest["facts"]
    checks.check("its kind and scenario", ["scale-benchmark", scenario], [manifest.get("kind"), manifest.get("scenario")])
    same = {name: (pkg / "results" / name).read_bytes() == src.read_bytes()
            for name, src in (("benchmark.json", OUT / scenario / "benchmark.json"),
                              ("snapshot.json", OUT / f"quality_snapshot_{scenario}.json"),
                              ("dbt_run_results.json", OUT / scenario / "dbt_run_results.json"),
                              ("identity_eval.json", OUT / scenario / "identity_eval.json"))}
    checks.check("its results are the run's files", {k: True for k in same}, same)
    seeds = {k: facts[f"seeds.{k}"]["value"] for k in ("legacy", "pbm", "change_batch", "synthea",
                                                         "synthea_clinician")}
    checks.check("the seeds: manifest = report = snapshot",
                 [seeds, seeds], [{**report["seeds"], **{k: seeds[k] for k in ("synthea", "synthea_clinician")}},
                                  snap.get("seeds")])
    checks.check("the seeds recorded, not implied", {k: "recorded" for k in seeds},
                 {k: facts[f"seeds.{k}"]["provenance"] for k in seeds})
    d = {k: facts[f"dataset.{k}"]["value"] for k in ("legacy_tables", "pbm_files", "synthea_ndjson", "terminology")}
    checks.check("the dataset fingerprint recomputes from its parts", facts["dataset.fingerprint"]["value"],
                 evidence.dataset_fingerprint(d["legacy_tables"], d["pbm_files"], d["synthea_ndjson"],
                                              d["terminology"]))
    checks.check("every legacy table and code system release fingerprinted",
                 [sorted(evidence.LEGACY_TABLES), True],
                 [sorted(d["legacy_tables"]), len(d["terminology"]) >= 7 and len(d["synthea_ndjson"]) > 0])
    volumes = report["volumes"]
    checks.check("the legacy tables fingerprinted as generated (before the change batch)",
                 {t: volumes[k] for t, k in LEGACY_EXACT.items()},
                 {t: d["legacy_tables"][t]["rows"] for t in LEGACY_EXACT})
    unknown = sorted(k for k, f in facts.items() if f["provenance"] == "not_recorded")
    in_ci = facts["run.source"]["value"] == "ci"
    # In CI every fact is recorded; a local run lacks only what GitHub would tell.
    checks.check("no fact unknown" + ("" if in_ci else " but what a local run cannot know"), [],
                 [k for k in unknown if in_ci or k not in LOCAL_UNKNOWN])
    left = {p.name: evidence.sanitize(p.read_text(errors="replace"))[1] for p in (pkg / "logs").glob("*.log")}
    checks.check("no secret left in its logs", {k: 0 for k in left}, left)
    checks.check("the facts added since the first packages stated", [],
                 [k for k in evidence.SCALE_FIELDS_SINCE if k not in facts])
    checks.check("the change batch on a fixed clock at the generator's reference date",
                 [evidence.fixed_clock(facts["parameters.as_of"]["value"]), "recorded"],
                 [facts["parameters.change_batch_clock"]["value"], facts["parameters.change_batch_clock"]["provenance"]])
    checks.check("the snapshot's release, seeds and rules version",
                 [facts["git.release"]["value"], True, facts["rules_version"]["value"]],
                 [snap.get("release"), bool(snap.get("seeds")), snap.get("rules_version")])


def check_identity_eval(checks, report, snap):
    """Item 8.4's evaluation of the run: the blocking's completeness, and the
    metrics and curve as the snapshot recorded them."""
    scenario = report["scenario"]
    checks.group = f"identity evaluation {scenario}"
    ev = json.loads((OUT / scenario / "identity_eval.json").read_text())
    for kind in ("link", "dedupe"):
        b = ev["blocking"][kind]
        cumulative = [r["true_pairs_cumulative"] for r in b["rules"]]
        checks.check(f"{kind}: one completeness row per blocking rule",
                     [r["rule"] for r in report["candidate_pairs"][kind]], [r["rule"] for r in b["rules"]])
        checks.check(f"{kind}: true pairs covered never fall from rule to rule, nor exceed the true pairs",
                     True, cumulative == sorted(cumulative) and all(0 <= c <= b["true_pairs"] for c in cumulative))
    if ev["metrics"] is None:   # a pipeline before item 8.4 (pipeline_ref): no evaluation models
        checks.check("no evaluation models: a pipeline before item 8.4", True,
                     not any(m["metric"].startswith("eval_") for m in snap["metrics"]))
        return
    values = {(m["metric"], m["dimension"]): m["value"] for m in snap["metrics"] if m["area"] == "linkage"}
    checks.check("the metrics as the snapshot recorded them",
                 [[m[k] for k in ("precision", "recall", "f1")] for m in ev["metrics"]],
                 [[values.get((f"eval_{m['task']}_{m['level']}_{k}", m["method"])) for k in ("precision", "recall", "f1")]
                  for m in ev["metrics"]])
    curve = {t: [r["recall"] for r in ev["pr_curve"] if r["task"] == t] for t in ("linkage", "dedupe")}
    checks.check("the precision-recall curves: recall never rises with the threshold", {t: True for t in curve},
                 {t: all(a is None or b is None or a >= b for a, b in zip(v, v[1:])) for t, v in curve.items()})


def check_history(checks, con, snaps):
    checks.group = "history"
    keys = [s["run_key"] for s in snaps]
    runs = dict(con.execute("select run_key, scenario from bronze._quality_runs").fetchall())
    checks.check("every scale snapshot collected, with its scenario",
                 {s["run_key"]: s["scenario"] for s in snaps}, {k: runs.get(k) for k in keys})
    in_gold = dict(con.execute("select run_key, count(*) from gold.quality_history group by run_key").fetchall())
    checks.check("every metric in gold.quality_history",
                 {s["run_key"]: len(s["metrics"]) for s in snaps}, {k: in_gold.get(k) for k in keys})
    # From bronze: a run of another ref's pipeline (scale.yml, pipeline_ref) has
    # that ref's dbt models, which may not have these columns yet.
    stored = {k: [r, json.loads(s) if s else None, v] for k, r, s, v in con.execute(
        "select run_key, release, seeds, rules_version from bronze._quality_runs").fetchall()}
    checks.check("their release, seeds and rules version in bronze._quality_runs",
                 {s["run_key"]: [s.get("release"), s.get("seeds"), s.get("rules_version")] for s in snaps},
                 {k: stored.get(k) for k in keys})


APP_TEST = """
import json, sys
from streamlit.testing.v1 import AppTest
at = AppTest.from_file("app.py", default_timeout=120).run()
box = next(b for b in at.selectbox if b.key == "benchmark")
out = {"exceptions": [e.message for e in at.exception], "benchmarks": list(box.options)}
at = box.set_value(sys.argv[1]).run()
table = next(d.value for d in at.dataframe if "scale" in d.value.columns)
out["after"] = [e.message for e in at.exception]
out["rows"] = json.loads(table.to_json(orient="records"))
print("APPTEST" + json.dumps(out))
"""


def check_dashboard(checks, snaps):
    checks.group = "dashboard"
    benchmark = f"{snaps[0]['source']} · {snaps[0]['branch']}"
    out = subprocess.run(["docker", "exec", qc.CONTAINER, "python", "-c", APP_TEST, benchmark],
                         capture_output=True, text=True, timeout=300).stdout
    line = next((x for x in out.splitlines() if x.startswith("APPTEST")), None)
    if not checks.check("the app runs headless", True, line is not None):
        return
    result = json.loads(line.removeprefix("APPTEST"))
    checks.check("no error on the page", [], result["exceptions"] + result["after"])
    checks.check("this benchmark offered", True, benchmark in result["benchmarks"])
    rows = {r["scale"]: r for r in result["rows"]}
    # The latest run of each scale factor of this benchmark: the ones just run.
    expected, shown = {}, {}
    for s in snaps:
        v = qc.values(s["metrics"])
        expected[s["scenario"]] = [s["run_key"], v.get(("volume", "legacy_members", "")),
                                   v.get(("scale", "disk_mb", "lakehouse_parquet")),
                                   v.get(("scale", "candidate_pairs", "link")),
                                   v.get(("linkage", "match_recall", "splink"))]
        r = rows.get(s["scenario"], {})
        shown[s["scenario"]] = [r.get("run"), r.get("legacy members"), r.get("Parquet (MB)"),
                                r.get("linkage candidate pairs"), r.get("Splink recall")]
    checks.check("one row per scale factor, with the snapshot's values", expected, shown)


def main():
    reports = sorted((json.loads(f.read_text()) for f in OUT.glob("*/benchmark.json")), key=lambda r: r["factor"])
    if not reports:
        raise SystemExit("No benchmark in data/scale/: run make scale first.")
    checks = qc.Checks()
    snaps = []
    for report in reports:
        snap = json.loads((OUT / f"quality_snapshot_{report['scenario']}.json").read_text())
        snaps.append(snap)
        check_benchmark(checks, report, snap)
        check_evidence(checks, report, snap)
        check_identity_eval(checks, report, snap)
    con = lakehouse.connect(read_only=True)
    try:
        check_history(checks, con, snaps)
    finally:
        con.close()
    check_dashboard(checks, snaps)

    by_group = defaultdict(lambda: [0, 0])
    for r in checks.results:
        by_group[r["group"]][0] += r["passed"]
        by_group[r["group"]][1] += 1
    report = {"scenarios": [r["scenario"] for r in reports],
              "passed": sum(r["passed"] for r in checks.results), "total": len(checks.results),
              "groups": {g: {"passed": p, "total": t} for g, (p, t) in by_group.items()},
              "failed": checks.failed, "checks": checks.results}
    REPORT.write_text(json.dumps(report, indent=2, default=str))
    for g, (p, t) in by_group.items():
        print(f"{g:16} {p:>4}/{t}")
    print(f"{report['passed']}/{report['total']} checks passed. Written to {REPORT.relative_to(ROOT)}")
    for r in checks.failed[:30]:
        print(f"  FAILED {r['group']} {r['check']}: expected {str(r['expected'])[:200]}, got {str(r['actual'])[:200]}")
    if checks.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
