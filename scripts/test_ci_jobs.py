"""Offline tests of the CI workflow (item 13.4): that dividing it into jobs lost no check, what a change
may skip, the files handed between jobs and the one result. They read the workflow; they do not run it."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_jobs  # noqa: E402

TEXT = (ROOT / ".github/workflows/ci.yml").read_text()
WORKFLOW = yaml.safe_load(TEXT)
JOBS = WORKFLOW["jobs"]
ACTION = yaml.safe_load((ROOT / ".github/actions/stack/action.yml").read_text())["runs"]["steps"]
CACHE = "actions/cache@v6"

# What the single job of v3.10.0 ran, by make target.
BEFORE = """fhir-reference-test fhir-reference-audit-test fhir-reference-regression-test fhir-reference-history-test up fhir-up
seed pbm synthea ingest slot-drill dbt conformance fhir-publish fhir-reference-audit fhir-api-check fhir-provider-api-check
fhir-security-check fhir-prior-auth-check fhir-failure-check fhir-reference-profiles traceability cdc-check fhir-publish-check
dq-archive-test evidence-test fhir-validate-test names-test change-batch-test dq-snapshot dq-history dashboard-up
dq-check""".split()
VALIDATED = {"carin-bb", "pdex", "provider-access", "payer-to-payer", "prior-auth"}
HEAVY = {"data", "provider-api", "prior-auth", "validation"}


def state(job):
    return next((s.get("with", {}).get("state", "tools") for s in JOBS[job]["steps"] if s.get("uses") == "./.github/actions/stack"), None)


def runs(condition, job):
    """Whether a step of the action runs in a job. Only the forms the action uses."""
    if condition is None:
        return True
    text = re.sub(r"inputs\.state", repr(state(job)), condition.replace("&&", " and ").replace("||", " or "))
    return bool(eval(re.sub(r"github\.job", repr(job), text), {"__builtins__": {}}))  # noqa: S307 (the repository's own file)


def steps(job):
    """A job's steps, with the action's in their place."""
    for step in JOBS[job]["steps"]:
        if step.get("uses") == "./.github/actions/stack":
            yield from (s for s in ACTION if runs(s.get("if"), job))
        else:
            yield step


def targets(job):
    """The make targets a job runs, in order."""
    found = []
    for step in steps(job):
        for line in step.get("run", "").splitlines():
            # What the action does only for the jobs with servers.
            if line.strip().startswith("make ") and not (line.startswith("  ") and state(job) != "fhir"):
                found += [t for t in line.split()[1:] if re.fullmatch(r"[a-z][a-z0-9-]+", t)]
    return found


class WorkflowTests(unittest.TestCase):
    def test_every_check_still_runs(self):
        everything = {t for job in JOBS for t in targets(job)}
        self.assertEqual(set(BEFORE) - everything, set())
        for target in ("security-contract-test", "security-contract-mutations", "synthea-timezone-test", "reset-test",
                       "sql-lambda-test", "ci-test"):
            self.assertIn(target, targets("offline"))
        # Twice each, as before: the first build and after the change batch.
        self.assertEqual([targets("data").count(t) for t in ("dbt", "fhir-reference-audit")], [2, 2])

    def test_every_guide_is_still_validated(self):
        makefile = (ROOT / "Makefile").read_text()
        validated = []
        for job in JOBS:
            for target in targets(job):
                if recipe := re.search(rf"^{target}:.*\n\t\$\(PY\) fhir/validate\.py --ig ((?:[a-z-]+ )+?)--", makefile, re.M):
                    self.assertIn("--tx https://tx.fhir.org", makefile[recipe.start():].split("\n")[1])
                    validated += recipe[1].split()
        self.assertEqual((set(validated), len(validated)), (VALIDATED, 5))

    def test_the_order_the_checks_depend_on(self):
        for job, order in {
                "data": ["up", "seed", "ingest", "slot-drill", "dbt", "fhir-publish", "fhir-api-check", "cdc-check", "fhir-publish-check"],
                "provider-api": ["dbt", "fhir-publish", "fhir-provider-api-check", "fhir-security-check", "fhir-validate-p2p"],
                "prior-auth": ["dbt", "fhir-publish", "fhir-prior-auth-check", "fhir-failure-check", "fhir-validate-prior-auth"],
                "validation": ["dbt", "fhir-validate-gold"],
                "closing": ["up", "traceability", "dq-snapshot", "dq-history", "dashboard-up", "dq-check"]}.items():
            with self.subTest(job=job):
                found = targets(job)
                positions = [found.index(t) for t in order]
                self.assertEqual(positions, sorted(positions))
        self.assertNotIn("slot-drill", targets("provider-api") + targets("prior-auth") + targets("validation"))
        self.assertNotIn("fhir-up", targets("validation"))

    def test_a_failure_of_the_generator_in_the_background_stops_the_job(self):
        """The step itself, with a stand-in for make."""
        step = next(s for s in ACTION if s.get("name") == "Start the services and generate the data")
        for state_, failing, code, called in (
                ("fhir", "", 0, {"synthea", "up", "fhir-up", "seed pbm"}), ("lakehouse", "", 0, {"synthea", "up", "seed pbm"}),
                ("fhir", "synthea", 1, {"synthea", "up", "fhir-up", "seed pbm"}), ("fhir", "up", 1, None)):
            with self.subTest(state=state_, failing=failing), tempfile.TemporaryDirectory() as temp:
                make = Path(temp) / "make"
                make.write_text(f'#!/bin/sh\necho "$*" >> {temp}/calls\n[ "$*" != "$FAILING" ]\n')
                make.chmod(0o755)
                done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]], capture_output=True,
                                      env={"PATH": f"{temp}:/usr/bin:/bin", "RUNNER_TEMP": temp, "STATE": state_, "FAILING": failing})
                self.assertEqual(done.returncode, code, done.stderr)
                if called:
                    self.assertEqual(set((Path(temp) / "calls").read_text().splitlines()), called)

    def test_no_new_permission_trigger_or_failure_let_through(self):
        self.assertEqual(WORKFLOW["permissions"], {"contents": "read", "actions": "read"})
        self.assertFalse([j for j, job in JOBS.items() if "permissions" in job or "secrets" in str(job)])
        self.assertEqual(set(WORKFLOW[True]), {"push", "pull_request", "workflow_dispatch"})   # YAML reads `on` as true
        self.assertEqual(WORKFLOW[True]["push"], {"branches": ["main"]})
        self.assertIsNone(WORKFLOW[True]["pull_request"])   # no paths: the result is always reported
        self.assertNotIn("continue-on-error", TEXT + str(ACTION))
        for job in JOBS.values():
            self.assertTrue(job["timeout-minutes"] <= 30 and job["runs-on"] == "ubuntu-24.04")

    def test_only_a_pull_requests_runs_are_cancelled(self):
        concurrency = WORKFLOW["concurrency"]
        self.assertEqual(concurrency["cancel-in-progress"], "${{ github.event_name == 'pull_request' }}")
        self.assertIn("github.event_name == 'pull_request' && github.ref || github.run_id", concurrency["group"])

    def test_the_result_waits_for_every_job(self):
        self.assertEqual(set(JOBS["pipeline"]["needs"]), set(JOBS) - {"pipeline"})
        self.assertEqual(JOBS["pipeline"]["if"], "always()")
        self.assertEqual(set(JOBS["closing"]["needs"]), HEAVY | {"scope"})
        for job in HEAVY:
            self.assertEqual((JOBS[job]["needs"], JOBS[job]["if"]), ("scope", "needs.scope.outputs.full == 'true'"))
        self.assertNotIn("if", JOBS["offline"])

    def test_the_reports_of_the_run(self):
        """The final artifact has what the jobs hand over, and each report comes from one job."""
        final = next(s for s in JOBS["closing"]["steps"] if s.get("with", {}).get("name") == "reports")["with"]["path"].split()
        own = {"data/traceability.md", "data/traceability.json", "data/quality_snapshot.json", "data/quality_check.json"}
        given = [p for patterns in ci_jobs.REPORTS.values() for p in patterns]
        self.assertEqual(len(given), len(set(given)))
        merged = {p.replace("publish_check_*", "publish_check*") for p in given} - {"data/fhir_publish_check.json"}
        self.assertEqual({p.rstrip("/") for p in final}, merged | own)
        self.assertEqual(set(ci_jobs.REPORTS), HEAVY)
        for job in HEAVY:
            self.assertEqual([s["with"]["name"] for s in JOBS[job]["steps"] if "upload" in s.get("uses", "")], [f"job-{job}"])
            self.assertIn(f"pack {job} {job}.tar", str(JOBS[job]["steps"]))


class ScopeTests(unittest.TestCase):
    def test_what_may_skip_the_heavy_jobs(self):
        for full, changed in (
                (False, ["README.md", "docs/adr/0013.md"]), (False, ["security/contract/policy.py"]), (False, ["fhir/test_x.py"]),
                (True, ["README.md", "fhir/publish.py"]), (True, ["docs/traceability/requirements.csv"]), (True, ["Makefile"]),
                (True, ["dbt/models/schema.md"]), (True, [".github/workflows/ci.yml"]), (True, ["scripts/ci_jobs.py"]),
                (True, ["requirements.txt"]), (True, ["something/new.py"]), (True, []), (True, None)):
            with self.subTest(changed=changed):
                self.assertEqual(ci_jobs.scope("pull_request", changed), full)
        for event in ("push", "workflow_dispatch", ""):
            self.assertTrue(ci_jobs.scope(event, ["README.md"]))

    def test_no_heavy_step_reads_a_light_file(self):
        """No program outside the list names a file of it, apart from the workflow's own offline job."""
        light = [p for p in subprocess.run(["git", "ls-files", "security", "scripts", "fhir"], cwd=ROOT, capture_output=True,
                                           text=True).stdout.split() if ci_jobs.is_light(p) and p.endswith((".py", ".sh"))]
        names = {Path(p).stem for p in light if p.startswith(("scripts/", "fhir/"))}
        for path in [*ROOT.glob("scripts/*.py"), *ROOT.glob("fhir/*.py"), *ROOT.glob("ingestion/*.py"), *ROOT.glob("scripts/*.sh")]:
            if not ci_jobs.is_light(str(path.relative_to(ROOT))) and path.name != "ci_jobs.py":
                imported = set(re.findall(r"^\s*(?:import|from) (\w+)", path.read_text(), re.M))
                self.assertEqual(imported & names, set(), path)
                self.assertNotIn("security/contract", path.read_text(), path)

    def test_changes_of_a_merge(self):
        with tempfile.TemporaryDirectory() as temp:
            def git(*args):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=temp, check=True,
                               capture_output=True)
            for name in ("a.md", "b.py"):
                (Path(temp) / name).write_text(name * 50)
            git("init", "-q", "-b", "main")
            git("add", "."), git("commit", "-qm", "1"), git("checkout", "-qb", "change")
            git("mv", "b.py", "b.md"), git("commit", "-qam", "2")
            git("checkout", "-q", "main"), git("commit", "-q", "--allow-empty", "-m", "3")
            with patch.object(ci_jobs, "ROOT", Path(temp)):
                self.assertEqual(ci_jobs.changed_files(), [])
                git("merge", "-q", "--no-ff", "-m", "4", "change")
                self.assertEqual(sorted(ci_jobs.changed_files()), ["b.md", "b.py"])
                git("checkout", "-q", "HEAD^1^1")
                self.assertIsNone(ci_jobs.changed_files())


