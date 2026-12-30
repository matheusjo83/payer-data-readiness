"""Offline tests of the campaign's evidence (item 13.4): a good one counts, and everything that is missing,
changed, of another run or of another configuration does not. The packages are made here, by the same
code as the benchmark's; nothing is downloaded or measured."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import campaign_gate as gate  # noqa: E402
import evidence  # noqa: E402

COMMIT, RUN, RULES = "a" * 40, 77, "sha256:rules"
DATASET = json.loads((ROOT / "scripts/synthea_dataset.json").read_text())


def facts(factor: int, **changes) -> dict:
    settings = dict(DATASET["settings"])
    values = {"git.commit": COMMIT, "git.pipeline_commit": COMMIT, "git.dirty": False, "run.event": "workflow_dispatch", "run.ci_run_id": RUN,
              "parameters.factor": factor, "parameters.volumes": {k: v * factor for k, v in gate.BASE.items()}, "parameters.names": "original",
              "versions.packages": {n: gate.locked()[n] for n in ("duckdb", "dbt-core", "dbt-duckdb", "splink", "pyarrow")},
              "versions.containers": {"x": "y"}, "versions.synthea": settings.pop("version"), "parameters.synthea": settings,
              "dataset.synthea_ndjson": {n: {"lines": f["lines"], "sorted_lines_sha256": f["sorted_lines_sha256"], "stable": True}
                                         for n, f in DATASET["files"].items()},
              "dataset.legacy_tables": {"t": 1}, "dataset.pbm_files": {"p": 1}, "dataset.terminology": {"ndc.zip": {"sha256": "1"}},
              "dataset.fingerprint": f"sha256:{factor}", "rules_version": RULES, "limits.isolation": "isolated", "seeds.legacy": 42, "seeds.pbm": 42, "seeds.change_batch": 42}
    out = {n: evidence.unknown("test") for n in evidence.SCALE_FIELDS}
    out |= {n: evidence.fact(v, "recorded") for n, v in (values | changes).items()}
    return out


def package(target: Path, factor: int, given: dict) -> None:
    evidence.write_package(target, {"kind": "scale-benchmark", "scenario": f"{factor}x", "stage": "candidate", "facts": given},
                           {"benchmark.json": json.dumps({"scenario": f"{factor}x", "factor": factor, "total_seconds": 1.0, "steps": []})},
                           {"a.log": "done\n"}, "again\n", ["none"])


class Campaign(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)

    def campaign(self, name="campaign", factors=(1, 10, 30), at=10, **changes) -> Path:
        """A campaign's evidence; CHANGES are made to the package of the factor AT."""
        for factor in factors:
            package(self.temp / f"src-{name}" / f"{factor}x", factor, facts(factor, **(changes if factor == at else {})))
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": str(RUN)}):
            evidence.campaign(self.temp / f"src-{name}", self.temp / name, {"benchmark.log": "log\n"}, "candidate")
        return self.temp / name

    def problems(self, directory: Path, commit=COMMIT, run=RUN) -> list[str]:
        return gate.problems_of(directory, commit, run, RULES)

    def test_the_whole_campaign_counts(self):
        self.assertEqual(self.problems(self.campaign()), [])

    def test_factors(self):
        for n, factors in enumerate([(1, 10), (1, 10, 30, 3), (30,)]):
            with self.subTest(factors=factors):
                self.assertIn("not 1, 10 and 30", self.problems(self.campaign(f"c{n}", factors))[0])

    def test_nothing(self):
        (self.temp / "empty").mkdir()
        self.assertTrue(self.problems(self.temp / "empty"))
        self.assertTrue(self.problems(self.temp / "absent"))

    def test_each_fact_has_to_be_the_right_one(self):
        files = {n: {"lines": f["lines"], "sorted_lines_sha256": f["sorted_lines_sha256"]} for n, f in DATASET["files"].items()}
        settings = {k: v for k, v in DATASET["settings"].items() if k != "version"}
        packages = facts(1)["versions.packages"]["value"]
        first = next(iter(files))
        for n, (name, value) in enumerate([
                ("git.commit", "b" * 40), ("git.pipeline_commit", "b" * 40), ("git.dirty", True), ("run.event", "pull_request"),
                ("run.ci_run_id", 78), ("parameters.names", "public"), ("seeds.legacy", 7), ("seeds.pbm", 7), ("seeds.change_batch", 7),
                ("parameters.volumes", gate.BASE), ("limits.isolation", "none"), ("rules_version", "sha256:other"), ("versions.synthea", "v3.0.0"),
                ("versions.packages", packages | {"duckdb": packages["duckdb"] + "0"}), ("versions.packages", {k: v for k, v in packages.items() if k != "splink"}),
                ("parameters.synthea", settings | {"timezone": "America/Sao_Paulo"}),
                ("parameters.synthea", settings | {"jar_sha256": "0" * 64}), ("dataset.synthea_ndjson", {k: v for k, v in files.items() if k != first}),
                ("dataset.synthea_ndjson", files | {first: files[first] | {"sorted_lines_sha256": "0" * 64}}),
                ("dataset.terminology", {"ndc.zip": {"sha256": "2"}})]):
            with self.subTest(fact=name, n=n):
                self.assertTrue(self.problems(self.campaign(f"f{n}", **{name: value})))

    def test_a_fact_that_the_run_did_not_record(self):
        for n, name in enumerate(gate.RECORDED):
            for provenance in ("not_recorded", "from_logs", "derived_from_commit"):
                given = facts(10)
                given[name] = evidence.fact(given[name]["value"], provenance)
                self.assertEqual(gate.package_problems({"facts": given}, COMMIT, RUN, RULES), [f"{name} was not recorded by the run"])

    def test_files_that_were_changed(self):
        for n, change in enumerate([
                lambda d: (d / "10x/results/benchmark.json").write_text("{}"), lambda d: (d / "30x/manifest.json").unlink(),
                lambda d: (d / "1x/new.txt").write_text("x"), lambda d: (d / "SHA256SUMS").unlink(),
                lambda d: (d / "10x/SHA256SUMS").write_text(""), lambda d: (d / "manifest.json").write_text("not json")]):
            with self.subTest(n=n):
                directory = self.campaign(f"t{n}")
                change(directory)
                self.assertTrue(self.problems(directory))

    def test_a_campaign_that_reported_problems(self):
        directory = self.campaign()
        manifest = json.loads((directory / "manifest.json").read_text()) | {"problems_found": ["x"]}
        (directory / "manifest.json").write_text(json.dumps(manifest))
        evidence.write_sums(directory)
        self.assertTrue(self.problems(directory))


