"""Seeded defects (item 10.4): which ones the project's checks and the Inferno kits detect.

Each defect in defects.json is a labelled change to one file of the authorization server or the
gateways, with the detectors expected to see it and why. One at a time, on the checkout (a copy;
nothing is committed): apply the change, restart the services that run that code (mounted, so a
restart picks it up), run the project's API security checks and the Inferno kits for the guide
versions the project implements (Bulk Data 2.0.0, SMART 2.2.0 Backend Services), then undo the
change and restart again.

A detector detects a defect when, with it, a check fails that passed in the baseline run (no
defect): any failed security check, or an Inferno test that fails or ends inconclusive and did not
in the baseline. The kits for other guide versions are left out: their baseline failures would
hide what a defect changes.

Usage (after make fhir-publish; the workflow inferno.yml with defects=true):
    python spikes/inferno/defects.py [--only D01,D05]
Writes data/inferno/defects.json and data/inferno/defects.md.
"""

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import run  # noqa: E402

COMPARABLE = ("bulk-data", "smart")
SECURITY_REPORT = ROOT / "data" / "fhir_security.json"
HEALTH = ("http://localhost:8093/jwks", "http://localhost:8090/fhir/.well-known/smart-configuration",
          "http://localhost:8092/fhir/.well-known/smart-configuration")


def restart(services: list[str]) -> None:
    subprocess.run(["docker", "compose", "--profile", "api", "restart", *services], cwd=ROOT, check=True,
                   capture_output=True)
    deadline = time.time() + 120
    for url in HEALTH:
        while True:
            try:
                with urllib.request.urlopen(url, timeout=5) as r:
                    if r.status == 200:
                        break
            except OSError:
                pass
            if time.time() > deadline:
                raise RuntimeError(f"{url} did not come back after restarting {services}")
            time.sleep(2)
    time.sleep(6)  # the gateways read the revocation list and the keys every 5 s


def security() -> dict:
    """The project's API security checks: the failed ones (group / check)."""
    SECURITY_REPORT.unlink(missing_ok=True)
    proc = subprocess.run([sys.executable, "fhir/security_check.py"], cwd=ROOT, capture_output=True, text=True,
                          timeout=900)
    if not SECURITY_REPORT.exists():
        return {"ran": False, "failed": [f"the check stopped: {(proc.stderr or proc.stdout)[-300:]}"]}
    report = json.loads(SECURITY_REPORT.read_text())
    return {"ran": True, "passed": report["passed"], "total": report["total"],
            "failed": [f"{r['group']} / {r['check']}" for r in report["failed"]]}


def inferno(kits: list[dict], out: Path) -> dict:
    """The comparable kits: the tests that failed or ended inconclusive, by kit."""
    run.OUT = out
    out.mkdir(parents=True, exist_ok=True)
    found = {}
    for kit in kits:
        summary = run.run_kit(kit, run.SUBJECTS)
        results = json.loads((out / f"{kit['id']}.json").read_text()) if (out / f"{kit['id']}.json").exists() else []
        bad = {r["test_id"] for r in results if r.get("test_id") and r.get("result") in ("fail", "error")}
        found[kit["id"]] = {"tests": summary["tests"], "counts": summary["counts"], "bad": sorted(bad),
                            "error": summary["error"]}
    return found


def apply(defect: dict) -> dict:
    """Apply the defect's changes; return the files' original contents (to restore them)."""
    originals = {}
    for change in defect["changes"]:
        path = ROOT / change["file"]
        originals.setdefault(path, path.read_text())
        text = path.read_text()
        if text.count(change["old"]) != 1:
            raise RuntimeError(f"{defect['id']}: the text to change is not in {change['file']} exactly once")
        path.write_text(text.replace(change["old"], change["new"]))
    return originals


