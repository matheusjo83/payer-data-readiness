"""Offline tests of what make reset deletes (item 13.2). A copy of the script runs in a temporary
project: the real data/ is neither read nor written."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from shutil import which

SCRIPT = Path(__file__).resolve().parent / "reset_data.sh"


class ResetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        self.root = self.top / "a project"
        self.data = self.root / "data"
        (self.root / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.root / "scripts/reset_data.sh")

    def fill(self, *paths):
        for path in paths:
            (self.data / path).parent.mkdir(parents=True, exist_ok=True)
            (self.data / path).write_text("x")

    def reset(self, *args, before=()):
        return subprocess.run([*before, "bash", str(self.root / "scripts/reset_data.sh"), *args], cwd=self.top,
                              capture_output=True, text=True)

    def left(self):
        return {str(p.relative_to(self.data)) for p in self.data.rglob("*") if not p.is_dir() or p.is_symlink()}

    def test_only_what_is_listed_goes(self):
        kept = {"synthea/fhir/Patient.ndjson", "synthea-utc/fhir/Patient.ndjson", "phase12-12.2-evidence/a", "scale/1x/evidence/a",
                "quality_history/local/a.json", "perf/evidence/a", "public_names/a.zip", "terminology/ndc.zip", "evidence/a",
                "phase12-scale-work/a", "unknown/a", "notes.txt", ".hidden", "lakehouse-backup/a", "lakehouse 2/a", "fhir_api.json.old"}
        self.fill(*kept, "lakehouse/bronze/a.parquet", "pbm/a", "fhir_auth/keys/a", "fhir_api.json", "quality_snapshot.json")
        done = self.reset()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.left(), kept)
        for name in {k.split("/")[0] for k in kept}:
            self.assertIn(f"Kept: data/{name}\n", done.stdout)

    def test_check_changes_nothing(self):
        self.fill("lakehouse/a", "other")
        self.assertEqual(self.reset("--check").returncode, 0)
        self.assertEqual(self.left(), {"lakehouse/a", "other"})
        self.assertEqual(self.reset("--force").returncode, 2)
        self.assertEqual(self.left(), {"lakehouse/a", "other"})

    def refused(self, message, left):
        for args in (("--check",), ()):
            done = self.reset(*args)
            self.assertEqual(done.returncode, 1)
            self.assertIn(message, done.stderr)
        self.assertEqual(self.left(), left)

    def test_a_listed_name_that_is_a_link(self):
        (self.top / "outside").mkdir()
        (self.top / "outside/a").write_text("x")
        self.fill("pbm/a")
        (self.data / "lakehouse").symlink_to(self.top / "outside")
        self.refused("data/lakehouse (a symbolic link)", {"lakehouse"})
        self.assertTrue((self.top / "outside/a").exists())

    def test_a_link_inside_a_listed_directory(self):
        """The link goes with the directory. What it points to does not."""
        (self.top / "outside").mkdir()
        (self.top / "outside/a").write_text("x")
        self.fill("lakehouse/a")
        (self.data / "lakehouse/link").symlink_to(self.top / "outside")
        self.assertEqual(self.reset().returncode, 0)
        self.assertEqual((self.left(), (self.top / "outside/a").exists()), (set(), True))

    def test_data_itself_is_a_link(self):
        (self.top / "outside/lakehouse").mkdir(parents=True)
        self.data.symlink_to(self.top / "outside")
        self.assertEqual(self.reset().returncode, 1)
        self.assertTrue((self.top / "outside/lakehouse").exists())

    def test_evidence_inside_a_listed_directory(self):
        self.fill("fhir_prior_auth/run-1/Evidence/a", "pbm/a")
        self.refused("data/fhir_prior_auth (it has evidence", {"fhir_prior_auth/run-1/Evidence/a"})

    @unittest.skipIf(os.geteuid() == 0, "root can read any directory")
    def test_a_directory_that_cannot_be_read(self):
        self.fill("lakehouse/closed/a")
        closed = self.data / "lakehouse/closed"
        closed.chmod(0)
        done = self.reset()
        closed.chmod(0o700)
        self.assertEqual((done.returncode, self.left()), (1, {"lakehouse/closed/a"}))

    def test_something_mounted_inside(self):
        """A bind mount of the same disk, which rm --one-file-system does not see."""
        self.fill("lakehouse/a", "lakehouse/mounted here/b")
        (self.top / "precious").mkdir()
        (self.top / "precious/c").write_text("x")
        space = [which("unshare") or "unshare", "--user", "--map-root-user", "--mount"]
        if subprocess.run([*space, "true"], capture_output=True).returncode:
            self.skipTest("no user namespaces here")
        done = self.reset(before=[*space, "sh", "-c", 'mount --bind "$0" "$1" && shift && exec "$@"',
                                  str(self.top / "precious"), str(self.data / "lakehouse/mounted here")])
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("something is mounted at", done.stderr)
        self.assertEqual(self.left(), {"lakehouse/a", "lakehouse/mounted here/b"})
        self.assertTrue((self.top / "precious/c").exists())

    def test_without_data(self):
        self.assertEqual(self.reset().returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