class Search(Campaign):
    """Which run counts for a commit, on a repository made here and a stand-in for GitHub."""
    def setUp(self):
        super().setUp()
        self.repository = self.temp / "repository"
        (self.repository / "docs").mkdir(parents=True)
        self.git("init", "-q")
        self.base = self.commit("dbt.sql", "1")

    def git(self, *args) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=self.repository, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, name, text) -> str:
        (self.repository / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD")

    def search(self, runs, problems=(), why=None):
        class GitHub:
            def runs(self):
                return runs

            def evidence(self, run_id, target):
                return why
        with patch.object(gate, "problems_of", lambda *a: list(problems)), patch("builtins.print"):
            return gate.search(GitHub(), self.repository)

    def run_on(self, sha, **more):
        return {"id": 1, "head_sha": sha, "event": "workflow_dispatch", "conclusion": "success", **more}

    def test_which_runs_count(self):
        self.assertEqual(self.search([self.run_on(self.base)]), [])
        self.commit("docs/a.md", "prose")
        self.assertEqual(self.search([self.run_on(self.base)]), [])
        self.assertTrue(self.search([]))
        self.assertTrue(self.search([self.run_on(self.base)], problems=["bad"]))
        self.assertTrue(self.search([self.run_on(self.base)], why="it left no evidence"))
        for more in ({"event": "pull_request"}, {"conclusion": "failure"}, {"conclusion": None}, {"head_sha": "0" * 40}, {"head_sha": "main"}):
            with self.subTest(more=more):
                self.assertTrue(self.search([self.run_on(self.base, **more)]))
        # The second one counts, whatever the first.
        self.assertEqual(self.search([self.run_on("0" * 40), self.run_on(self.base)]), [])
        self.commit("dbt.sql", "2")
        self.assertIn("files of the pipeline changed", self.search([self.run_on(self.base)])[0])
        # Put back as it was: the content is what counts, not the history.
        self.commit("dbt.sql", "1")
        self.assertEqual(self.search([self.run_on(self.base)]), [])

    def test_whatever_stops_the_check_is_a_failure(self):
        for error in (OSError("no network"), KeyError("workflow_runs"), ValueError("not json")):
            with patch.object(gate, "GitHub", side_effect=error), patch.object(sys, "argv", ["x"]), patch("sys.stderr"):
                self.assertEqual(gate.main(), 1)
        environment = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
        done = subprocess.run([sys.executable, str(ROOT / "scripts/campaign_gate.py")], env=environment, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("No scale campaign", done.stderr)


if __name__ == "__main__":
    unittest.main()
