"""Offline tests of the CI workflow (item 13.4): that dividing it into jobs lost no check, what a change
may skip, the files handed between jobs and the one result. They read the workflow; they do not run it."""

import io
import json
import os
import re
import subprocess
import sys
import tarfile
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
USES = re.compile(r"^\s*(?:- )?uses: (\S+)(.*)$", re.M)

# What the single job of v3.10.0 ran, by make target.
BEFORE = """fhir-reference-test fhir-reference-audit-test fhir-reference-regression-test fhir-reference-history-test up fhir-up
seed pbm synthea ingest slot-drill dbt conformance fhir-publish fhir-reference-audit fhir-api-check fhir-provider-api-check
fhir-security-check fhir-prior-auth-check fhir-failure-check fhir-reference-profiles traceability cdc-check fhir-publish-check
dq-archive-test evidence-test fhir-validate-test names-test change-batch-test dq-snapshot dq-history dashboard-up
dq-check""".split()
VALIDATED = {"carin-bb", "pdex", "provider-access", "payer-to-payer", "prior-auth"}
HEAVY = {"data", "provider-api", "prior-auth", "validation"}
HELD = HEAVY | {"synthea", "campaign", "closing"}
TX = "https://tx.fhir.org"
CONDITION = "needs.scope.outputs.full == 'true' && needs.scope.outputs.held == 'false'"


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
        # The generator runs in a container, in a job of its own.
        self.assertEqual(set(BEFORE) - everything, {"synthea"})
        self.assertEqual([j for j in JOBS for t in targets(j) if t == "synthea-isolated"], ["synthea"])
        for target in ("security-contract-test", "security-contract-mutations", "synthea-timezone-test", "reset-test",
                       "sql-lambda-test", "ci-test", "dq-report-test"):
            self.assertIn(target, targets("offline"))
        # Twice each, as before: the first build and after the change batch.
        self.assertEqual([targets("data").count(t) for t in ("dbt", "fhir-reference-audit")], [2, 2])

    def test_every_guide_is_still_validated(self):
        makefile = (ROOT / "Makefile").read_text()
        validated = []
        for job in JOBS:
            for target in targets(job):
                if recipe := re.search(rf"^{target}:.*\n\t\$\(PY\) fhir/validate\.py --ig ((?:[a-z-]+ )+?)--", makefile, re.M):
                    self.assertIn("--tx $(FHIR_TX)", makefile[recipe.start():].split("\n")[1])
                    validated += recipe[1].split()
        self.assertEqual((set(validated), len(validated)), (VALIDATED, 5))

    def test_the_order_the_checks_depend_on(self):
        for job, order in {
                "data": ["up", "seed", "ingest", "slot-drill", "dbt", "fhir-publish", "fhir-api-check", "cdc-check", "fhir-publish-check"],
                "provider-api": ["dbt", "fhir-publish", "fhir-provider-api-check", "fhir-security-check", "fhir-validate-p2p"],
                "prior-auth": ["dbt", "fhir-publish", "fhir-prior-auth-check", "fhir-failure-check", "fhir-validate-prior-auth"],
                "validation": ["dbt", "fhir-validate-gold"],
                "closing": ["up", "traceability", "dq-snapshot", "dq-fetch", "dq-history", "dq-report", "dashboard-up", "dq-check"]}.items():
            with self.subTest(job=job):
                found = targets(job)
                positions = [found.index(t) for t in order]
                self.assertEqual(positions, sorted(positions))
        self.assertNotIn("slot-drill", targets("provider-api") + targets("prior-auth") + targets("validation"))
        self.assertNotIn("fhir-up", targets("validation"))

    def test_a_failure_of_a_service_or_generator_stops_the_job(self):
        """The step itself, with a stand-in for make."""
        step = next(s for s in ACTION if s.get("name") == "Start the services and generate the data")
        for state_, failing, code, called in (
                ("fhir", "", 0, {"up", "fhir-up", "seed pbm"}), ("lakehouse", "", 0, {"up", "seed pbm"}),
                ("fhir", "seed pbm", 1, {"up", "fhir-up", "seed pbm"}), ("fhir", "up", 1, None)):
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
        # No paths: the result is always reported. The usual events, and the end of a draft.
        self.assertEqual(WORKFLOW[True]["pull_request"], {"types": ["opened", "synchronize", "reopened", "ready_for_review"]})
        self.assertNotIn("continue-on-error", TEXT + str(ACTION))
        for name, job in JOBS.items():      # only the job that compiles DuckDB, when the cache does not have it, may take longer
            self.assertTrue(job["timeout-minutes"] <= (90 if name == "wheels" else 30) and job["runs-on"] == "ubuntu-24.04")

    def test_actions_are_pinned(self):
        """By commit, with the version in a comment, and one version of each in these files."""
        seen = {}
        for path in [*sorted((ROOT / ".github/workflows").iterdir()), *sorted((ROOT / ".github/actions").glob("*/action.yml"))]:
            for uses, comment in USES.findall(path.read_text()):
                if uses.startswith("./"):
                    continue
                self.assertRegex(uses, r"^actions/[a-z/-]+@[0-9a-f]{40}$")
                self.assertRegex(comment, r"^ # v\d+\.\d+\.\d+$")
                action, _, commit = uses.partition("@")
                self.assertEqual(seen.setdefault("/".join(action.split("/")[:2]), (commit, comment)), (commit, comment))
        self.assertEqual(len(seen), 5)

    def test_no_checkout_keeps_the_token(self):
        for path in sorted((ROOT / ".github/workflows").iterdir()):
            for job in yaml.safe_load(path.read_text())["jobs"].values():
                for step in job["steps"]:
                    if step.get("uses", "").startswith("actions/checkout@"):
                        self.assertIs(step["with"]["persist-credentials"], False)

    def test_a_draft_runs_no_server_or_generator(self):
        """Neither here nor in the benchmark, the other workflow that a change of the pipeline starts."""
        for job in HELD:
            self.assertIn("needs.scope.outputs.held == 'false'", JOBS[job]["if"])
        self.assertEqual({t for job in ("scope", "wheels", "offline", "inputs", "pipeline") for t in targets(job)} &
                         {"up", "fhir-up", "synthea", "synthea-isolated", "seed", "ingest", "dbt", "fhir-publish", "dashboard-up"}, set())
        for path in sorted((ROOT / ".github/workflows").iterdir()):
            workflow = yaml.safe_load(path.read_text())
            if path.name == "scale.yml":    # only by hand: no event starts a campaign
                self.assertEqual(set(workflow[True]), {"workflow_dispatch"})
            elif path.name != "ci.yml" and "pull_request" in workflow[True]:
                self.assertIn("ready_for_review", workflow[True]["pull_request"]["types"])
                for job in workflow["jobs"].values():
                    self.assertEqual(job["if"], "github.event_name != 'pull_request' || github.event.pull_request.draft == false")

    def test_only_a_pull_requests_runs_are_cancelled(self):
        concurrency = WORKFLOW["concurrency"]
        self.assertEqual(concurrency["cancel-in-progress"], "${{ github.event_name == 'pull_request' }}")
        self.assertIn("github.event_name == 'pull_request' && github.ref || github.run_id", concurrency["group"])

    def test_the_result_waits_for_every_job(self):
        self.assertEqual(set(JOBS["pipeline"]["needs"]), set(JOBS) - {"pipeline"})
        self.assertEqual(set(JOBS) - {"pipeline"}, ci_jobs.ALWAYS | set(ci_jobs.REPORTS) | ci_jobs.HEAVY)
        self.assertEqual(set(ci_jobs.REPORTS) | ci_jobs.HEAVY, HELD)
        self.assertEqual(JOBS["pipeline"]["if"], "always()")
        self.assertEqual(set(JOBS["closing"]["needs"]), HEAVY | {"scope"})
        for job in HEAVY:
            self.assertEqual((JOBS[job]["needs"], JOBS[job]["if"]), (["scope", "inputs", "synthea"], CONDITION))
        for job in ("synthea", "campaign"):
            self.assertEqual((JOBS[job]["needs"], JOBS[job]["if"]), (["scope", "wheels"], CONDITION))
        self.assertNotIn("if", JOBS["offline"])
        self.assertNotIn("if", JOBS["inputs"])
        # The packages built from source come first: every other job installs them.
        self.assertNotIn("needs", JOBS["wheels"])
        self.assertEqual((JOBS["offline"]["needs"], JOBS["inputs"]["needs"]), ("wheels", "wheels"))

    def test_the_reports_of_the_run(self):
        """The final artifact has what the jobs hand over, and each report comes from one job."""
        final = next(s for s in JOBS["closing"]["steps"] if s.get("with", {}).get("name") == "reports")["with"]["path"].split()
        own = {"data/traceability.md", "data/traceability.json", "data/quality_snapshot.json", "data/quality_check.json", "data/quality_report.html"}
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
                (False, ["README.md", "docs/adr/0013.md"]), (False, ["security/contract/policy.py"]), (False, ["fhir/test_reference_audit.py"]), (True, ["fhir/test_x.py"]),
                (True, ["README.md", "fhir/publish.py"]), (True, ["docs/traceability/requirements.csv"]), (True, ["Makefile"]),
                (True, ["dbt/models/schema.md"]), (True, [".github/workflows/ci.yml"]), (True, ["scripts/ci_jobs.py"]),
                (True, ["requirements.txt"]), (True, ["something/new.py"]), (True, []), (True, None),
                (False, ["security/contract/trust.json"]), (True, ["security/contract/new.py"]), (True, ["security/scanner.yaml"]),
                (True, ["security/contract/fixtures/new.json"]), (True, ["scripts/test_new.py"]), (True, ["scripts/test_fhir_scale.py"])):
            with self.subTest(changed=changed):
                self.assertEqual(ci_jobs.scope("pull_request", changed), full)
        for event in ("push", "workflow_dispatch", ""):
            self.assertTrue(ci_jobs.scope(event, ["README.md"]))

    def test_a_light_file_has_its_test_in_the_offline_job(self):
        makefile, offline = (ROOT / "Makefile").read_text(), targets("offline")
        listed = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        for path, checks in ci_jobs.TESTED_OFFLINE.items():
            self.assertIn(path, listed)
            self.assertLessEqual(set(checks), set(offline), path)
            if Path(path).name.startswith("test_"):
                self.assertTrue(any(re.search(rf"^{c}:.*\n(?:\t.*\n)*?\t\$\(PY\) {re.escape(path)}$", makefile, re.M) for c in checks), path)
        # Nothing of the security contract is left to the rule for unknown files by oversight. What builds the packages that
        # every job installs is the exception: a change there runs everything.
        self.assertEqual({p.rsplit("/", 1)[0] for p in listed if p.startswith("security/") and not ci_jobs.is_light(p)}, {"security/rebuilds"})
        self.assertFalse(any(ci_jobs.is_light(p) for p in listed if p.startswith("security/rebuilds/")))

    def test_a_draft_holds_the_heavy_jobs(self):
        self.assertTrue(ci_jobs.held("pull_request", "true") and ci_jobs.held("pull_request", ""))
        self.assertFalse(ci_jobs.held("pull_request", "false") or ci_jobs.held("push", "") or ci_jobs.held("workflow_dispatch", ""))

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
    """The program gets the workflow's own `needs`, so that a job added or removed there is noticed here."""

    def needs(self, full="true", held="false"):
        needs = {job: {"result": "success", "outputs": {}} for job in JOBS["pipeline"]["needs"]}
        needs["scope"]["outputs"] = {"full": full, "held": held}
        if (full, held) != ("true", "false"):
            for job in HELD:
                needs[job]["result"] = "skipped"
        return needs

    def test_the_runs_that_pass(self):
        for full, held in (("true", "false"), ("false", "false"), ("false", "true")):
            self.assertEqual(ci_jobs.result(self.needs(full, held), TX), [])

    def test_a_run_without_a_terminology_server_does_not_pass(self):
        """The workflow says itself, in FHIR_TX, whether the codes are checked. """
        for tx in ("n/a", "", "http://localhost:1", "http://tx.fhir.org", "https://tx.example"):
            self.assertEqual(ci_jobs.result(self.needs(), tx), [
                "no terminology server checked the codes of the validated resources: the validator ran without network"])
            self.assertEqual(ci_jobs.result(self.needs("false", "false"), tx), [])     # nothing was validated
        self.assertEqual(WORKFLOW["env"]["DO_NOT_TRACK"], "1")
        self.assertIn('ci_jobs.py result "$FHIR_TX"', JOBS["pipeline"]["steps"][-1]["run"])
        self.assertEqual((WORKFLOW["env"]["FHIR_VALIDATOR_ISOLATED"], WORKFLOW["env"]["FHIR_TX"]), ("1", TX))

    def test_a_draft_that_needs_the_heavy_jobs(self):
        self.assertIn("a draft", ci_jobs.result(self.needs("true", "true"), "n/a")[0])

    def test_a_job_that_did_not_succeed(self):
        for full, held in (("true", "false"), ("false", "false")):
            for job in self.needs():
                for value in ("success", "failure", "cancelled", "skipped", "", None):
                    needs = self.needs(full, held)
                    right = needs[job]["result"]
                    needs[job]["result"] = value
                    with self.subTest(full=full, job=job, value=value):
                        self.assertEqual(bool(ci_jobs.result(needs, TX)), value != right)

    def test_a_job_that_is_not_waited_for(self):
        for job in self.needs():
            needs = self.needs()
            del needs[job]
            with self.subTest(job=job):
                self.assertEqual(ci_jobs.result(needs, TX), [f"{job}: not among the jobs waited for"])
        self.assertEqual(ci_jobs.result(self.needs() | {"new": {"result": "success"}}, TX), ["new: not a job this program knows"])
        self.assertEqual(len(ci_jobs.result({}, TX)), 11)

    def test_a_scope_that_is_not_known(self):
        for outputs in ({}, None, {"full": "true"}, {"held": "false"}, {"full": "", "held": "false"}, {"full": "True", "held": "false"},
                        {"full": True, "held": False}, {"full": "true", "held": ""}):
            needs = self.needs()
            needs["scope"]["outputs"] = outputs
            with self.subTest(outputs=outputs):
                self.assertEqual(ci_jobs.result(needs, TX), ["the scope of the run is not known"])

    def test_command(self):
        cancelled = self.needs()
        cancelled["closing"]["result"] = "cancelled"
        for needs, tx, code in ((self.needs(), TX, 0), (self.needs(), "n/a", 1), (cancelled, TX, 1), ({}, TX, 1)):
            done = subprocess.run([sys.executable, "scripts/ci_jobs.py", "result", tx], cwd=ROOT, capture_output=True,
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
        # These tests are of what is inside an archive that has the digest its job gave; that digest has its own test.
        given = patch.object(ci_jobs, "promised", lambda job: ci_jobs.sha256(self.top / f"jobs/job-{job}/{job}.tar"))
        self.given = given
        given.start()
        self.addCleanup(patch.stopall)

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


    # --- What arrives is what the job wrote

    def refused(self, message, job="data"):
        """The closing step fails, and nothing of that archive is used."""
        closing = self.top / "refused"
        closing.mkdir(exist_ok=True)
        with self.assertRaisesRegex(ci_jobs.JobError, message):
            ci_jobs.unpack(self.top / "jobs", closing)
        for pattern in ci_jobs.REPORTS[job]:
            self.assertEqual(ci_jobs.found(closing, pattern), [])

    def rewrite(self, change, job="data"):
        """The job's archive again, with its members (name, bytes) changed and its first list kept."""
        path = self.top / f"jobs/job-{job}/{job}.tar"
        with tarfile.open(path) as tar:
            members = change([(m.name, tar.extractfile(m).read()) for m in tar])
        with tarfile.open(path, "w") as tar:
            for name, data in members:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

    def test_an_archive_that_was_changed(self):
        for change, message in (
                (lambda m: [(n, b"other" if n == "data/fhir_api.json" else d) for n, d in m], "data/fhir_api.json is not as the job wrote it"),
                (lambda m: [x for x in m if x[0] != "data/lakehouse/a/b.parquet"], "1 files of its list are missing"),
                (lambda m: m[1:], "no list of its files"), (lambda m: [], "no list of its files"),
                (lambda m: [*m, m[1]], "is not as the job wrote it"),
                (lambda m: [*m, ("data/fhir_reference_audit/new", b"")], "is not as the job wrote it"),
                (lambda m: [*m, ("scripts/ci_jobs.py", b"")], "scripts/ci_jobs.py is not a file the job hands over"),
                (lambda m: [*m, ("data/fhir_security.json", b"")], "is not a file the job hands over")):
            with self.subTest(message):
                self.hand_over()
                self.rewrite(change)
                self.refused(message)

    def test_an_archive_cut_short(self):
        self.hand_over()
        path = self.top / "jobs/job-data/data.tar"
        path.write_bytes(path.read_bytes()[:1500])
        self.refused("data: ")

    def test_an_archive_of_another_job_or_run(self):
        self.hand_over()
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "2"}):
            self.refused("data: of another job, commit or run")
        (self.top / "jobs/job-prior-auth/prior-auth.tar").replace(self.top / "jobs/job-data/data.tar")
        self.refused("data: of another job, commit or run")

    def test_the_digest_is_the_one_the_job_gave(self):
        self.hand_over()
        said = {job: {"result": "success", "outputs": {"sha256": ci_jobs.sha256(self.top / f"jobs/job-{job}/{job}.tar")}} for job in ci_jobs.REPORTS}
        self.given.stop()
        (self.top / "whole").mkdir()
        with patch.dict(os.environ, {"NEEDS": json.dumps(said)}):
            ci_jobs.unpack(self.top / "jobs", self.top / "whole")
        for value in ("0" * 64, "", None):
            other = json.loads(json.dumps(said))
            other["data"]["outputs"]["sha256"] = value
            with self.subTest(value=value), patch.dict(os.environ, {"NEEDS": json.dumps(other)}):
                self.refused("data: not the file the job wrote" if value else "data: the job did not say their digest")
        for needs in ("", "{}", "null", '{"data": {}}'):
            with self.subTest(needs=needs), patch.dict(os.environ, {"NEEDS": needs}):
                self.refused("data: the job did not say their digest")

    def test_every_archive_has_its_digest_as_an_output(self):
        for job in [*ci_jobs.REPORTS, "synthea", "inputs"]:
            self.assertEqual(JOBS[job]["outputs"]["sha256"], "${{ steps.pack.outputs.sha256 }}")
            step = next(s for s in JOBS[job]["steps"] if s.get("id") == "pack")
            self.assertIn(f"ci_jobs.py pack {job} {job}.tar", step["run"])
        for job in HEAVY | {"closing"}:
            stack = next(s for s in JOBS[job]["steps"] if s.get("uses") == "./.github/actions/stack")
            self.assertEqual(stack["with"]["needs"], "${{ toJSON(needs) }}")
        self.assertIn("toJSON(needs)", str(next(s for s in JOBS["closing"]["steps"] if "unpack" in s.get("run", ""))["env"]))

    def test_the_command_fails(self):
        with patch.object(sys, "argv", ["ci_jobs.py", "unpack", str(self.top / "jobs")]), patch.object(ci_jobs, "unpack") as unpack:
            self.assertEqual(ci_jobs.main(), 0)
            unpack.side_effect = ci_jobs.JobError("nothing from data")
            self.assertEqual(ci_jobs.main(), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
