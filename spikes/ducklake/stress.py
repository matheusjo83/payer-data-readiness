"""DuckLake commit conflicts under dbt's parallel models (item 11.4, a spike).

One local 1x benchmark of four (2026-11-30) failed in dbt_rebuild: DuckLake could not commit a
model ("duplicate key value violates unique constraint ducklake_snapshot_pkey") after its 10
retries. dbt runs 4 models at once (threads: 4) against one catalog. This runs `dbt run` again and
again on the built 1x lakehouse and counts the runs that fail on a commit conflict, first as
configured (since the close-out of item 11.4, 100 retries of ducklake_max_retry_count), then with
DuckLake's default of 10 retries, and with one thread only if the configuration still conflicts.

Usage (after make dbt): python spikes/ducklake/stress.py [--runs 20]
Writes data/ducklake_stress.json.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DBT = shutil.which("dbt") or str(Path(sys.executable).parent / "dbt")
CONFLICT = re.compile(r"ducklake_snapshot_pkey|[Cc]onflict|Failed to commit DuckLake transaction")


def profiles(threads: int, retries: int | None) -> Path:
    """A copy of dbt/profiles.yml with these threads and, if given, DuckLake's retry count."""
    text = (ROOT / "dbt" / "profiles.yml").read_text()
    text = re.sub(r"threads: \d+", f"threads: {threads}", text)
    if retries is not None and "ducklake_max_retry_count:" in text:
        text = re.sub(r"ducklake_max_retry_count: \d+", f"ducklake_max_retry_count: {retries}", text)
    elif retries is not None:
        text = text.replace("      threads:", f"      settings:\n        ducklake_max_retry_count: {retries}\n"
                                               "      threads:", 1)
    out = Path(tempfile.mkdtemp(prefix="dbt-profiles-"))
    (out / "profiles.yml").write_text(text)
    return out


def series(name: str, runs: int, threads: int, retries: int | None) -> dict:
    prof = profiles(threads, retries)
    results = []
    for i in range(runs):
        started = time.time()
        proc = subprocess.run([DBT, "run", "--profiles-dir", str(prof)], cwd=ROOT / "dbt", capture_output=True,
                              text=True)
        out = proc.stdout + proc.stderr
        conflict = bool(CONFLICT.search(out)) and proc.returncode != 0
        results.append({"run": i + 1, "exit": proc.returncode, "seconds": round(time.time() - started, 1),
                        "conflict": conflict,
                        "error": None if proc.returncode == 0 else
                        "\n".join(line for line in out.splitlines() if "rror" in line)[-600:]})
        print(f"{name} {i + 1}/{runs}: exit {proc.returncode}{' CONFLICT' if conflict else ''} "
              f"{results[-1]['seconds']} s", flush=True)
    secs = sorted(r["seconds"] for r in results)
    return {"series": name, "threads": threads, "ducklake_max_retry_count": retries, "runs": runs,
            "failed": sum(r["exit"] != 0 for r in results), "conflicts": sum(r["conflict"] for r in results),
            "median_seconds": secs[len(secs) // 2], "results": results}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=20)
    args = ap.parse_args()
    # Since item 11.4's close-out the profile sets 100 retries; DuckLake's default (10) is run too,
    # as the comparison, and one thread only if the configuration still conflicts.
    out = [series("as configured (4 threads, 100 retries)", args.runs, 4, None),
           series("DuckLake's default (4 threads, 10 retries)", args.runs, 4, 10)]
    if out[0]["conflicts"]:
        out.append(series("one thread", args.runs, 1, None))
    (ROOT / "data" / "ducklake_stress.json").write_text(json.dumps(out, indent=1))
    for s in out:
        print(f"{s['series']}: {s['conflicts']} conflicts, {s['failed']} failed of {s['runs']}, "
              f"median {s['median_seconds']} s")


if __name__ == "__main__":
    main()
