"""Offline tests of the tools for the runs E1 and E2 (item 13.2): the comparison of two datasets and the
isolation of the generator, with small files and a stand-in for the JAR."""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ISOLATED = ROOT / "spikes/synthea/isolated_run.sh"
BWRAP = ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"]


class CompareTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name)

    def compare(self, before, after, *args):
        for name, content in (("a", before), ("b", after)):
            shutil.rmtree(self.top / name, ignore_errors=True)
            (self.top / name / "fhir").mkdir(parents=True)
            for file, rows in content.items():
                (self.top / name / "fhir" / file).write_text("".join(r + "\n" for r in rows))
        done = subprocess.run([sys.executable, str(ROOT / "scripts/compare_synthea.py"), str(self.top / "a"), str(self.top / "b"),
                               "--report", str(self.top / "r.json"), *args], capture_output=True, text=True)
        return done.returncode, {t["type"]: t for t in json.loads((self.top / "r.json").read_text())["types"]}

    def test_records(self):
        one, two, three = '{"id": "1", "x": 1}', '{"id": "2", "x": 1}', '{"id": "1", "x": 2}'
        for code, before, after, numbers in (
                (0, [one, two], [two, one], (0, 0, 0)),                     # the order of the lines does not count
                (0, [one], ['{"x":1,"id":"1"}'], (0, 0, 1)),                # nor how the JSON is written, but it is reported
                (1, [one], [three], (1, 1, 0)), (1, [one, two], [one], (1, 0, 0)),
                (1, [one], [one, one], (0, 1, 0))):                         # a repeated record is one more record
            with self.subTest(before=before, after=after):
                result, types = self.compare({"Claim.ndjson": before}, {"Claim.ndjson": after})
                t = types["Claim"]
                self.assertEqual((result, (t["only_before"], t["only_after"], t["json_form_only"])), (code, numbers))

    def test_types(self):
        row = ['{"id": "1"}']
        self.assertEqual(self.compare({"A.ndjson": row, "B.1.ndjson": row}, {"A.ndjson": row, "B.2.ndjson": row})[0], 0)
        self.assertEqual(self.compare({"A.ndjson": row, "B.ndjson": row}, {"A.ndjson": row})[0], 1)
        code, types = self.compare({"CarePlan.ndjson": row}, {"CarePlan.ndjson": []}, "--accept", "CarePlan")
        self.assertEqual((code, types["CarePlan"]["result"]), (0, "accepted"))


class IsolationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        self.jar = self.top / "s.jar"
        self.jar.write_text("not a JAR")

    def run_isolated(self, digest=None, output=None):
        return subprocess.run(["bash", str(ISOLATED), str(self.jar), digest or hashlib.sha256(self.jar.read_bytes()).hexdigest(),
                               str(output or self.top / "out")], capture_output=True, text=True)

    def setUpTools(self):
        for tool in ("bwrap", "java", "systemd-run"):
            if shutil.which(tool) is None:
                self.skipTest(f"{tool} is not installed")
        if subprocess.run(BWRAP, capture_output=True).returncode:
            self.skipTest("no user namespaces here")
        if subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "true"], capture_output=True).returncode:
            self.skipTest("no systemd user session here")

    def test_refused(self):
        self.setUpTools()
        for message, args in (("digest given", {"digest": "0" * 64}), ("exists", {"output": self.top}),
                              ("inside the repository", {"output": ROOT / "data/never"})):
            done = self.run_isolated(**args)
            self.assertEqual(done.returncode, 1)
            self.assertIn(message, done.stderr)
        self.assertFalse((self.top / "out").exists() or (ROOT / "data/never").exists())

    def test_the_generator_is_reached_and_a_file_that_is_no_jar_fails(self):
        """Everything before the JAR works inside the sandbox: Java, its zone, the digest, the directories."""
        self.setUpTools()
        done = self.run_isolated()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Invalid or corrupt jarfile", done.stderr)
        self.assertFalse((self.top / "out/dataset").exists())
        self.assertNotIn("FAILED", (self.top / "out/preflight.txt").read_text())
        self.assertEqual(json.loads((self.top / "out/run.json").read_text())["network"], "none")


if __name__ == "__main__":
    unittest.main(verbosity=2)