def restore(originals: dict) -> None:
    for path, text in originals.items():
        path.write_text(text)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default="", help="comma-separated defect ids (default: all)")
    args = ap.parse_args()
    defects = json.loads((HERE / "defects.json").read_text())
    if args.only:
        defects = [d for d in defects if d["id"] in args.only.split(",")]
    kits = [k for k in json.loads((HERE / "kits.json").read_text()) if k["id"] in COMPARABLE]
    base_out = ROOT / "data" / "inferno" / "defects"
    run.prepare(kits)
    rows = []
    try:
        print(f"[{time.strftime('%H:%M:%S')}] baseline", flush=True)
        baseline = {"security": security(), "inferno": inferno(kits, base_out / "baseline")}
        print(json.dumps({"security_failed": baseline["security"]["failed"],
                          "inferno_bad": {k: len(v["bad"]) for k, v in baseline["inferno"].items()}}), flush=True)
        for defect in defects:
            print(f"[{time.strftime('%H:%M:%S')}] {defect['id']}: {defect['label']}", flush=True)
            originals = apply(defect)
            try:
                restart(defect["services"])
                sec = security()
                inf = inferno(kits, base_out / defect["id"])
            except Exception as e:  # noqa: BLE001 - recorded; the next defect still runs
                rows.append({"id": defect["id"], "label": defect["label"], "expected": defect["expected"],
                             "why": defect["why"], "files": sorted({c["file"] for c in defect["changes"]}),
                             "masked_by": None, "detected": {"project": None, "inferno": None}, "as_expected": None,
                             "error": f"{type(e).__name__}: {e}"[:400], "security_failed": [], "inferno_failed": {}})
                print(json.dumps({"error": rows[-1]["error"]}), flush=True)
                continue
            finally:
                restore(originals)
                restart(defect["services"])
            new_security = [f for f in sec["failed"] if f not in baseline["security"]["failed"]]
            new_inferno = {k: [t for t in v["bad"] if t not in baseline["inferno"][k]["bad"]] for k, v in inf.items()}
            detected = {"project": bool(new_security), "inferno": any(new_inferno.values())}
            rows.append({**{k: defect[k] for k in ("id", "label", "expected", "why")},
                         "files": sorted({c["file"] for c in defect["changes"]}), "masked_by": defect.get("masked_by"),
                         "detected": detected,
                         "as_expected": detected == defect["expected"], "security_failed": new_security,
                         "inferno_failed": new_inferno})
            print(json.dumps({"detected": detected, "expected": defect["expected"]}), flush=True)
    finally:
        run.teardown()
    out = {"baseline": {"security_failed": baseline["security"]["failed"],
                        "inferno": {k: {"tests": v["tests"], "counts": v["counts"]}
                                    for k, v in baseline["inferno"].items()}},
           "defects": rows}
    (ROOT / "data" / "inferno" / "defects.json").write_text(json.dumps(out, indent=1))
    (ROOT / "data" / "inferno" / "defects.md").write_text(report(out))
    print(report(out))


def report(out: dict) -> str:
    def yes(v):
        return "error" if v is None else "yes" if v else "no"
    lines = ["# Seeded defects (item 10.4)", "",
             "Each defect alone, on a copy; detected when a check fails that passed with no defect. "
             "Inferno: the kits for the versions the project implements (Bulk Data 2.0.0, SMART 2.2.0 Backend "
             "Services).", "",
             f"Baseline: {len(out['baseline']['security_failed'])} security checks failed; Inferno "
             + ", ".join(f"{k} {v['tests']} tests" for k, v in out["baseline"]["inferno"].items()) + ".", "",
             "| Defect | Expected: project | Detected: project | Expected: Inferno | Detected: Inferno | "
             "As expected | Why |", "|---|---|---|---|---|---|---|"]
    for r in out["defects"]:
        lines.append(f"| {r['id']} {r['label']} ({', '.join(f'`{f}`' for f in r['files'])}) | "
                     f"{yes(r['expected']['project'])} | "
                     f"{yes(r['detected']['project'])} | {yes(r['expected']['inferno'])} | "
                     f"{yes(r['detected']['inferno'])} | {yes(r['as_expected'])} | {r['why']} |")
    masked = [r for r in out["defects"] if r.get("masked_by")]
    if masked:
        lines += ["", "Masked: " + "; ".join(f"{r['id']} by {r['masked_by']}" for r in masked) + "."]
    lines += ["", "## What detected each defect", ""]
    for r in out["defects"]:
        lines.append(f"- **{r['id']}**: project: " + ("; ".join(r["security_failed"][:4]) or "nothing")
                     + ". Inferno: " + ("; ".join(t.split("-")[-1] for ts in r["inferno_failed"].values()
                                                   for t in ts[:4]) or "nothing") + ".")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
