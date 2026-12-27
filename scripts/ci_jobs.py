"""What the jobs of the CI workflow share (item 13.4): which of them a change needs, the files they
hand to the closing job, and the run's one result.

    python scripts/ci_jobs.py scope                 the jobs this run needs (writes GITHUB_OUTPUT)
    python scripts/ci_jobs.py pack JOB FILE         a job's reports; with the lakehouse, for the job `data`
    python scripts/ci_jobs.py unpack DIR            every job's files, back in their places
    python scripts/ci_jobs.py result                fails unless every job that had to run succeeded

Only a pull request can need less than everything, and only when every file it changes is on the short
list below. Whatever the list does not know, and any doubt, runs everything. Runs of main and runs
started by hand are always complete. In a draft the heavy jobs are held: they start when it is marked
ready for review, and until then the run's result is a failure.
"""

import argparse
import fnmatch
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Files no step of the heavy jobs reads. Prose, and code that only the offline checks execute.
LIGHT = [r"[^/]+\.md", r"docs/.+\.(md|png|svg)"]
# File by file, each with the offline targets that test it: a new file is not on the list until somebody
# says what tests it, and runs everything. test_ci_jobs.py checks that the job `offline` runs them.
_CONTRACT = ("security-contract-test", "security-contract-mutations")
TESTED_OFFLINE = {
    **{f"security/contract/{name}": _CONTRACT for name in (
        "policy.py", "collect.py", "scan.py", "verify.py", "versions.py", "mutation_check.py", "contract.schema.json",
        # Its content is pinned in test_policy.py: a new identity changes that test too.
        "trust.json",
        "fixtures/base.json", "fixtures/canaries.cdx.json", "fixtures/controls.json", "fixtures/mutations.json",
        "test_policy.py", "test_collect.py", "test_scan.py", "test_verify.py", "test_versions.py")},
    "scripts/reset_data.sh": ("reset-test",), "scripts/test_reset_data.py": ("reset-test",),
    "scripts/test_ci_jobs.py": ("ci-test",), "scripts/test_sql_lambdas.py": ("sql-lambda-test",),
    "scripts/test_synthea_timezone.py": ("synthea-timezone-test",), "scripts/test_compare_synthea.py": ("synthea-timezone-test",),
    "scripts/test_reference_history.py": ("fhir-reference-history-test",),
    "fhir/test_reference_integrity.py": ("fhir-reference-test",), "fhir/test_reference_audit.py": ("fhir-reference-audit-test",),
    "fhir/test_reference_regression.py": ("fhir-reference-regression-test",),
}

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
MANIFEST = "ci-manifest.json"
# Every job of the workflow but the one that asks for the result.
ALWAYS = {"scope", "offline"}
POSTGRES = ["docker", "compose", "exec", "-T", "lakehouse-catalog"]


class JobError(Exception):
    pass


def is_light(path: str) -> bool:
    return path in TESTED_OFFLINE or any(re.fullmatch(p, path) for p in LIGHT)


def scope(event: str, changed: list[str] | None) -> bool:
    """Whether the heavy jobs must run. CHANGED is None when the changes could not be listed."""
    return event != "pull_request" or not changed or not all(is_light(p) for p in changed)


def held(event: str, draft: str) -> bool:
    """Whether the heavy jobs wait. A pull request that does not say it is no draft is one."""
    return event == "pull_request" and draft != "false"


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


def handed_over(job: str) -> list[str]:
    return REPORTS[job] + (STATE if job == "data" else [])


def this_run() -> dict:
    """What tells this run's files from another's. The attempt is left out: a job run again uses the
    files of the jobs that had passed."""
    return {"commit": os.environ.get("GITHUB_SHA", ""), "run": os.environ.get("GITHUB_RUN_ID", "")}


