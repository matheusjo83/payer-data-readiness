"""Do the tests notice a broken rule? Plants the defects of fixtures/mutations.json, one at a time,
in a temporary copy of the contract, and runs its tests and controls there. Offline.

    python security/contract/mutation_check.py [--report FILE] [--only ID ...] [--all-failures]

A mutation counts as detected only if the tests ran and failed on the copy. A survivor listed in
`equivalent` needs its reason there, and still counts as a survivor in the gross rate.

Each run stops at the first test that fails, which is enough to know. With --all-failures it goes on,
and the report lists every test and control that notices the defect."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from os import cpu_count
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTS = {f"{name}.py": f"test_{name}.py" for name in ("policy", "collect", "versions", "sources", "verify", "scan", "observe")}


def run(mutation: dict | None, test: str, failfast: bool = True) -> dict:
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "contract"
        shutil.copytree(HERE, copy, ignore=shutil.ignore_patterns("__pycache__"))
        if mutation:
            path = copy / mutation["file"]
            text = path.read_text()
            if mutation["find"] not in text or mutation["find"] == mutation["replace"]:
                raise SystemExit(f"{mutation['id']}: the text to replace is not in {mutation['file']}")
            path.write_text(text.replace(mutation["find"], mutation["replace"], 1))
        done = subprocess.run([sys.executable, "-B", str(copy / test), *(["--failfast"] if failfast else [])], capture_output=True, text=True)
    failed = sorted(set(re.findall(r"^(?:FAIL|ERROR): (\w+)", done.stderr, re.M)))
    controls = sorted(set(re.findall(r"\(control='([^']+)'\)", done.stderr)))
    ran = re.search(r"^Ran (\d+) tests?", done.stderr, re.M)
    return {"exit": done.returncode, "ran": int(ran.group(1)) if ran else 0, "tests": failed, "controls": controls}


def main() -> int:
    ap = argparse.ArgumentParser(description="Plant defects in a copy of the contract and run its tests.")
    ap.add_argument("--report", type=Path)
    ap.add_argument("--only", nargs="+", metavar="ID", help="these mutations only, while writing a test")
    ap.add_argument("--all-failures", action="store_true", help="do not stop each run at its first failure")
    args = ap.parse_args()
    listed = json.loads((HERE / "fixtures/mutations.json").read_text())
    if args.only:
        listed["mutations"] = [m for m in listed["mutations"] if m["id"] in args.only]
    clean = {test: run(None, test) for test in {TESTS[m["file"]] for m in listed["mutations"]}}
    if any(c["exit"] or not c["ran"] for c in clean.values()):
        print("The tests do not pass without a defect: nothing can be concluded.")
        return 2
    with ThreadPoolExecutor(max_workers=max(1, (cpu_count() or 2) - 2)) as pool:
        results = list(pool.map(lambda m: run(m, TESTS[m["file"]], not args.all_failures), listed["mutations"]))
    rows = []
    for m, r in zip(listed["mutations"], results):
        # A program that no longer loads runs no test: that is a bad mutation, not a detection.
        state = "survived" if not r["exit"] else "detected" if r["ran"] else "not-run"
        rows.append({"id": m["id"], "file": m["file"], "state": state, "tests": r["tests"], "controls": r["controls"]})
    count = {s: [r["id"] for r in rows if r["state"] == s] for s in ("detected", "survived", "not-run")}
    equivalent = [i for i in count["survived"] if i in listed["equivalent"]]
    total, detected = len(rows), len(count["detected"])
    report = {"total": total, "detected": detected, "survived": count["survived"], "not_run": count["not-run"],
              "equivalent": equivalent, "gross_rate": round(detected / total, 4),
              "adjusted_rate": round(detected / (total - len(equivalent)), 4), "mutations": rows}
    if args.report:
        args.report.write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "mutations"}))
    return 0 if detected + len(equivalent) == total else 1


if __name__ == "__main__":
    sys.exit(main())
