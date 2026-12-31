"""The FHIR API benchmark's report and evidence (item 9.3): a report, not a gate.

Reads k6's summary (data/perf/summary.json, written by perf/k6/api.js) and writes,
per request name: requests, throughput, error rate, and the latency median, p95,
p99 and maximum; and the Bulk Export jobs' time from kick-off to the last file.
Writes data/perf/report.json and report.md, and the evidence package
data/perf/evidence/: the manifest (commit, the k6 image by digest, the load, the
runner, the data volume), the report, k6's summary and SHA256SUMS. The tokens of
data/perf/input.json are not in it.

Usage (from the repository root, after the k6 run): python perf/report.py --image <ref> --vus 5 --duration 3m
"""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestion"))
import lakehouse  # noqa: E402

DATA = ROOT / "data" / "perf"
SCENARIOS = {  # name -> the scenario that sends it
    "patient_read": "patient_access", "patient_claims_page": "patient_access",
    "patient_claims_next_page": "patient_access", "provider_group_read": "provider_access",
    "provider_patient_read": "provider_access", "provider_claims_search": "provider_access",
    "payer_group_search": "payer_to_payer", "payer_member_match": "payer_to_payer",
    "crd_order_select": "prior_auth", "dtr_questionnaire_package": "prior_auth",
    "export_kickoff": "bulk_export", "export_status": "bulk_export", "export_file": "bulk_export",
}


def runner() -> dict:
    mem = next((int(line.split()[1]) // 1024 for line in Path("/proc/meminfo").read_text().splitlines()
                if line.startswith("MemTotal")), None) if Path("/proc/meminfo").exists() else None
    return {"os": platform.platform(), "cpus": os.cpu_count(), "memory_mb": mem,
            "github_runner": os.environ.get("RUNNER_NAME"), "image": os.environ.get("ImageOS")}


def volume() -> dict:
    con = lakehouse.connect(read_only=True)
    try:
        q = lambda sql: con.execute(sql).fetchall()[0][0]  # noqa: E731
        return {"patients": q("SELECT count(*) FROM gold.fhir_patient"),
                "claims": q("SELECT count(*) FROM gold.fhir_explanation_of_benefit"),
                "prior_authorizations": q("SELECT count(*) FROM gold.fhir_prior_authorization"),
                "attribution_lists": q("SELECT count(*) FROM gold.fhir_provider_group")}
    finally:
        con.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--vus", type=int, required=True)
    ap.add_argument("--duration", required=True)
    args = ap.parse_args()
    summary = json.loads((DATA / "summary.json").read_text())
    metrics = summary["metrics"]
    seconds = summary.get("state", {}).get("testRunDurationMs", 0) / 1000
    rows = []
    for name, scenario in SCENARIOS.items():
        d = metrics.get(f"http_req_duration{{name:{name}}}", {}).get("values", {})
        n = metrics.get(f"http_reqs{{name:{name}}}", {}).get("values", {})
        f = metrics.get(f"http_req_failed{{name:{name}}}", {}).get("values", {})
        rows.append({"name": name, "scenario": scenario, "requests": n.get("count", 0),
                     "per_second": round(n.get("count", 0) / seconds, 2) if seconds else None,
                     "error_rate": round(f.get("rate", 0.0), 4),
                     "p50_ms": round(d.get("med", 0), 1), "p95_ms": round(d.get("p(95)", 0), 1),
                     "p99_ms": round(d.get("p(99)", 0), 1), "max_ms": round(d.get("max", 0), 1)})
    export = metrics.get("export_job_seconds", {}).get("values", {})
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    report = {"commit": commit, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "k6_image": args.image,
              "load": {"vus_patient_access": args.vus, "vus_provider_access": args.vus, "vus_other_scenarios": 1,
                       "duration": args.duration, "seconds": round(seconds, 1)},
              "runner": runner(), "volume": volume(), "requests": rows,
              "bulk_export_jobs": {"count": export.get("count", 0), "p50_ms": round(export.get("med", 0), 1),
                                   "p95_ms": round(export.get("p(95)", 0), 1), "max_ms": round(export.get("max", 0), 1)},
              "note": "A report, not a gate: one runner, the gateways and HAPI on the same machine as k6."}
    (DATA / "report.json").write_text(json.dumps(report, indent=2))
    lines = [f"# FHIR API benchmark ({report['at']}, commit {commit[:7]})", "",
             f"k6 `{args.image}`; {args.vus} users on each of Patient Access and Provider Access, one on each other "
             f"scenario; {report['load']['seconds']} s; {report['volume']['patients']} patients, "
             f"{report['volume']['claims']} claims.", "",
             "| Request | Scenario | Requests | Per second | Errors | p50 ms | p95 ms | p99 ms | max ms |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    lines += [f"| {r['name']} | {r['scenario']} | {r['requests']} | {r['per_second']} | {r['error_rate']:.2%} | "
              f"{r['p50_ms']} | {r['p95_ms']} | {r['p99_ms']} | {r['max_ms']} |" for r in rows]
    e = report["bulk_export_jobs"]
    lines += ["", f"Bulk Export, kick-off to the last file: {e['count']} jobs, p50 {e['p50_ms']} ms, "
                  f"p95 {e['p95_ms']} ms, max {e['max_ms']} ms.", "", report["note"]]
    (DATA / "report.md").write_text("\n".join(lines) + "\n")

    evidence = DATA / "evidence"
    shutil.rmtree(evidence, ignore_errors=True)
    evidence.mkdir(parents=True)
    for name in ("report.json", "report.md", "summary.json"):
        shutil.copy(DATA / name, evidence / name)
    (evidence / "manifest.json").write_text(json.dumps(
        {k: report[k] for k in ("commit", "at", "k6_image", "load", "runner", "volume")} |
        {"script": "perf/k6/api.js", "script_sha256": hashlib.sha256((ROOT / "perf/k6/api.js").read_bytes()).hexdigest()},
        indent=2))
    sums = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in sorted(evidence.iterdir())]
    (evidence / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