def pack(job: str, target: Path, root: Path = ROOT) -> list[str]:
    """Write what the job has, also after a failure: that is when the reports are read. For the closing
    job, a missing file is an error there. The first member lists the others with their digests."""
    patterns = handed_over(job)
    if job == "data":
        with (root / CATALOG).open("wb") as f:
            if subprocess.run([*POSTGRES, "pg_dump", "-U", "lakehouse", "-Fc", "lakehouse"], cwd=root, stdout=f).returncode:
                f.truncate(0)
        if not (root / CATALOG).stat().st_size:
            (root / CATALOG).unlink()
    names = [str(p.relative_to(root)) for pattern in patterns for p in found(root, pattern)]
    files = sorted({str(p.relative_to(root)) for name in names for p in [root / name, *(root / name).rglob("*")] if p.is_file()})
    digests = {}
    for name in files:
        with (root / name).open("rb") as f:
            digests[name] = hashlib.file_digest(f, "sha256").hexdigest()
    manifest = json.dumps({"job": job, **this_run(), "files": digests}).encode()
    with tarfile.open(target, "w") as tar:
        head = tarfile.TarInfo(MANIFEST)
        head.size = len(manifest)
        tar.addfile(head, io.BytesIO(manifest))
        for name in files:
            tar.add(root / name, arcname=name)
    return names


def check(job: str, archive: Path) -> str | None:
    """What is wrong with a job's files; None if they are this run's, whole and only the job's own."""
    try:
        with tarfile.open(archive) as tar:
            head = tar.next()
            if head is None or head.name != MANIFEST:
                return "no list of its files"
            manifest = json.load(tar.extractfile(head))
            if {k: v for k, v in manifest.items() if k != "files"} != {"job": job, **this_run()}:
                return "of another job, commit or run"
            files = dict(manifest["files"])
            for member in tar:
                if member.name == MANIFEST:
                    continue
                if not any(fnmatch.fnmatchcase(member.name, p) or fnmatch.fnmatchcase(member.name, f"{p}/*") for p in handed_over(job)):
                    return f"{member.name} is not a file the job hands over"
                if not member.isfile() or hashlib.file_digest(tar.extractfile(member), "sha256").hexdigest() != files.pop(member.name, None):
                    return f"{member.name} is not as the job wrote it"
            return f"{len(files)} files of its list are missing" if files else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError) as e:
        return f"unreadable ({type(e).__name__})"


def unpack(directory: Path, root: Path = ROOT) -> None:
    """Restore every job's files, whatever there is, and then fail if something is missing."""
    problems = []
    for job in REPORTS:
        archive = next(iter(sorted(directory.glob(f"**/{job}.tar"))), None)
        if archive is None:
            problems.append(f"nothing from {job}")
            continue
        # Nothing of an archive with a problem is used, not even for the reports.
        if problem := check(job, archive):
            problems.append(f"{job}: {problem}")
            continue
        with tarfile.open(archive) as tar:
            tar.extractall(root, members=[m for m in tar if m.name != MANIFEST], filter="data")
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
    """What is wrong with the run. Every job has to be here, and a skipped one is right only if the
    scope said so: a job that is not in `needs` was not waited for."""
    expected = ALWAYS | set(REPORTS) | {"closing"}
    if set(needs) != expected:
        return [f"{job}: not among the jobs waited for" for job in sorted(expected - set(needs))] + \
            [f"{job}: not a job this program knows" for job in sorted(set(needs) - expected)]
    said = needs["scope"].get("outputs") or {}
    if needs["scope"].get("result") != "success" or said.get("full") not in ("true", "false") or said.get("held") not in ("true", "false"):
        return ["the scope of the run is not known"]
    # What each job must have done: exactly this, so that a job that ran against the scope is noticed too.
    heavy = "success" if (said["full"], said["held"]) == ("true", "false") else "skipped"
    problems = [f"{job}: {n.get('result')}, not {want}" for job, n in needs.items()
                if n.get("result") != (want := "success" if job in ALWAYS else heavy)]
    if (said["full"], said["held"]) == ("true", "true"):
        problems.append("a draft: the heavy jobs this change needs are held until it is marked ready for review")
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
        full, wait = scope(event, changed), held(event, os.environ.get("DRAFT", ""))
        why = [p for p in changed or [] if not is_light(p)]
        print("Every job runs" + (f": {', '.join(why[:5])}" if why else "") if full else
              f"Only the offline checks: nothing in the {len(changed)} changed files is read by the other jobs")
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"full={'true' if full else 'false'}\nheld={'true' if wait else 'false'}\n")
        if full and wait:
            print("Held: this is a draft. They run when it is marked ready for review")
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