class ResultTests(unittest.TestCase):
    def needs(self, full="true", **results):
        needs = {job: {"result": "success", "outputs": {}} for job in JOBS if job != "pipeline"}
        needs["scope"]["outputs"] = {"full": full}
        if full == "false":
            for job in HEAVY | {"closing"}:
                needs[job]["result"] = "skipped"
        for job, value in results.items():
            needs[job.replace("_", "-")]["result"] = value
        return ci_jobs.result(needs)

    def test_result(self):
        self.assertEqual((self.needs(), self.needs("false")), ([], []))
        for job in ("data", "provider_api", "prior_auth", "validation", "closing", "offline", "scope"):
            for value in ("failure", "cancelled", "skipped"):
                with self.subTest(job=job, value=value):
                    self.assertTrue(self.needs(**{job: value}))
        self.assertTrue(self.needs("false", offline="skipped"))
        self.assertTrue(self.needs("false", data="failure"))
        self.assertTrue(self.needs(""))
        self.assertTrue(ci_jobs.result({}))

    def test_command(self):
        for result, code in (("success", 0), ("failure", 1)):
            needs = {j: {"result": result, "outputs": {"full": "true"}} for j in ("scope", "offline", "data")}
            done = subprocess.run([sys.executable, "scripts/ci_jobs.py", "result"], cwd=ROOT, capture_output=True,
                                  env=os.environ | {"NEEDS": json.dumps(needs)})
            self.assertEqual(done.returncode, code)


class HandOverTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name)
        (self.top / "jobs").mkdir()
        # Stands in for the catalog's container: the dump is a text, and restoring checks it.
        self.fake = self.top / "postgres.py"
        self.fake.write_text("import sys\n"
                             "if 'pg_dump' in sys.argv: print('catalog')\n"
                             "else: sys.exit(sys.stdin.read() != 'catalog\\n')\n")
        patcher = patch.object(ci_jobs, "POSTGRES", [sys.executable, str(self.fake)])
        patcher.start()
        self.addCleanup(patcher.stop)

    def fill(self, job):
        root = self.top / job
        for pattern in ci_jobs.REPORTS[job] + ["data/lakehouse/a/b.parquet", "data/fhir_auth/keys/k.pem", "data/other.json"]:
            path = root / pattern.replace("*", "x")
            if not Path(pattern).suffix:
                path = path / "f.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(job)
        return root

    def hand_over(self):
        for job in ci_jobs.REPORTS:
            (self.top / "jobs" / f"job-{job}").mkdir(exist_ok=True)
            ci_jobs.pack(job, self.top / "jobs" / f"job-{job}" / f"{job}.tar", self.fill(job))
        return self.top / "closing"

    def test_everything_arrives(self):
        closing = self.hand_over()
        closing.mkdir()
        ci_jobs.unpack(self.top / "jobs", closing)
        for job in ci_jobs.REPORTS:
            self.assertEqual(ci_jobs.missing(closing, job), [])
        self.assertEqual((closing / "data/fhir_security.json").read_text(), "provider-api")
        self.assertTrue((closing / "data/lakehouse/a/b.parquet").exists())
        self.assertFalse((closing / "data/fhir_auth").exists())   # no key leaves its job
        self.assertFalse((closing / "data/other.json").exists())

    def test_what_is_missing_is_an_error_after_restoring_the_rest(self):
        closing = self.hand_over()
        closing.mkdir()
        (self.top / "jobs/job-validation/validation.tar").unlink()
        with self.assertRaisesRegex(ci_jobs.JobError, "nothing from validation"):
            ci_jobs.unpack(self.top / "jobs", closing)
        self.assertTrue((closing / "data/fhir_prior_auth.json").exists())

    def test_a_report_a_job_did_not_write(self):
        self.hand_over()
        root = self.top / "prior-auth"
        (root / "data/fhir_failure.json").unlink()
        ci_jobs.pack("prior-auth", self.top / "jobs/job-prior-auth/prior-auth.tar", root)
        (self.top / "closing").mkdir()
        with self.assertRaisesRegex(ci_jobs.JobError, "prior-auth did not hand over data/fhir_failure.json"):
            ci_jobs.unpack(self.top / "jobs", self.top / "closing")

    def test_a_catalog_that_was_not_dumped(self):
        self.fake.write_text("import sys; print('part of it'); sys.exit(1)")
        self.hand_over()
        (self.top / "closing").mkdir()
        with self.assertRaisesRegex(ci_jobs.JobError, "no lakehouse catalog"):
            ci_jobs.unpack(self.top / "jobs", self.top / "closing")


if __name__ == "__main__":
    unittest.main(verbosity=2)
