"""Offline tests of the collection (item 13.3): synthetic reports in the scanners' formats."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect  # noqa: E402
import policy  # noqa: E402

ENGINE = "a" * 64


def clean_input() -> dict[str, dict]:
    """The clean case of base.json, as the files a scanner and the sources would leave: the engine
    is recognised by the scanner, its embedded codec only by the advisories."""
    documents, sboms, _, _ = policy.base_case()
    kev = documents["kev"]
    files = {"inventory.json": documents["inventory"]}
    files["kev-catalog.json"] = {
        "title": "synthetic", "catalogVersion": "2030.01.02", "dateReleased": "2030-01-02T05:00:00.0000Z",
        "count": len(kev["vulnerabilities"]), "vulnerabilities": [{"cveID": v} for v in kev["vulnerabilities"]]}
    files["advisories.json"] = {
        "source": "https://advisories.example.invalid", "version": "1", "retrieved_at": "2030-01-02T06:00:00Z",
        "libraries": [{"name": "Synthetic_Codec", "advisories": [
            {"id": "SYN-2030-0002", "aliases": ["SYN-ALIAS-0002"], "severity": "CRITICAL",
             "affected": [{"introduced": None, "fixed": "2.0.1"}]},
            {"id": "SYN-2030-0009", "aliases": [], "severity": "CRITICAL",
             "affected": [{"introduced": "1.0", "fixed": "2.0.0"}, {"introduced": "2.1", "fixed": None}]}]}]}
    collection = {
        "contract_version": "1.0.0", "inventory": {"path": "inventory.json"},
        "kev": {"file": {"path": "kev-catalog.json"}, "source": kev["source"], "retrieved_at": kev["retrieved_at"]},
        "advisories": [{"file": {"path": "advisories.json"}, "evidence": "ev-binary"}], "runs": []}
    for a in documents["inventory"]["artifacts"]:
        scan = next((s for s in documents["scans"]["scans"] if s["artifact_sha256"] == a["sha256"]), None)
        if scan is None:
            continue
        covered = [c for c in a["components"] if c["coverage"] == "covered"]
        name = f"{a['name']}.trivy.json"
        files[name] = {"Trivy": {"Version": scan["scanner"]["version"]}, "Results": [{
            "Packages": [{"Name": c["name"], "Version": c["version"]} for c in covered],
            "Vulnerabilities": [{"PkgName": covered[0]["name"], "InstalledVersion": covered[0]["version"],
                                 "VulnerabilityID": f["vulnerability"], "Severity": f["severity"].upper()}
                                for f in scan["findings"] if f["component"] == covered[0]["id"]]}]}
        collection["runs"].append({
            "artifact_sha256": a["sha256"], "architecture": a["architecture"], "format": "trivy",
            "report": {"path": name}, "sbom_sha256": a["sbom"]["sha256"], "exit_code": 0,
            "finished_at": scan["finished_at"], "scanner": scan["scanner"] | {"name": "trivy"}, "database": scan["database"]})
    files["collection.json"] = collection
    return files


def as_grype(files: dict) -> None:
    """The same engine report in Grype's format."""
    run, trivy = files["collection.json"]["runs"][0], files.pop("engine.trivy.json")
    run |= {"format": "grype", "report": {"path": "engine.grype.json"}, "scanner": run["scanner"] | {"name": "grype"}}
    files["engine.grype.json"] = {
        "descriptor": {"name": "grype", "version": run["scanner"]["version"],
                       "db": {"status": {"built": run["database"]["built_at"]}}},
        "matches": [{"artifact": {"name": v["PkgName"], "version": v["InstalledVersion"]},
                     "vulnerability": {"id": v["VulnerabilityID"], "severity": v["Severity"].title()},
                     "relatedVulnerabilities": [{"id": "SYN-ALIAS-0001"}]}
                    for v in trivy["Results"][0]["Vulnerabilities"]]}


class CollectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name) / "input"
        self.dir.mkdir()
        self.files = clean_input()

    def write(self):
        def fill(node):
            if isinstance(node, dict):
                if "path" in node and "sha256" not in node and node["path"] in self.files:
                    node["sha256"] = policy.sha256(policy.encode(self.files[node["path"]]))
                for v in node.values():
                    fill(v)
            elif isinstance(node, list):
                for v in node:
                    fill(v)
        fill(self.files["collection.json"])
        for name, content in self.files.items():
            (self.dir / name).write_bytes(policy.encode(content))

    def collect(self):
        self.write()
        return collect.collect(self.dir)

    def evaluate(self, collected):
        documents, sboms, now, execution = policy.base_case()
        return policy.evaluate(documents | {k: collected[k] for k in ("inventory", "scans", "kev")}, sboms, now, execution)

    def refused(self, message):
        self.write()
        with self.assertRaisesRegex(collect.CollectError, message):
            collect.collect(self.dir)

    def codes(self, collected):
        return policy.reason_codes(self.evaluate(collected))

    # --- The way through

    def test_from_reports_to_the_decision(self):
        collected = self.collect()
        self.assertTrue(self.evaluate(collected)["baseline_eligible"])
        engine = collected["coverage"]["artifacts"][0]
        self.assertEqual([(c["component"], c["scanner"], c["advisories"], c["covered"]) for c in engine["components"]],
                         [("engine", "covered", [], True), ("codec", "not-covered", ["ev-binary"], True)])
        self.assertEqual((engine["sha256"], engine["architecture"], engine["complete"]), (ENGINE, "amd64", True))
        self.assertFalse(collected["coverage"]["complete"], "one artifact was not scanned")
        findings = {f["vulnerability"]: f for f in collected["scans"]["scans"][0]["findings"]}
        self.assertEqual(findings["SYN-2030-0002"], {"vulnerability": "SYN-2030-0002", "aliases": ["SYN-ALIAS-0002"],
                                                     "component": "codec", "severity": "critical", "found_by": "other-check"})
        self.assertNotIn("SYN-2030-0009", findings, "version 2.0.0 is in neither range")

    def test_same_files_same_bytes(self):
        first = {k: policy.encode(v) for k, v in self.collect().items()}
        self.assertEqual(first, {k: policy.encode(v) for k, v in collect.collect(self.dir).items()})
        self.assertEqual(json.loads(first["kev"])["sha256"], policy.sha256((self.dir / "kev-catalog.json").read_bytes()))

    # --- Coverage

    def test_a_library_nobody_looked_up_blocks(self):
        self.files["collection.json"]["advisories"] = []
        collected = self.collect()
        self.assertFalse(collected["coverage"]["artifacts"][0]["complete"])
        self.assertIn("component-not-covered", self.codes(collected))

    def test_the_inventory_cannot_declare_its_own_coverage(self):
        self.files["collection.json"]["advisories"] = []
        self.files["inventory.json"]["artifacts"][0]["components"][1] |= {"coverage": "covered", "other_check": ["ev-binary"]}
        self.assertIn("component-not-covered", self.codes(self.collect()))

    def test_looked_up_without_advisories_is_covered(self):
        self.files["advisories.json"]["libraries"][0]["advisories"] = []
        collected = self.collect()
        self.assertTrue(collected["coverage"]["artifacts"][0]["complete"])
        self.assertNotIn("SYN-2030-0002", str(collected["scans"]))

    def test_another_version_in_the_report_is_not_this_component(self):
        self.files["engine.trivy.json"]["Results"][0]["Packages"][0]["Version"] = "1.0.1"
        self.assertFalse(self.collect()["coverage"]["artifacts"][0]["components"][0]["covered"])

    def test_a_report_without_the_list_of_packages(self):
        del self.files["engine.trivy.json"]["Results"][0]["Packages"]
        self.assertEqual(self.collect()["coverage"]["artifacts"][0]["components"][0]["scanner"], "inconclusive")

    def test_grype_does_not_say_what_it_identified(self):
        as_grype(self.files)
        collected = self.collect()
        self.assertEqual(collected["coverage"]["artifacts"][0]["components"][0]["scanner"], "inconclusive")
        self.assertIn("component-not-covered", self.codes(collected))
        scan = collected["scans"]["scans"][0]
        self.assertEqual({f["component"]: f["aliases"] for f in scan["findings"] if f["found_by"] == "scanner"},
                         {"engine": ["SYN-ALIAS-0001"]})
        self.assertEqual(scan["components_identified"], 1)

    def test_artifact_without_a_report(self):
        del self.files["collection.json"]["runs"][0]
        collected = self.collect()
        self.assertFalse(collected["coverage"]["artifacts"][0]["scanned"])
        self.assertIn("scan-missing", self.codes(collected))

    def test_advisories_do_not_replace_the_scan(self):
        self.files["advisories.json"]["libraries"].append({"name": "synthetic-engine", "advisories": []})
        del self.files["collection.json"]["runs"][0]
        engine = self.collect()["coverage"]["artifacts"][0]
        self.assertEqual((engine["covered"], engine["total"], engine["complete"]), (2, 2, False))

    def test_empty_and_failed_scans(self):
        report = self.files["engine.trivy.json"]
        self.files["engine.trivy.json"] = report | {"Results": []}
        self.assertIn("scan-empty", self.codes(self.collect()))
        self.files = clean_input()
        self.files["collection.json"]["runs"][0]["exit_code"] = 1
        self.assertIn("scan-failed", self.codes(self.collect()))

    # --- Findings

    def test_severities(self):
        for word, expected in {"CRITICAL": "critical", "High": "high", "Moderate": "medium", "negligible": "low",
                               "UNKNOWN": "unknown", "": "unknown", None: "unknown", "severe": "unknown"}.items():
            self.assertEqual(collect.severity(word), expected)
        self.files["engine.trivy.json"]["Results"][0]["Vulnerabilities"].append(
            {"PkgName": "synthetic-engine", "InstalledVersion": "1.0.0", "VulnerabilityID": "SYN-2030-0010"})
        self.assertIn("unknown-severity", self.codes(self.collect()))

    def test_a_finding_outside_the_inventory_blocks(self):
        self.files["engine.trivy.json"]["Results"][0]["Vulnerabilities"].append(
            {"PkgName": "other lib", "InstalledVersion": "9", "VulnerabilityID": "SYN-2030-0010", "Severity": "LOW"})
        self.assertIn("finding-outside-inventory", self.codes(self.collect()))

    def test_affected_versions(self):
        ranges = [{"introduced": "1.2", "fixed": "1.10"}, {"introduced": "3.0", "fixed": None}]
        for version, expected in {"1.1": False, "1.2": True, "1.9.9": True, "1.10": False, "2.9": False, "3.0": True,
                                  "9": True, "1.1.1k": None}.items():
            self.assertIs(collect.is_affected(version, ranges), expected, version)
        self.assertTrue(collect.is_affected("0.1", [{"introduced": None, "fixed": "1"}]))

    def test_a_version_that_cannot_be_ordered_counts_as_affected(self):
        for version in ("2.0.0k", None):
            self.files = clean_input()
            self.files["inventory.json"]["artifacts"][0]["components"][1]["version"] = version
            collected = self.collect()
            self.assertEqual(collected["coverage"]["artifacts"][0]["components"][1]["versions_not_ordered"],
                             ["SYN-2030-0002", "SYN-2030-0009"])
            self.assertIn("SYN-2030-0009", str(collected["scans"]))
            self.assertIn("critical", self.codes(collected))

    def test_an_exploited_vulnerability_found_by_alias(self):
        library = self.files["advisories.json"]["libraries"][0]
        library["advisories"] = [{"id": "SYN-2030-0010", "aliases": ["SYN-2030-9999"], "severity": "low",
                                  "affected": [{"introduced": None, "fixed": None}]}]
        self.assertIn("known-exploited", self.codes(self.collect()))

    def test_two_sources_keep_the_worse_severity(self):
        library = self.files["advisories.json"]["libraries"][0]
        library["name"] = "synthetic-engine"
        library["advisories"] = [{"id": "SYN-2030-0004", "aliases": ["SYN-ALIAS-4"], "severity": "critical",
                                  "affected": [{"introduced": None, "fixed": None}]}]
        found = [f for f in self.collect()["scans"]["scans"][0]["findings"] if f["vulnerability"] == "SYN-2030-0004"]
        self.assertEqual(found, [{"vulnerability": "SYN-2030-0004", "aliases": ["SYN-ALIAS-4"], "component": "engine",
                                  "severity": "critical", "found_by": "scanner"}])

    def test_a_milder_second_source_changes_nothing(self):
        library = self.files["advisories.json"]["libraries"][0]
        library["name"] = "synthetic-engine"
        library["advisories"] = [{"id": "SYN-2030-0001", "aliases": [], "severity": "low",
                                  "affected": [{"introduced": None, "fixed": None}]}]
        self.assertEqual([f["severity"] for f in self.collect()["scans"]["scans"][0]["findings"]
                          if f["vulnerability"] == "SYN-2030-0001"], ["critical"])

    # --- Input that cannot be used

    def test_broken_inventory(self):
        del self.files["inventory.json"]["artifacts"][0]["sbom"]
        self.refused("inventory: artifacts/0")

    def test_report_of_something_else(self):
        run = self.files["collection.json"]["runs"][0]
        for field, value, message in (("architecture", "arm64", "report is of arm64"), ("sbom_sha256", "9" * 64, "another SBOM"),
                                      ("artifact_sha256", "9" * 64, "not in the inventory"),
                                      ("artifact_sha256", "b" * 64, "more than one report|report is of|another SBOM"),
                                      ("scanner", run["scanner"] | {"version": "2"}, "another scanner"),
                                      ("format", "grype", "not a grype report"), ("surprise", 1, "surprise")):
            with self.subTest(field=field):
                self.files = clean_input()
                self.files["collection.json"]["runs"][0][field] = value
                self.refused(message)
        self.files = clean_input()
        self.files["collection.json"]["runs"] *= 2
        self.refused("more than one report")
        self.files = clean_input()
        as_grype(self.files)
        self.files["engine.grype.json"]["descriptor"]["db"]["status"]["built"] = "2029-12-01T00:00:00Z"
        self.refused("another database")

    def test_findings_suppressed_by_the_scanner(self):
        self.files["engine.trivy.json"]["Results"][0]["ExperimentalModifiedFindings"] = [{"Type": "vulnerability"}]
        self.refused("1 findings suppressed")
        self.files = clean_input()
        as_grype(self.files)
        self.files["engine.grype.json"]["ignoredMatches"] = [{}, {}]
        self.refused("2 findings suppressed")

    def test_database_the_scanner_found_not_valid(self):
        for status in ({"valid": False}, {"valid": True, "error": "checksum"}):
            self.files = clean_input()
            as_grype(self.files)
            self.files["engine.grype.json"]["descriptor"]["db"]["status"] |= status
            self.refused("database not valid")

    def test_changed_or_missing_file(self):
        self.write()
        for name in ("inventory.json", "engine.trivy.json", "kev-catalog.json", "advisories.json"):
            path, good = self.dir / name, (self.dir / name).read_bytes()
            for data in (good + b" ", None):
                with self.subTest(file=name, data=data and "changed"):
                    path.unlink() if data is None else path.write_bytes(data)
                    with self.assertRaisesRegex(collect.CollectError, "declared digest|missing"):
                        collect.collect(self.dir)
            path.write_bytes(good)

    def test_kev_catalog(self):
        entry = {"cveID": "SYN-2030-0002"}
        for change, message in (({"count": 3}, "incomplete"), ({"count": 0, "vulnerabilities": []}, "incomplete"),
                                ({"vulnerabilities": [entry, entry]}, "incomplete"), ({"vulnerabilities": None}, "not a KEV"),
                                ({"dateReleased": "2030-01-02T07:00:00Z"}, "after it was retrieved"),
                                ({"dateReleased": "yesterday"}, "not a KEV"),
                                ({"dateReleased": "2030-01-01T00:00:00"}, "after it was retrieved")):
            with self.subTest(change=change):
                self.files = clean_input()
                self.files["kev-catalog.json"] |= change
                self.refused(message)

    def test_private_text_is_not_written(self):
        for text in ("/home/someone/report", "read from /srv/data", "C:\\Users\\x", "file://x", "https://user:secret@host/x",
                     "~/x"):
            with self.subTest(text=text):
                self.files = clean_input()
                self.files["collection.json"]["runs"][0]["database"]["source"] = text
                self.refused("local path or a credential")

    def test_command(self):
        out = self.dir.parent / "output"
        self.write()

        def run(output=out):
            return subprocess.run([sys.executable, str(policy.HERE / "collect.py"), str(self.dir), str(output)],
                                  capture_output=True, text=True)
        done = run()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("engine (amd64): 2 of 2 components covered", done.stdout)
        self.assertEqual({p.name for p in out.iterdir()}, {"inventory.json", "scans.json", "kev.json", "coverage.json"})
        before = copy.deepcopy({p.name: p.read_bytes() for p in self.dir.iterdir()})
        self.assertNotEqual(run(self.dir).returncode, 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir()}, before)
        (self.dir / "kev-catalog.json").write_text("{}")
        self.assertEqual(run().returncode, 2)
        self.assertEqual(list(out.iterdir()), [], "an earlier result must not stay")


if __name__ == "__main__":
    unittest.main(verbosity=2)
