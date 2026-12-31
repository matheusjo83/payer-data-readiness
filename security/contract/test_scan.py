"""Offline tests of running the scanner (item 13.3): a stand-in in the place of the scanner, without its sandbox."""

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect  # noqa: E402
import policy  # noqa: E402
import scan  # noqa: E402

# Finds every component of the SBOM it gets, except what MISS names.
STAND_IN = """#!/usr/bin/env python3
import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
mode = (here / "mode").read_text()
sbom = json.loads(pathlib.Path(sys.argv[1].removeprefix("sbom:")).read_text())
canary = "canaries" in sbom["metadata"]["component"]["name"]
if mode == "silent" and not canary: sys.exit(3)
matches = [{"artifact": {"name": c["name"], "version": c["version"], "purl": c.get("purl")},
            "vulnerability": {"id": "SYN-2030-0001", "severity": "Low"}} for c in sbom["components"] if c["name"] != mode]
pathlib.Path(sys.argv[sys.argv.index("--file") + 1]).write_text(json.dumps({"matches": matches, "descriptor": {
    "name": "grype", "version": "1.0", "db": {"status": {"built": "2030-01-02T06:00:00Z", "schemaVersion": "v1", "valid": True}}}}))
sys.exit(1 if mode == "fails" and not canary else 0)
"""


class ScanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name)
        self.dir, self.grype = self.top / "input", self.top / "grype"
        self.dir.mkdir()
        self.grype.write_text(STAND_IN)
        self.grype.chmod(0o755)
        self.mode("")
        (self.top / "db/6").mkdir(parents=True)
        self.database = self.top / "db/6/vulnerability.db"
        db = sqlite3.connect(self.database)
        db.executescript("CREATE TABLE cpes (id INTEGER, vendor TEXT, product TEXT); CREATE TABLE affected_cpe_handles (cpe_id INTEGER);"
                         "INSERT INTO cpes VALUES (1, 'synthetic', 'codec'), (2, 'synthetic', 'unused'); INSERT INTO affected_cpe_handles VALUES (1);")
        db.close()
        documents, sboms, _, _ = policy.base_case()
        (self.dir / "inventory.json").write_bytes(policy.encode(documents["inventory"]))
        for name, data in sboms.items():
            (self.dir / name).write_bytes(data)
        kev = {"catalogVersion": "1", "count": 1, "dateReleased": "2030-01-01T00:00:00Z", "vulnerabilities": [{"cveID": "SYN-1-1"}]}
        (self.top / "kev.json").write_text(json.dumps(kev))

        def direct(grype, database, out, sbom):
            """The stand-in sees the real paths, in the place of the sandbox's."""
            return [sys.executable, "-c", "import os, sys; a = [x.replace('/sbom.json', sys.argv[2]).replace('/out/', sys.argv[3] + '/') "
                    "for x in sys.argv[4:]]; os.execv(sys.argv[1], [sys.argv[1], *a])", str(grype), str(sbom), str(out)]
        patcher = patch.object(scan, "sandbox", direct)
        patcher.start()
        self.addCleanup(patcher.stop)

    def mode(self, text):
        (self.top / "mode").write_text(text)

    def run_scan(self, digest=None):
        return scan.run(self.dir, self.grype, digest or hashlib.sha256(self.grype.read_bytes()).hexdigest(), self.top / "db",
                        "ev-database", self.top / "kev.json", "https://kev.example.invalid", "2030-01-02T06:00:00Z")

    def test_the_collection_reads_what_was_written(self):
        collection = self.run_scan()
        (self.dir / "collection.json").write_bytes(policy.encode(collection))
        collected = collect.collect(self.dir)
        self.assertEqual([a["scanned"] for a in collected["coverage"]["artifacts"]], [True, True, False, True, True, False])
        self.assertEqual({f["component"] for f in collected["scans"]["scans"][0]["findings"]}, {"engine", "codec"})
        self.assertEqual(collected["scans"]["scans"][0]["database"]["sha256"], hashlib.sha256(self.database.read_bytes()).hexdigest())

    def test_the_products_that_the_database_knows(self):
        sbom = self.top / "s.json"
        sbom.write_text(json.dumps({"components": [{"name": n, "cpe": f"cpe:2.3:a:synthetic:{n}:1:*:*:*:*:*:*:*"} for n in ("codec", "unused", "never")] + [{"name": "x"}]}))
        self.assertEqual(scan.known_products(self.database, sbom), ["synthetic:codec"], "a name without a record of a vulnerability is not enough")
        self.database.write_bytes(b"not a database, but long enough to be looked at" * 40)
        with self.assertRaisesRegex(scan.ScanError, "products were not read"):
            scan.known_products(self.database, sbom)

    def test_a_canary_nobody_finds(self):
        for name in [c["name"] for c in json.loads(scan.CANARIES.read_text())["components"]]:
            with self.subTest(canary=name):
                self.mode(name)
                with self.assertRaisesRegex(scan.ScanError, f"nothing found in {name}"):
                    self.run_scan()

    def test_a_scan_that_fails_is_reported_as_such(self):
        self.mode("fails")
        self.assertEqual([r["exit_code"] for r in self.run_scan()["runs"]], [1, 1, 1, 1])
        self.mode("silent")
        with self.assertRaisesRegex(scan.ScanError, "no report"):
            self.run_scan()

    def test_refused_before_scanning(self):
        with self.assertRaisesRegex(scan.ScanError, "digest given"):
            self.run_scan("0" * 64)
        (self.dir / "panel.cdx.json").write_text("{}")
        with self.assertRaisesRegex(scan.ScanError, "SBOM is missing or"):
            self.run_scan()
        (self.top / "db/6/vulnerability.db").unlink()
        with self.assertRaisesRegex(scan.ScanError, "0 databases"):
            self.run_scan()

    def test_an_earlier_collection_does_not_stay(self):
        (self.dir / "collection.json").write_text("{}")
        done = subprocess.run([sys.executable, str(policy.HERE / "scan.py"), str(self.dir), "--grype", str(self.grype),
                               "--grype-sha256", "0" * 64, "--database", str(self.top), "--database-evidence", "e",
                               "--kev", "k", "--kev-source", "s", "--kev-retrieved-at", "t"], capture_output=True, text=True)
        self.assertEqual((done.returncode, (self.dir / "collection.json").exists()), (2, False), done.stderr)


class SandboxTests(unittest.TestCase):
    def test_no_network_no_environment_nothing_to_write(self):
        with patch("shutil.which", return_value="/usr/bin/bwrap"):
            command = scan.sandbox(Path("/g"), Path("/d"), Path("/o"), Path("/s"))
        for option in ("--unshare-all", "--clearenv", "--die-with-parent"):
            self.assertIn(option, command)
        self.assertNotIn("--share-net", command)
        self.assertEqual([command[i + 1] for i, a in enumerate(command) if a == "--bind"], ["/o"])
        with patch("shutil.which", return_value=None), self.assertRaises(scan.ScanError):
            scan.sandbox(Path("/g"), Path("/d"), Path("/o"), None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
