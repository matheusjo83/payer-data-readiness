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
        "libraries": [{"name": "synthetic-codec", "ecosystem": "generic", "scheme": "numeric", "complete": True, "advisories": [
            {"id": "SYN-2030-0002", "aliases": ["SYN-ALIAS-0002"], "severity": "CRITICAL",
             "affected": [{"introduced": None, "fixed": "2.0.1"}]},
            {"id": "SYN-2030-0009", "aliases": [], "severity": "CRITICAL",
             "affected": [{"introduced": "1.0.0", "fixed": "2.0.0"}, {"introduced": "2.1.0", "fixed": None}]}]}]}
    collection = {
        "contract_version": policy.VERSION, "inventory": {"path": "inventory.json"},
        "kev": {"file": {"path": "kev-catalog.json"}, "source": kev["source"], "retrieved_at": kev["retrieved_at"]},
        "advisories": [{"file": {"path": "advisories.json"}, "evidence": "ev-advisories"}], "runs": []}
    for a in documents["inventory"]["artifacts"]:
        scan = next((s for s in documents["scans"]["scans"] if s["artifact_sha256"] == a["sha256"]), None)
        if scan is None:
            continue
        covered = [c for c in a["components"] if c["coverage"] == "covered"]
        name = f"{a['name']}.trivy.json"
        files[name] = {"Trivy": {"Version": scan["scanner"]["version"]}, "Results": [{
            "Packages": [{"Name": c["name"], "Version": c["version"], "Identifier": {"PURL": c["purl"]}} for c in covered],
            "Vulnerabilities": [{"PkgName": covered[0]["name"], "InstalledVersion": covered[0]["version"],
                                 "VulnerabilityID": f["vulnerability"], "Severity": f["severity"].upper()}
                                for f in scan["findings"] if f["component"] == covered[0]["id"]]}]}
        collection["runs"].append({
            "artifact_sha256": a["sha256"], "architecture": a["architecture"], "format": "trivy",
            "report": {"path": name}, "sbom": None, "products": None, "sbom_sha256": a["sbom"]["sha256"], "exit_code": 0,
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


def give_sbom(files: dict) -> dict:
    """The SBOM of the engine as a file of the collection: what Grype was given to read."""
    documents, sboms, _, _ = policy.base_case()
    files["engine.cdx.json"] = json.loads(sboms["engine.cdx.json"])
    files["collection.json"]["runs"][0]["sbom"] = {"path": "engine.cdx.json"}
    return files["engine.cdx.json"]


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
        files = copy.deepcopy(self.files)       # so that a second collection has its own digests
        fill(files["collection.json"])
        for name, content in files.items():
            (self.dir / name).write_bytes(policy.encode(content))

    def collect(self):
        self.write()
        return collect.collect(self.dir)

    def evaluate(self, collected):
        documents, sboms, now, execution = policy.base_case()
        documents, outside = documents | {k: collected[k] for k in ("inventory", "scans", "kev")}, policy.base_outside()
        policy.bind_content(documents, outside["observations"])
        return policy.evaluate(documents, sboms, now, execution, **outside)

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
        self.assertEqual([(c["component"], c["coverage"], c["advisories"], c["evaluated"]) for c in engine["components"]],
                         [("engine", "covered", [], True), ("codec", "not-covered", ["ev-advisories"], True)])
        self.assertEqual((engine["identified"], engine["queried"], engine["evaluated"], engine["total"]), (1, 1, 2, 2))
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
        self.files["inventory.json"]["artifacts"][0]["components"][1] |= {"coverage": "covered", "other_check": ["ev-advisories"]}
        self.assertIn("component-not-covered", self.codes(self.collect()))

    def test_looked_up_without_advisories_is_covered(self):
        self.files["advisories.json"]["libraries"][0]["advisories"] = []
        collected = self.collect()
        self.assertTrue(collected["coverage"]["artifacts"][0]["complete"])
        self.assertNotIn("SYN-2030-0002", str(collected["scans"]))

    def test_another_version_in_the_report_is_not_this_component(self):
        self.files["engine.trivy.json"]["Results"][0]["Packages"][0] |= {
            "Version": "1.0.1", "Identifier": {"PURL": "pkg:pypi/synthetic-engine@1.0.1"}}
        self.assertFalse(self.collect()["coverage"]["artifacts"][0]["components"][0]["evaluated"])

    def test_a_report_without_the_list_of_packages(self):
        del self.files["engine.trivy.json"]["Results"][0]["Packages"]
        self.assertEqual(self.collect()["coverage"]["artifacts"][0]["components"][0]["coverage"], "inconclusive")

    def test_grype_does_not_say_what_it_identified(self):
        as_grype(self.files)
        collected = self.collect()
        self.assertEqual(collected["coverage"]["artifacts"][0]["components"][0]["coverage"], "inconclusive")
        self.assertIsNone(collected["coverage"]["artifacts"][0]["components"][0]["scanner"]["identified"])
        self.assertLessEqual({"component-not-covered", "scan-identification-unknown"}, self.codes(collected))
        scan = collected["scans"]["scans"][0]
        self.assertEqual({f["component"]: f["aliases"] for f in scan["findings"] if f["found_by"] == "scanner"},
                         {"engine": ["SYN-ALIAS-0001"]})
        self.assertIsNone(scan["components_identified"])

    def test_artifact_without_a_report(self):
        del self.files["collection.json"]["runs"][0]
        collected = self.collect()
        self.assertFalse(collected["coverage"]["artifacts"][0]["scanned"])
        self.assertIn("scan-missing", self.codes(collected))

    def test_advisories_do_not_replace_the_scan(self):
        self.files["advisories.json"]["libraries"].append(
            {"name": "synthetic-engine", "ecosystem": "pypi", "scheme": "pypi", "complete": True, "advisories": []})
        del self.files["collection.json"]["runs"][0]
        engine = self.collect()["coverage"]["artifacts"][0]
        self.assertEqual((engine["evaluated"], engine["total"], engine["complete"]), (2, 2, False))

    def test_empty_and_failed_scans(self):
        report = self.files["engine.trivy.json"]
        self.files["engine.trivy.json"] = report | {"Results": []}
        self.assertIn("scan-empty", self.codes(self.collect()))
        self.files = clean_input()
        self.files["collection.json"]["runs"][0]["exit_code"] = 1
        self.assertIn("scan-failed", self.codes(self.collect()))

    def test_listed_is_not_queried(self):
        """A scanner lists packages it has no vulnerability data for."""
        packages = self.files["engine.trivy.json"]["Results"][0]["Packages"]
        for purl, queried in (("pkg:generic/synthetic-codec@2.0.0", False), ("pkg:rpm/some/synthetic-codec@2.0.0", False),
                              ("pkg:rpm/some/synthetic-codec@2.0.0?arch=x86_64&distro=some-9", False),
                              ("pkg:rpm/some/synthetic-codec@2.0.0?upstream=synthetic-1.src.rpm", False),
                              ("pkg:rpm/some/synthetic-codec@2.0.0?upstream=synthetic-1.src.rpm&distro=some-9", True)):
            with self.subTest(purl=purl):
                self.files = clean_input()
                self.files["collection.json"]["advisories"] = []
                self.files["inventory.json"]["artifacts"][0]["components"][1]["purl"] = purl
                packages = self.files["engine.trivy.json"]["Results"][0]["Packages"]
                packages.append({"Name": "synthetic-codec", "Version": "2.0.0", "Identifier": {"PURL": purl}})
                engine = self.collect()["coverage"]["artifacts"][0]
                self.assertEqual(engine["components"][1]["scanner"], {"identified": True, "queried": queried, "evaluated": queried})
                self.assertEqual((engine["identified"], engine["queried"], engine["complete"]), (2, 1 + queried, queried))

    def test_a_package_of_another_ecosystem_covers_nothing(self):
        self.files["collection.json"]["advisories"] = []
        self.files["engine.trivy.json"]["Results"][0]["Packages"].append(
            {"Name": "synthetic-codec", "Version": "2.0.0", "Identifier": {"PURL": "pkg:pypi/synthetic-codec@2.0.0"}})
        self.assertFalse(self.collect()["coverage"]["artifacts"][0]["components"][1]["scanner"]["identified"])

    def test_the_sbom_says_what_grype_looked_at(self):
        self.files["collection.json"]["advisories"] = []
        as_grype(self.files)
        sbom = give_sbom(self.files)
        collected = self.collect()
        self.assertEqual([c["coverage"] for c in collected["coverage"]["artifacts"][0]["components"]], ["covered", "not-covered"])
        self.assertEqual(collected["scans"]["scans"][0]["components_identified"], 2)
        self.assertEqual(collected["scans"]["scans"][0]["components_with_data"], ["engine"], "to be in its list is not to have an answer")
        # With a CPE, Grype compares a library of no package manager by that name.
        engine = self.files["inventory.json"]["artifacts"][0]
        sbom["components"][1]["cpe"] = "cpe:2.3:a:synthetic:codec:2.0.0:*:*:*:*:*:*:*"
        run = self.files["collection.json"]["runs"][0]
        engine["sbom"]["sha256"] = run["sbom_sha256"] = policy.sha256(policy.encode(sbom))
        # But not a product that the database never heard of, nor one that nobody looked for: its silence is no answer.
        found = self.collect()["coverage"]["artifacts"][0]["components"][1]
        self.assertEqual((found["coverage"], found["answer"], found["evaluated"]), ("not-covered", "no-coverage", False))
        self.assertIn("product-not-known", found["limitations"])
        run["products"] = {"path": "products.json"}
        known = self.files["products.json"] = {"database_sha256": run["database"]["sha256"], "sbom_sha256": run["sbom_sha256"], "known": ["synthetic:other"]}
        self.assertEqual(self.collect()["coverage"]["artifacts"][0]["components"][1]["coverage"], "not-covered")
        known["known"].append("synthetic:codec")
        collected = self.collect()
        self.assertEqual(collected["coverage"]["artifacts"][0]["components"][1]["coverage"], "cpe-only")
        self.assertEqual(collected["scans"]["scans"][0]["components_with_data"], ["codec", "engine"])
        for field in ("database_sha256", "sbom_sha256"):
            self.files["products.json"] = known | {field: "9" * 64}
            self.refused("read from another database, or for another SBOM")
        self.files["products.json"] = known
        # A package URL of the kind "generic" says no more than none.
        engine["components"][1]["purl"] = sbom["components"][1]["purl"] = "pkg:generic/synthetic-codec@2.0.0"
        engine["sbom"]["sha256"] = run["sbom_sha256"] = known["sbom_sha256"] = policy.sha256(policy.encode(sbom))
        for sources, coverage in ((["nvd"], "cpe-only"), (["github"], "inconclusive")):
            self.files["engine.grype.json"]["descriptor"]["db"]["providers"] = {s: {} for s in sources}
            self.assertEqual(self.collect()["coverage"]["artifacts"][0]["components"][1]["coverage"], coverage)

    def test_the_product_of_a_cpe(self):
        for cpe, expected in {"cpe:2.3:a:one:two:1:*:*:*:*:*:*:*": "one:two", "cpe:2.3:a:one:c\\+\\+\\:x:1:*:*:*:*:*:*:*": "one:c++:x", "": "", None: "", "cpe:2.3": ""}.items():
            self.assertEqual(collect.product(cpe), expected)

    def test_a_copy_without_a_version(self):
        """Everything the source has about the library is a finding of the copy: with that, the source did answer."""
        codec = self.files["inventory.json"]["artifacts"][0]["components"][1]
        codec |= {"version": None, "copy": {"files_sha256": "4" * 64, "nearest_release": "1.9", "evidence": ["ev-binary"]}}
        collected = self.collect()
        line = collected["coverage"]["artifacts"][0]["components"][1]
        self.assertEqual((line["identity"], line["answer"], line["coverage"], line["evaluated"]), ("copy-without-version", "findings", "not-covered", True))
        self.assertEqual({a["vulnerability"] for a in collected["scans"]["advisory_sources"][0]["answers"]}, {"SYN-2030-0002", "SYN-2030-0009"})
        self.assertIn("critical", self.codes(collected))
        self.assertNotIn("component-not-covered", self.codes(collected))
        self.files["collection.json"]["advisories"] = []
        self.assertIn("component-not-covered", self.codes(self.collect()))

    def test_what_is_known_of_each_component(self):
        def line(**change):
            self.files = clean_input()
            self.files["inventory.json"]["artifacts"][0]["components"][0] |= change
            return self.collect()["coverage"]["artifacts"][0]["components"][0]
        self.assertEqual((line()["identity"], line()["answer"]), ("component-and-version", "findings"))
        self.assertEqual(line(confidence="low")["identity"], "not-confident")
        self.assertEqual(line(presence="inconclusive")["identity"], "not-confident")
        self.files = clean_input()
        self.files["engine.trivy.json"]["Results"][0]["Vulnerabilities"] = []
        self.files["advisories.json"]["libraries"][0]["advisories"] = []
        found = self.collect()["coverage"]["artifacts"][0]["components"]
        self.assertEqual([c["answer"] for c in found], ["no-known-findings", "no-known-findings"])
        self.files["collection.json"]["runs"][0]["exit_code"] = 1
        self.assertEqual(self.collect()["coverage"]["artifacts"][0]["components"][0]["answer"], "inconclusive")
        self.files = clean_input()
        self.files["collection.json"]["advisories"] = []
        self.assertEqual(self.collect()["coverage"]["artifacts"][0]["components"][1]["answer"], "no-coverage")
        self.files["inventory.json"]["artifacts"][0]["components"][1]["version"] = "in-engine-1.0"
        self.assertEqual(self.collect()["coverage"]["artifacts"][0]["components"][1]["identity"], "component-only")

    def test_what_each_source_was_asked_and_answered(self):
        source = self.collect()["scans"]["advisory_sources"][0]
        self.assertEqual((source["components"], source["answers"]), (["codec"], [{"component": "codec", "vulnerability": "SYN-2030-0002"}]))
        self.files["advisories.json"]["libraries"][0]["complete"] = False
        self.assertEqual(self.collect()["scans"]["advisory_sources"][0]["components"], [], "a part of it is not an answer")

    def test_the_sbom_given_is_the_one_scanned(self):
        as_grype(self.files)
        give_sbom(self.files)["components"].pop()
        self.refused("not the SBOM the scanner read")
        self.files = clean_input()
        as_grype(self.files)
        self.files["other.json"] = {"bomFormat": "SPDX", "components": []}
        run = self.files["collection.json"]["runs"][0]
        run["sbom"] = {"path": "other.json"}
        run["sbom_sha256"] = policy.sha256(policy.encode(self.files["other.json"]))
        self.files["inventory.json"]["artifacts"][0]["sbom"]["sha256"] = run["sbom_sha256"]
        self.refused("not a CycloneDX")

    def test_a_failed_scan_evaluates_nothing(self):
        self.files["collection.json"]["runs"][0]["exit_code"] = 1
        engine = self.collect()["coverage"]["artifacts"][0]
        self.assertEqual(engine["components"][0]["scanner"], {"identified": True, "queried": True, "evaluated": False})
        self.assertEqual((engine["components"][0]["coverage"], engine["complete"]), ("inconclusive", False))
        self.assertIn("the scan failed", engine["missing"])

    def test_an_empty_inventory_is_not_complete(self):
        engine = self.files["inventory.json"]["artifacts"][0]
        for c in engine["components"]:
            c["presence"] = "absent"
        found = self.collect()["coverage"]["artifacts"][0]
        self.assertEqual((found["total"], found["complete"]), (0, False))
        self.assertIn("no component present in the inventory", found["missing"])

    def test_an_open_inventory_is_not_complete(self):
        for change in ({"completeness": "incomplete"}, {"gaps": ["a file not read"]}):
            self.files = clean_input()
            self.files["inventory.json"]["artifacts"][0] |= change
            self.assertEqual(self.collect()["coverage"]["artifacts"][0]["missing"], ["the inventory is not complete"])

    def test_a_source_that_gave_a_part_is_not_a_check(self):
        self.files["advisories.json"]["libraries"][0]["complete"] = False
        collected = self.collect()
        codec = collected["coverage"]["artifacts"][0]["components"][1]
        self.assertEqual((codec["evaluated"], codec["advisories"], codec["advisories_incomplete"], codec["coverage"]),
                         (False, [], ["ev-advisories"], "inconclusive"))
        self.assertIn("component-not-covered", self.codes(collected))
        self.assertIn("SYN-2030-0002", str(collected["scans"]), "what it did give is still a finding")

    def test_advisories_of_another_ecosystem_are_no_check(self):
        for ecosystem in ("pypi", "maven"):
            self.files = clean_input()
            self.files["advisories.json"]["libraries"][0]["ecosystem"] = ecosystem
            collected = self.collect()
            self.assertEqual(collected["coverage"]["artifacts"][0]["components"][1]["advisories"], [])
            self.assertNotIn("SYN-2030-0002", str(collected["scans"]))

    def test_old_advisories_are_no_check(self):
        self.files["advisories.json"]["retrieved_at"] = "2030-01-01T06:00:00Z"
        self.assertIn("other-check-not-current", self.codes(self.collect()))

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

    def test_a_version_that_cannot_be_ordered_counts_as_affected(self):
        for version in ("2.0.0k", None):
            self.files = clean_input()
            self.files["inventory.json"]["artifacts"][0]["components"][1]["version"] = version
            collected = self.collect()
            self.assertEqual(collected["coverage"]["artifacts"][0]["components"][1]["versions_not_ordered"],
                             ["SYN-2030-0002", "SYN-2030-0009"])
            self.assertIn("SYN-2030-0009", str(collected["scans"]))
            self.assertLessEqual({"critical", "component-not-covered"}, self.codes(collected))
            self.assertFalse(collected["coverage"]["artifacts"][0]["components"][1]["evaluated"])

    def test_an_exploited_vulnerability_found_by_alias(self):
        library = self.files["advisories.json"]["libraries"][0]
        library["advisories"] = [{"id": "SYN-2030-0010", "aliases": ["SYN-2030-9999"], "severity": "low",
                                  "affected": [{"introduced": None, "fixed": None}]}]
        self.assertIn("known-exploited", self.codes(self.collect()))

    def test_two_sources_keep_the_worse_severity(self):
        library = self.files["advisories.json"]["libraries"][0]
        library |= {"name": "Synthetic_Engine", "ecosystem": "pypi", "scheme": "pypi"}
        library["advisories"] = [{"id": "SYN-2030-0004", "aliases": ["SYN-ALIAS-4"], "severity": "critical",
                                  "affected": [{"introduced": None, "fixed": None}]}]
        found = [f for f in self.collect()["scans"]["scans"][0]["findings"] if f["vulnerability"] == "SYN-2030-0004"]
        self.assertEqual(found, [{"vulnerability": "SYN-2030-0004", "aliases": ["SYN-ALIAS-4"], "component": "engine",
                                  "severity": "critical", "found_by": "scanner"}])

    def test_a_milder_second_source_changes_nothing(self):
        library = self.files["advisories.json"]["libraries"][0]
        library |= {"name": "Synthetic_Engine", "ecosystem": "pypi", "scheme": "pypi"}
        library["advisories"] = [{"id": "SYN-2030-0001", "aliases": [], "severity": "low",
                                  "affected": [{"introduced": None, "fixed": None}]}]
        self.assertEqual([f["severity"] for f in self.collect()["scans"]["scans"][0]["findings"]
                          if f["vulnerability"] == "SYN-2030-0001"], ["critical"])

    # --- Which component

    def twins(self, **second):
        """The codec twice in the engine, with the same name and version."""
        components = self.files["inventory.json"]["artifacts"][0]["components"]
        components.append(components[1] | {"id": "codec-2", "location": "engine.libs/other/codec.so"} | second)
        self.files["engine.trivy.json"]["Results"][0]["Vulnerabilities"].append(
            {"PkgName": "synthetic-codec", "InstalledVersion": "2.0.0", "VulnerabilityID": "SYN-2030-0010", "Severity": "HIGH"})
        return self.files["engine.trivy.json"]["Results"][0]["Vulnerabilities"][-1]

    def owners(self):
        collected = self.collect()
        return ([f["component"] for f in collected["scans"]["scans"][0]["findings"] if f["vulnerability"] == "SYN-2030-0010"],
                collected["coverage"]["artifacts"][0]["ambiguous_findings"])

    def test_a_finding_of_twins_is_of_both(self):
        self.twins()
        self.assertEqual(self.owners(), (["codec", "codec-2"], [{"vulnerability": "SYN-2030-0010",
                                                                "components": ["codec", "codec-2"]}]))

    def test_the_place_tells_twins_apart(self):
        self.twins()["PkgPath"] = "/engine.libs/other/codec.so"
        self.assertEqual(self.owners(), (["codec-2"], []))
        self.files = clean_input()
        self.twins()["PkgPath"] = "somewhere/else"
        self.assertEqual(self.owners()[0], ["codec", "codec-2"], "a place nobody inventoried decides nothing")

    def test_the_entry_of_the_sbom_tells_twins_apart(self):
        for ref, expected in (("codec-2", ["codec-2"]), ("engine", ["codec", "codec-2"]), ("0f3a", ["codec", "codec-2"])):
            with self.subTest(ref=ref):
                self.files = clean_input()
                self.twins()
                as_grype(self.files)
                self.files["engine.grype.json"]["matches"][-1]["artifact"]["id"] = ref
                self.assertEqual(self.owners()[0], expected)

    def test_the_package_url_tells_twins_apart(self):
        for own, other in (("pkg:generic/synthetic-codec@2.0.0", "pkg:pypi/synthetic-codec@2.0.0"),
                           ("pkg:maven/org.one/synthetic-codec@2.0.0", "pkg:maven/org.two/synthetic-codec@2.0.0")):
            with self.subTest(own):
                self.files = clean_input()
                self.files["inventory.json"]["artifacts"][0]["components"][1]["purl"] = own
                self.twins(purl=other)["PkgIdentifier"] = {"PURL": other}
                self.assertEqual(self.owners(), (["codec-2"], []))

    def test_names_are_only_loose_in_python(self):
        self.twins()["PkgName"] = "Synthetic_Codec"
        self.assertEqual(self.owners()[0], ["outside-inventory:Synthetic_Codec@2.0.0"])
        self.files = clean_input()
        self.files["engine.trivy.json"]["Results"][0]["Vulnerabilities"].append(
            {"PkgName": "Synthetic.Engine", "InstalledVersion": "1.0.0", "VulnerabilityID": "SYN-2030-0010", "Severity": "LOW"})
        self.assertEqual(self.owners()[0], ["engine"])

    def test_twins_with_advisories_get_one_finding_each(self):
        self.twins()
        found = [f["component"] for f in self.collect()["scans"]["scans"][0]["findings"] if f["vulnerability"] == "SYN-2030-0002"]
        self.assertEqual(found, ["codec", "codec-2"])

    def test_one_entry_does_not_cover_two_copies(self):
        """The same library twice, alike in all but the place: how many copies did the scanner read?"""
        entry = {"Name": "synthetic-codec", "Version": "2.0.0", "Identifier": {"PURL": "pkg:pypi/synthetic-codec@2.0.0"}}
        first, second = {"FilePath": "engine.libs/codec.so"}, {"FilePath": "engine.libs/other/codec.so"}
        for entries, covered in (([{}], "??"), ([{}, {}], "??"), ([first], "y?"), ([second], "?y"), ([first, first], "y?"),
                                 ([first, second], "yy"), ([first, {}], "yy"), ([{"FilePath": f"elsewhere/{i}.so"} for i in (1, 2)], "??"),
                                 ([], "nn")):
            with self.subTest(entries=entries):
                self.files = clean_input()
                self.files["collection.json"]["advisories"] = []
                components = self.files["inventory.json"]["artifacts"][0]["components"]
                components[1] |= {"purl": "pkg:pypi/synthetic-codec@2.0.0", "location": "engine.libs/codec.so"}
                components.append(components[1] | {"id": "codec-2", "location": "engine.libs/other/codec.so"})
                self.files["engine.trivy.json"]["Results"][0]["Packages"] += [entry | e for e in entries]
                collected = self.collect()
                lines = collected["coverage"]["artifacts"][0]["components"][1:]
                self.assertEqual([line["coverage"] for line in lines],
                                 [{"y": "covered", "?": "inconclusive", "n": "not-covered"}[c] for c in covered])
                for line, state in zip(lines, covered):
                    self.assertEqual("copies-not-told-apart" in line["limitations"], state == "?")
                self.assertEqual(collected["coverage"]["artifacts"][0]["complete"], covered == "yy")
                self.assertEqual("component-inconclusive" in self.codes(collected) or "component-not-covered" in self.codes(collected),
                                 covered != "yy")

    def test_entries_without_a_place_have_to_be_enough_for_all_copies(self):
        def package(i, location=None):
            return collect.Package("pypi", "", "codec", "1", location, ref=i)
        copies = {"a": package(None, "x/codec"), "b": package(None, "y/codec")}
        for entries, found in (([package("1"), package("2")], "ab"), ([package("1")], ""), ([package("a")], "a"),
                               ([package("a", "y/codec")], ""), ([package("a", "y/codec"), package("2")], ""), ([package("a"), package("2")], "ab")):
            with self.subTest(entries=entries):
                self.assertEqual("".join(i for i in copies if collect.entries_of(i, copies, entries)), found)

    # --- How the evaluation is known

    def line(self, i=0):
        return self.collect()["coverage"]["artifacts"][0]["components"][i]

    def test_without_a_finding_the_evaluation_is_inferred(self):
        self.assertEqual((self.line()["evidence"], self.line()["limitations"]), ("shown", []))      # it has a finding
        self.assertEqual(self.line(1)["evidence"], "shown")                                         # a complete answer about it
        self.files["engine.trivy.json"]["Results"][0]["Vulnerabilities"] = []
        self.files["inventory.json"]["artifacts"][0]["components"][0].pop("other_check", None)
        engine = self.collect()["coverage"]["artifacts"][0]
        self.assertEqual((engine["components"][0]["coverage"], engine["components"][0]["evidence"]), ("covered", "inferred"))
        self.assertEqual(engine["components"][0]["limitations"], ["no-list-of-comparisons", "sources-not-listed"])
        self.assertEqual(engine["evidence"], {"shown": 1, "inferred": 1, "none": 0})
        self.files["collection.json"]["runs"][0]["exit_code"] = 1
        self.assertEqual(self.line()["evidence"], "none")
        self.files = clean_input()
        self.files["collection.json"]["runs"][0]["exit_code"] = 1
        self.assertEqual(self.line()["evidence"], "none", "a finding of a scan that failed")

    def test_a_finding_of_two_copies_shows_neither(self):
        self.files["collection.json"]["advisories"] = []
        entry = {"Name": "synthetic-codec", "Version": "2.0.0", "Identifier": {"PURL": "pkg:pypi/synthetic-codec@2.0.0"}}
        self.files["inventory.json"]["artifacts"][0]["components"][1]["purl"] = "pkg:pypi/synthetic-codec@2.0.0"
        self.twins()
        self.files["engine.trivy.json"]["Results"][0]["Packages"] += [
            entry | {"FilePath": c["location"]} for c in self.files["inventory.json"]["artifacts"][0]["components"][1:]]
        self.assertEqual([self.line(i)["evidence"] for i in (1, 2)], ["inferred", "inferred"])

    def test_the_sources_of_the_database(self):
        """A database without the data for a kind of package finds nothing in it, and does not fail."""
        rpm = "pkg:rpm/some/synthetic-engine@1.0.0?upstream=synthetic-1.src.rpm&distro="
        for purl, sources, coverage, limit in (
                (None, None, "covered", "sources-not-listed"), (None, ["github", "nvd"], "covered", None),
                (None, ["nvd"], "inconclusive", "source-missing"), (None, [], "inconclusive", "source-missing"),
                (rpm + "rhel-9.4", ["rhel"], "covered", None), (rpm + "centos-7", ["rhel"], "covered", None),
                (rpm + "rhel-9.4", ["github", "debian"], "inconclusive", "source-missing"),
                (rpm + "unknown-1", ["rhel", "github"], "inconclusive", "source-missing")):
            with self.subTest(purl=purl, sources=sources):
                self.files = clean_input()
                engine = self.files["inventory.json"]["artifacts"][0]
                as_grype(self.files)
                sbom = give_sbom(self.files)
                if purl:
                    engine["components"][0]["purl"] = sbom["components"][0]["purl"] = purl
                    digest = policy.sha256(policy.encode(sbom))
                    engine["sbom"]["sha256"] = self.files["collection.json"]["runs"][0]["sbom_sha256"] = digest
                self.files["engine.grype.json"]["matches"] = []
                if sources is not None:
                    self.files["engine.grype.json"]["descriptor"]["db"]["providers"] = {s: {} for s in sources}
                line = self.line()
                self.assertEqual((line["coverage"], line["evidence"]),
                                 (coverage, "inferred" if coverage == "covered" else "none"))
                self.assertEqual(set(line["limitations"]), {"no-list-of-comparisons", "list-is-the-input"} | ({limit} if limit else set()))
                self.assertLessEqual(set(line["limitations"]), set(self.collect()["coverage"]["limitations"]))

    def test_a_package_url_of_another_version(self):
        self.files["inventory.json"]["artifacts"][0]["components"][0]["purl"] = "pkg:pypi/synthetic-engine@1.0.1"
        self.refused("another version")
        self.files["inventory.json"]["artifacts"][0]["components"][0]["purl"] = "pkg:pypi//"
        self.refused("not a package URL")

    def test_the_version_of_a_distribution_package(self):
        """A report writes it in parts, and its URL whole."""
        p = collect.package("lib", "1:1.1.1k-9.el8", "pkg:rpm/some/lib@1.1.1k-9.el8?epoch=1&distro=some-8", source="lib-source")
        self.assertEqual((p.ecosystem, p.namespace, p.name, p.version, p.distribution), ("rpm", "some", "lib", "1.1.1k-9.el8", "some-8"))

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

    def test_the_worst_severity_known_counts(self):
        """One source must not make another's Critical disappear, and one that says nothing changes nothing."""
        for own, related, said in (("Negligible", ["Critical"], "critical"), ("High", ["Medium"], "high"), ("Low", [], "low"), ("High", ["Unknown"], "high"),
                                   ("Medium", ["Low", "High"], "high"), ("Unknown", ["High"], "unknown"), (None, ["Critical"], "unknown"), ("High", [None], "high")):
            with self.subTest(own=own, related=related):
                match = {"vulnerability": {"severity": own}, "relatedVulnerabilities": [{"severity": r} for r in related]}
                self.assertEqual(collect.severity(collect.worst(match)), said)
        self.assertEqual(collect.worst({"vulnerability": {"severity": "Low"}}), "Low")
        report = {"descriptor": {"name": "grype", "version": "1", "db": {"status": {"built": "2030-01-02T06:00:00Z"}}}, "matches": [{
            "vulnerability": {"id": "SYN-2030-0001", "severity": "Low"}, "artifact": {"name": "engine", "version": "1.0.0"},
            "relatedVulnerabilities": [{"id": "SYN-ALIAS-0001", "severity": "Critical"}]}]}
        self.assertEqual(collect.read_grype(report)["findings"][0]["severity"], "Critical")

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
        self.assertIn("engine (amd64): of 2 components, 1 identified and 1 queried by the scanner, 2 evaluated; complete",
                      done.stdout)
        self.assertEqual({p.name for p in out.iterdir()}, {"inventory.json", "scans.json", "kev.json", "coverage.json"})
        before = copy.deepcopy({p.name: p.read_bytes() for p in self.dir.iterdir()})
        self.assertNotEqual(run(self.dir).returncode, 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir()}, before)
        (self.dir / "kev-catalog.json").write_text("{}")
        self.assertEqual(run().returncode, 2)
        self.assertEqual(list(out.iterdir()), [], "an earlier result must not stay")


if __name__ == "__main__":
    unittest.main(verbosity=2)
