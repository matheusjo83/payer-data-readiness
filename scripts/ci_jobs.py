"""What the jobs of the CI workflow share (item 13.4): which of them a change needs, the files they
hand to the closing job, and the run's one result.

    python scripts/ci_jobs.py scope                 the jobs this run needs (writes GITHUB_OUTPUT)
    python scripts/ci_jobs.py pack JOB FILE         a job's reports; with the lakehouse, for the job `data`
    python scripts/ci_jobs.py unpack DIR            every job's files, back in their places
    python scripts/ci_jobs.py result                fails unless every job that had to run succeeded

Only a pull request can need less than everything, and only when every file it changes is on the short
list below. Whatever the list does not know, and any doubt, runs everything. Runs of main and runs
started by hand are always complete.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Files no step of the heavy jobs reads. Prose, and code that only the offline checks execute.
LIGHT = [r"[^/]+\.md", r"docs/.+\.(md|png|svg)", r"security/.+", r"scripts/test_[^/]+\.py", r"fhir/test_[^/]+\.py",
         r"scripts/reset_data\.sh"]

# Each report belongs to the one job whose checks write it: another job may have a file of the same
# name (every job that publishes writes the publication's), which is not the one to keep.
REPORTS = {
    "data": ["data/sof_conformance.json", "data/slot_drill.json", "data/fhir_publish.json",
             "data/fhir_publish_provider.json", "data/fhir_publish_check.json", "data/fhir_publish_check_*.json",
             "data/fhir_reference_integrity_*.json", "data/fhir_reference_integrity", "data/fhir_reference_audit",
             "data/fhir_api.json", "data/cdc_reconcile.json", "data/dbt_run_results.json", "dbt/target/run_results.json"],
    "provider-api": ["data/fhir_provider_api.json", "data/fhir_provider_api/messages", "data/fhir_security.json",
                     "data/fhir_validation_payer-to-payer/summary.json", "data/fhir_validation_payer-to-payer/validator.log"],
    "prior-auth": ["data/fhir_prior_auth.json", "data/fhir_prior_auth", "data/fhir_failure.json",
                   "data/fhir_validation_prior-auth/summary.json", "data/fhir_validation_prior-auth/validator.log"],
    "validation": ["data/fhir_reference_profiles.json",
                   *(f"data/fhir_validation_{ig}/{name}" for ig in ("carin-bb", "pdex", "provider-access")
                     for name in ("summary.json", "validator.log"))],
}
# May be absent from a run in which everything passed.
OPTIONAL = {"data/fhir_reference_integrity", "data/fhir_publish_check_*.json"}
# What the closing job needs besides: the lakehouse the quality history reads, and how its data was generated.
CATALOG = "data/lakehouse_catalog.dump"
STATE = ["data/lakehouse", CATALOG, "data/generation", "data/synthea/settings.json"]
POSTGRES = ["docker", "compose", "exec", "-T", "lakehouse-catalog"]


class JobError(Exception):
    pass


def is_light(path: str) -> bool:
    return any(re.fullmatch(p, path) for p in LIGHT)


def scope(event: str, changed: list[str] | None) -> bool:
    """Whether the heavy jobs must run. CHANGED is None when the changes could not be listed."""
    return event != "pull_request" or not changed or not all(is_light(p) for p in changed)


def changed_files() -> list[str] | None:
    """A pull request is checked out as its merge into the base: the first parent is the base. Both
    names of a renamed file count."""
    done = subprocess.run(["git", "diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True)
    return [p for p in done.stdout.split("\0") if p] if done.returncode == 0 else None


def found(root: Path, pattern: str) -> list[Path]:
    return sorted(root.glob(pattern))


def missing(root: Path, job: str) -> list[str]:
    return [p for p in REPORTS[job] if p not in OPTIONAL and not found(root, p)]


def pack(job: str, target: Path, root: Path = ROOT) -> list[str]:
    """Write what the job has, also after a failure: that is when the reports are read. For the closing
    job, a missing file is an error there."""
    patterns = REPORTS[job] + (STATE if job == "data" else [])
    if job == "data":
        with (root / CATALOG).open("wb") as f:
            if subprocess.run([*POSTGRES, "pg_dump", "-U", "lakehouse", "-Fc", "lakehouse"], cwd=root, stdout=f).returncode:
                f.truncate(0)
        if not (root / CATALOG).stat().st_size:
            (root / CATALOG).unlink()
    names = [str(p.relative_to(root)) for pattern in patterns for p in found(root, pattern)]
    with tarfile.open(target, "w") as tar:
        for name in names:
            tar.add(root / name, arcname=name)
    return names


def unpack(directory: Path, root: Path = ROOT) -> None:
    """Restore every job's files, whatever there is, and then fail if something is missing."""
    problems = []
    for job in REPORTS:
        archive = next(iter(sorted(directory.glob(f"**/{job}.tar"))), None)
        if archive is None:
            problems.append(f"nothing from {job}")
            continue
        with tarfile.open(archive) as tar:
            tar.extractall(root, filter="data")
        problems += [f"{job} did not hand over {p}" for p in missing(root, job)]
    dump = root / CATALOG
    if not dump.is_file():
        problems.append("no lakehouse catalog")
    else:
        with dump.open("rb") as f:
            if subprocess.run([*POSTGRES, "pg_restore", "-U", "lakehouse", "--exit-on-error", "-d", "lakehouse"], cwd=root,
                              stdin=f).returncode:
                problems.append("the lakehouse catalog was not restored")
    if problems:
        raise JobError("; ".join(problems))


def result(needs: dict) -> list[str]:
    """What is wrong with the run. A skipped job is right only if the scope said so."""
    said = (needs.get("scope", {}).get("outputs") or {}).get("full")
    if needs.get("scope", {}).get("result") != "success" or said not in ("true", "false"):
        return ["the scope of the run is not known"]
    allowed = {"success"} if said == "true" else {"success", "skipped"}
    problems = [f"{job}: {n['result']}" for job, n in needs.items() if n["result"] not in allowed]
    if needs.get("offline", {}).get("result") != "success":
        problems.append("the offline checks did not succeed")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("scope")
    sub.add_parser("result")
    p = sub.add_parser("pack")
    p.add_argument("job", choices=sorted(REPORTS))
    p.add_argument("file", type=Path)
    sub.add_parser("unpack").add_argument("directory", type=Path)
    args = ap.parse_args()
    if args.command == "scope":
        event = os.environ.get("GITHUB_EVENT_NAME", "")
        changed = changed_files() if event == "pull_request" else None
        full = scope(event, changed)
        why = [p for p in changed or [] if not is_light(p)]
        print("Every job runs" + (f": {', '.join(why[:5])}" if why else "") if full else
              f"Only the offline checks: nothing in the {len(changed)} changed files is read by the other jobs")
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"full={'true' if full else 'false'}\n")
    elif args.command == "pack":
        print("\n".join(pack(args.job, args.file)) or "Nothing to hand over")
    elif args.command == "unpack":
        try:
            unpack(args.directory)
        except JobError as e:
            print(f"Not complete: {e}", file=sys.stderr)
            return 1
    else:
        problems = result(json.loads(os.environ["NEEDS"]))
        print("\n".join(problems) or "Every job that had to run succeeded")
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
