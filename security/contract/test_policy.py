"""Offline tests of the security contract (item 13.3), on synthetic fixtures only."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import jsonschema

sys.path.insert(0, str(Path(__file__).resolve().parent))
import policy  # noqa: E402

ENGINE, PANEL, LIBRARY, HELPER = "a" * 64, "b" * 64, "d" * 64, "e" * 64
OUTSIDE = policy.base_outside()
OWN_RULES = policy.policy_sha256()
# The least that forbids a second thread, in Docker's format.
PROFILE = {"defaultAction": "SCMP_ACT_ERRNO", "archMap": [{"architecture": "SCMP_ARCH_X86_64", "subArchitectures": []}], "syscalls": [
    {"names": ["read"], "action": "SCMP_ACT_ALLOW"}, {"names": ["clone3"], "action": "SCMP_ACT_ERRNO", "errnoRet": 38},
    {"names": ["clone"], "action": "SCMP_ACT_ALLOW", "args": [{"index": 0, "value": 0x10000, "op": "SCMP_CMP_MASKED_EQ"}]}]}


def evaluated(*changes, rebound=True):
    """`rebound`: whoever changed the inventory also made the record of the content again."""
    documents, sboms, now, execution = policy.base_case()
    root = {"documents": documents, "sboms": sboms, **policy.base_outside()}
    policy.apply_changes(root, list(changes))
    if rebound and all(isinstance(root["documents"].get(k), dict) for k in ("content", "inventory")):
        policy.bind_content(root["documents"], root["observations"])
    result = policy.evaluate(now=now, execution=execution, **root)
    assert policy.structure_errors("result", result) == []
    return result


def change(path, value):
    return {"path": ["documents", *path], "set": value}


class StructureTests(unittest.TestCase):
    def test_schema_is_valid_and_closed(self):
        schema = json.loads((policy.HERE / "contract.schema.json").read_text())
        jsonschema.Draft202012Validator.check_schema(schema)
        self.assertLessEqual({*policy.DOCUMENTS, "trust", "result", "approval"}, set(schema["$defs"]))

        def objects(node):
            if isinstance(node, dict):
                if "properties" in node and node.get("type") == "object" and "allOf" not in node:   # that one's cases are closed
                    yield node
                for value in node.values():
                    yield from objects(value)
            elif isinstance(node, list):
                for value in node:
                    yield from objects(value)
        for node in objects(schema["$defs"]):
            self.assertIs(node.get("additionalProperties"), False, list(node["properties"]))

    def test_every_required_field_is_required(self):
        documents = policy.base_case()[0]
        for name in policy.DOCUMENTS:
            for field in documents[name]:
                with self.subTest(document=name, field=field):
                    self.assertTrue(policy.structure_errors(name, {k: v for k, v in documents[name].items() if k != field}))

    def test_impossible_date_and_repeated_ids(self):
        documents = policy.base_case()[0]
        documents["kev"]["retrieved_at"] = "2030-02-30T00:00:00Z"
        self.assertTrue(policy.structure_errors("kev", documents["kev"]))
        documents["evidence"]["records"] *= 2
        self.assertTrue(policy.structure_errors("evidence", documents["evidence"]))

    def test_valid_structure_is_not_eligibility(self):
        result = evaluated(change(["decisions", "decisions"], []))
        self.assertTrue(result["structure"]["valid"])
        self.assertFalse(result["baseline_eligible"])


class PolicyTests(unittest.TestCase):
    def test_clean_case(self):
        result = evaluated()
        self.assertTrue(result["baseline_eligible"])
        self.assertFalse(result["solution_eligible"], "a pending artifact keeps the whole solution not eligible")
        self.assertEqual({a["name"]: a["eligible"] for a in result["artifacts"]},
                         {"engine": True, "panel": True, "server": False, "library": True, "helper": True, "generator": False})
        self.assertEqual({a["name"]: a["level"] for a in result["artifacts"]},
                         {"engine": "P1", "panel": "P1", "server": "P4", "library": "P3", "helper": "P2", "generator": "P4"})
        self.assertEqual({f["vulnerability"]: (f["verdict"], f["applicability"], f["known_exploited"])
                          for f in result["artifacts"][0]["findings"]},
                         {"SYN-2030-0001": ("released", "shown-not-applicable", False),
                          "SYN-2030-0002": ("released", "shown-not-applicable", True),
                          "SYN-2030-0003": ("excepted", "assumed-applicable", False),
                          "SYN-2030-0004": ("recorded", "assumed-applicable", False)})

    def test_negative_controls(self):
        controls = policy.registered_controls()
        self.assertGreaterEqual(len(controls), 184)
        self.assertEqual(len({c["id"] for c in controls}), len(controls))
        for control in controls:
            with self.subTest(control=control["id"]):
                self.assertEqual(policy.run_control(control), "detected")

    def test_controls_mean_nothing_if_the_clean_case_is_refused(self):
        with patch.object(policy, "MAX_AGE", timedelta(0)):
            outcomes = {c["outcome"] for c in policy.run_controls(datetime.now(timezone.utc))["controls"]}
        self.assertEqual(outcomes, {"error"})

    def test_a_refused_exception_is_always_reported(self):
        """The finding blocks in any case. What an exception that cannot apply leaves is its note."""
        exception = policy.base_case()[0]["exceptions"]["exceptions"][0]
        findings = ["documents", "scans", "scans", 0, "findings", 2]
        for name, changes in {
                "exploited, high": [change(["kev", "vulnerabilities"], [exception["vulnerability"]])],
                "critical": [{"path": [*findings, "severity"], "set": "critical"}],
                "unknown": [{"path": [*findings, "severity"], "set": "unknown"}],
                "medium": [{"path": [*findings, "severity"], "set": "medium"}]}.items():
            with self.subTest(name):
                engine = evaluated(*changes)["artifacts"][0]
                self.assertIn(("exception-not-used", f"{exception['id']}: exceptions exist only for High "
                               "vulnerabilities not known to be exploited"),
                              [(n["code"], n["detail"]) for n in engine["notes"]])
                self.assertNotEqual(engine["findings"][2]["verdict"], "excepted")

    # --- What bounds a decision or an exception

    def finding(self, number, *changes):
        """The finding's line and the notes of the statements that were not used."""
        engine = evaluated(*changes)["artifacts"][0]
        return engine["findings"][number]["verdict"], [n["detail"].split(": ", 1)[1] for n in engine["notes"]]

    def test_the_last_moment_and_the_longest_time(self):
        decision, given = ["decisions", "decisions", 0], policy.parse_time("2030-01-02T06:00:00Z")
        for days, seconds, used in ((90, 0, True), (90, 1, False)):
            with self.subTest(days=days, seconds=seconds):
                ends = change([*decision, "expires_at"], policy.format_time(given + timedelta(days=days, seconds=seconds)))
                self.assertEqual(self.finding(0, ends)[0], "released" if used else "blocks")

    def test_why_a_condition_does_not_count(self):
        runs, other = ["executions", "records"], "5" * 64
        said = {
            "another image uses it in this context": change([*runs, 1, "use", "image_sha256"], other),
            "a run was on another architecture": change([*runs, 1, "use", "architecture"], "arm64"),
            "a run had another configuration": change([*runs, 1, "use", "configuration_sha256"], None),
            "a run does not say which image it was": {"path": ["documents", *runs, 1, "use"], "remove": True},
            "an image it names has no run recorded in this context": {"path": ["documents", *runs, 2], "remove": True},
            "no configuration with that digest was found to enforce no-new-threads in this evaluation": {"path": ["conditions"], "set": {}},
            "evidence ev-none does not exist": change([*runs, 2, "evidence"], ["ev-none"]),
        }
        for why, changed in said.items():
            with self.subTest(why):
                self.assertEqual(self.finding(0, changed), ("blocks", [why]))
        self.assertEqual(self.finding(0), ("released", []))

    def test_why_what_was_seen_does_not_show_the_condition(self):
        """The documents say the same in all of these: only what was read of the run is another."""
        container = {"image_sha256": "5" * 64, "architecture": "amd64", "conditions": ["no-new-threads"], "isolated": True}
        at = ["runs", 0, "containers"]
        said = {
            "no run of this context was read in this evaluation": {"path": ["runs", 0, "context"], "set": "another-cloud"},
            "the record of a run was not accepted: damaged": {"path": ["runs"], "append": {"error": "damaged"}},
            "a run did not end well, or did not try what has to be refused": {"path": ["runs", 0, "complete"], "set": False},
            "a run is older than 30 days, or dated in the future": {"path": ["runs", 0, "finished_at"], "set": "2029-12-03T11:59:59Z"},
            "a container of another image ran in this context": {"path": at, "append": container},
            "a container ran on another architecture": {"path": [*at, 1, "architecture"], "set": "arm64"},
            "a container ran without no-new-threads": {"path": [*at, 1, "conditions"], "set": []},
            "an image it names was not seen to run": {"path": [*at, 1], "remove": True},
        }
        for why, changed in said.items():
            with self.subTest(why):
                verdict, notes = self.finding(0, changed)
                self.assertEqual((verdict, notes[0]), ("blocks", why))
        self.assertEqual(self.finding(0, {"path": ["runs", 0, "finished_at"], "set": "2029-12-03T12:00:00Z"})[0], "released")
        self.assertEqual(self.finding(0, {"path": ["runs", 0, "finished_at"], "set": "2030-01-02T12:00:00Z"})[0], "released")
        # A run of another context, whatever it was, is not this one's.
        self.assertEqual(self.finding(0, {"path": ["runs"], "append": OUTSIDE["runs"][0] | {
            "context": "another-cloud", "complete": False, "containers": [container | {"conditions": []}]}})[0], "released")

    def test_a_decision_is_for_the_severity_it_was_given_for(self):
        """Better or equal, it stays. Worse, somebody has to decide again."""
        severity, given = ["scans", "scans", 0, "findings", 0, "severity"], ["decisions", "decisions", 0, "severity"]
        for before, now, used in (("critical", "high", True), ("critical", "critical", True), ("high", "critical", False),
                                  ("critical", "unknown", False), ("low", "high", False), ("unknown", "critical", True)):
            with self.subTest(before=before, now=now):
                verdict, notes = self.finding(0, change(severity, now), change(given, before))
                self.assertEqual(verdict, "released" if used else "blocks")
                self.assertEqual(notes, [] if used else [f"given for {before}, and it is {now} now"])

    def test_a_run_in_another_context_is_not_this_one(self):
        """Nor does it spoil it: each context has its own decision."""
        run = policy.base_case()[0]["executions"]["records"][1]
        run |= {"context": "another-cloud", "use": run["use"] | {"image_sha256": "5" * 64}}
        self.assertEqual(self.finding(0, {"path": ["documents", "executions", "records"], "append": run})[0], "released")
        run |= {"context": OUTSIDE["context"], "artifact_sha256": PANEL}
        self.assertEqual(self.finding(0, {"path": ["documents", "executions", "records"], "append": run})[0], "released")

    def test_a_condition_binds_whatever_the_classification(self):
        self.assertEqual(self.finding(1, change(["decisions", "decisions", 1, "condition"], {
            "name": "no-new-threads", "configuration_sha256": "8" * 64, "images": ["5" * 64]}))[0], "blocks")

    def test_not_applicable_by_the_code_alone_is_for_high_at_the_most(self):
        """A High one may rest on what the file does not call. A critical or an unknown one may not."""
        severity, bare = ["scans", "scans", 0, "findings", 0, "severity"], {"path": ["documents", "decisions", "decisions", 0, "condition"], "remove": True}
        for level, verdict in (("high", "released"), ("critical", "blocks"), ("unknown", "blocks")):
            with self.subTest(level):
                self.assertEqual(self.finding(0, change(severity, level), bare)[0], verdict)
        self.assertEqual(self.finding(0, bare, change(["decisions", "decisions", 0, "classification"], "component-absent"))[0], "released")

    def test_a_file_for_any_architecture_has_decisions_for_any(self):
        """It is the same file everywhere. An image is not: its index names other files."""
        any_ = [change(["inventory", "artifacts", 0, "architecture"], "any"), change(["exceptions", "exceptions", 0, "architecture"], "any")]
        self.assertEqual(self.finding(2, *any_)[0], "excepted")
        self.assertEqual(self.finding(2, any_[0])[0], "blocks")

    def test_candidate_isolated_and_left_out(self):
        broken = change(["provenance", "records", 1, "integrity"], "invalid")
        isolated = {"excluded": True, "evidence": ["ev-condition"]}
        result = evaluated(broken, change(["inventory", "artifacts", 1, "isolation"], isolated))
        self.assertTrue(result["baseline_eligible"])
        self.assertFalse(result["artifacts"][1]["eligible"])
        self.assertFalse(result["solution_eligible"])
        result = evaluated(broken, change(["inventory", "artifacts", 1, "isolation"], isolated | {"evidence": ["ev-none"]}))
        self.assertFalse(result["baseline_eligible"])

    def test_isolation_does_not_help_a_required_artifact(self):
        result = evaluated(change(["provenance", "records", 0, "integrity"], "invalid"),
                           change(["inventory", "artifacts", 0, "isolation"], {"excluded": True, "evidence": ["ev-condition"]}))
        self.assertFalse(result["baseline_eligible"])

    def test_pending_artifact_is_never_eligible(self):
        result = evaluated(change(["inventory", "artifacts", 1, "role"], "pending"))
        self.assertTrue(result["baseline_eligible"])
        self.assertEqual([r["code"] for r in result["artifacts"][1]["blocking"]], ["evaluation-pending"])
        self.assertFalse(result["artifacts"][1]["eligible"])

    def test_age_limits(self):
        documents, sboms, now, execution = policy.base_case()
        at = policy.parse_time(documents["kev"]["retrieved_at"])
        self.assertTrue(policy.evaluate(documents, sboms, now, execution, **OUTSIDE)["baseline_eligible"])
        documents["controls"]["executed_at"] = documents["kev"]["retrieved_at"]
        self.assertTrue(policy.evaluate(documents, sboms, at + timedelta(hours=24), execution, **OUTSIDE)["baseline_eligible"])
        self.assertFalse(policy.evaluate(documents, sboms, at + timedelta(hours=24, seconds=1), execution, **OUTSIDE)["baseline_eligible"])

    # --- Provenance: what the documents say, what was verified, and against whom

    def test_the_documents_alone_never_reach_eligibility(self):
        documents, sboms, now, execution = policy.base_case()
        result = policy.evaluate(documents, sboms, now, execution, **OUTSIDE | {"verification": {}})
        self.assertTrue(result["consistent_as_declared"])
        self.assertFalse(result["baseline_eligible"])
        self.assertEqual({a["name"]: (a["provenance"], a["consistent_as_declared"], a["eligible"]) for a in result["artifacts"]},
                         {"engine": ("declared", True, False), "panel": ("declared", True, False), "server": ("absent", False, False),
                          "library": ("declared", True, False), "helper": ("declared", True, False), "generator": ("absent", False, False)})
        self.assertEqual({a["level"] for a in result["artifacts"]}, {"P4"}, "no level without a check made here")
        self.assertEqual([r["code"] for r in result["artifacts"][0]["blocking"]], [policy.DECLARED_ONLY])

    def test_consistent_as_declared_is_not_a_way_around_a_finding(self):
        result = evaluated({"path": ["verification", ENGINE], "remove": True}, change(["decisions", "decisions"], []))
        self.assertFalse(result["artifacts"][0]["consistent_as_declared"])
        self.assertFalse(result["consistent_as_declared"])
        self.assertTrue(evaluated()["consistent_as_declared"])
        self.assertFalse(evaluated(change(["kev", "retrieved_at"], "2030-01-01T00:00:00Z"))["consistent_as_declared"])

    def test_two_signatures(self):
        """That of the artifact may be absent. That of the attestation may not."""
        for field, states in ((["artifact_signature"], {"verified": "verified", "absent": "verified", "inconclusive": "inconclusive",
                                                        "invalid": "invalid"}),
                              (["attestation", "signature"], {"verified": "verified", "absent": "inconclusive",
                                                              "inconclusive": "inconclusive", "invalid": "invalid"})):
            for status, expected in states.items():
                with self.subTest(field=field, status=status):
                    result = evaluated(change(["provenance", "records", 0, *field], status))
                    self.assertEqual(result["artifacts"][0]["provenance"], expected)

    def test_every_state_of_every_check(self):
        """Only one combination of the stated checks is good. Any other status, in any field, is not."""
        for field in (["integrity"], ["attestation", "status"], ["attestation", "signature"], ["issuer", "status"],
                      ["source", "status"], ["build", "status"]):
            for status in ("absent", "inconclusive", "invalid"):
                with self.subTest(field=field, status=status):
                    self.assertFalse(evaluated(change(["provenance", "records", 0, *field], status))["baseline_eligible"])

    def test_the_verifier_did_not_confirm(self):
        for answer, expected in (({"error": "offline"}, "inconclusive"), ({}, "invalid"),
                                 (OUTSIDE["verification"][PANEL], "invalid")):
            with self.subTest(answer=answer):
                result = evaluated({"path": ["verification", ENGINE], "set": answer})
                self.assertEqual(result["artifacts"][0]["provenance"], expected)

    def test_an_expectation_is_for_one_version(self):
        result = evaluated({"path": ["trust", "identities", 0, "version"], "set": "1.0.1"})
        self.assertEqual(result["artifacts"][0]["provenance"], "inconclusive")
        self.assertFalse(evaluated({"path": ["trust", "identities"], "append": OUTSIDE["trust"]["identities"][0]})["structure"]["valid"])

    def test_the_file_of_expected_identities_is_valid(self):
        trusted = json.loads(policy.TRUST.read_text())
        self.assertEqual(policy.structure_errors("trust", trusted), [])
        # Whom the project trusts, written twice: an identity enters the file and this list together, in
        # a change that says why. An empty file approves nothing.
        self.assertEqual([policy.expectation_key(i) for i in trusted["identities"]], [])

    # --- The four levels

    def test_a_signed_file_names_its_key(self):
        """And only a signed file: the other statements are checked with the publisher's certificate."""
        trust = policy.base_outside()["trust"]
        identity = trust["identities"][2]
        for statement, key, good in (("signature", "a2V5", True), ("signature", None, False), ("publication", "a2V5", False),
                                     ("detached-signature", "a2V5", True), ("detached-signature", None, False), ("release", "a2V5", False)):
            with self.subTest(statement=statement, key=key):
                identity["statement"] = statement
                identity.pop("public_key", None)
                identity |= {"public_key": key} if key else {}
                self.assertEqual(policy.structure_errors("trust", trust) == [], good)

    def test_a_signature_is_level_3(self):
        """With the same five conditions."""
        observed = {**OUTSIDE["verification"][LIBRARY], "statement": "signature"}
        signed = [{"path": ["verification", LIBRARY], "set": observed}, {"path": ["trust", "identities", 2, "statement"], "set": "signature"},
                  {"path": ["trust", "identities", 2, "public_key"], "set": "a2V5"},
                  change(["provenance", "records", 2, "attestation", "statement"], "signature")]
        self.assertFalse(self.level3(*signed)["eligible"], "the approval was for a publication")
        self.assertTrue(self.level3(*signed, change(["p3_approvals", "approvals", 0, "identity", "statement"], "signature"))["eligible"])

    def level3(self, *changes):
        return evaluated(*changes)["artifacts"][3]

    def test_level_3_needs_its_five_conditions_and_nothing_else_does(self):
        result = self.level3(change(["p3_approvals", "approvals"], []), change(["executions", "records"], []),
                             change(["publications", "records"], []))
        self.assertEqual({r["code"] for r in result["blocking"]}, {"p3-not-approved", "p3-isolation-not-shown", "p3-next-version-not-known"})
        others = evaluated(change(["p3_approvals", "approvals"], []))["artifacts"]
        self.assertEqual([a["name"] for a in others if a["eligible"]], ["engine", "panel", "helper"])

    def test_the_last_moment_of_an_approval(self):
        approval = ["p3_approvals", "approvals", 0]
        early = change(["evidence", "records", 9, "collected_at"], "2029-10-20T00:00:00Z")
        both = change(["evidence", "records", 10, "collected_at"], "2029-10-20T00:00:00Z")
        given = change([*approval, "accepted_at"], "2029-10-21T00:00:00Z")
        now = policy.base_case()[2]
        for moved, eligible in ((1, True), (0, False)):
            with self.subTest(seconds=moved):
                ends = change([*approval, "expires_at"], policy.format_time(now + timedelta(seconds=moved)))
                self.assertIs(self.level3(early, both, given, ends)["eligible"], eligible)

    def test_an_old_evidence_does_not_renew(self):
        """The limits themselves: 30 days before the approval, and the moment of the approval."""
        accepted = policy.parse_time(policy.base_case()[0]["p3_approvals"]["approvals"][0]["accepted_at"])
        for age, eligible in ((timedelta(days=30), True), (timedelta(days=30, seconds=1), False), (timedelta(0), True), (timedelta(seconds=-1), False)):
            with self.subTest(age=str(age)):
                moved = change(["evidence", "records", 10, "collected_at"], policy.format_time(accepted - age))
                self.assertIs(self.level3(moved)["eligible"], eligible)

    def test_one_good_approval_is_enough(self):
        expired = policy.base_case()[0]["p3_approvals"]["approvals"][0] | {
            "id": "p3-0", "accepted_at": "2029-10-01T00:00:00Z", "expires_at": "2029-11-01T00:00:00Z"}
        self.assertTrue(self.level3({"path": ["documents", "p3_approvals", "approvals"], "append": expired})["eligible"])

    def test_what_does_not_compute_may_be_compared_in_another_way(self):
        """Said in the inventory, so an approval given before that does not count: it is for another inventory."""
        by_output = change(["p3_approvals", "approvals", 0, "comparison", "method"], "output-by-output")
        documents = policy.base_case()[0]
        documents["inventory"]["artifacts"][3]["computes"] = False
        digest = policy.sha256(policy.encode(documents["inventory"]["artifacts"][3]))
        computes = change(["inventory", "artifacts", 3, "computes"], False)
        self.assertFalse(self.level3(by_output, computes)["eligible"])
        self.assertTrue(self.level3(by_output, computes, change(["p3_approvals", "approvals", 0, "inventory_sha256"], digest))["eligible"])

    def test_no_level_releases_a_finding(self):
        for artifact, scan in ((0, 0), (3, 2), (4, 3)):
            finding = policy.base_case()[0]["scans"]["scans"][0]["findings"][0] | {"vulnerability": "SYN-2030-0010"}
            for severity in ("critical", "unknown"):
                with self.subTest(artifact=artifact, severity=severity):
                    component = policy.base_case()[0]["inventory"]["artifacts"][artifact]["components"][0]["id"]
                    result = evaluated({"path": ["documents", "scans", "scans", scan, "findings"],
                                        "append": finding | {"component": component, "severity": severity}})
                    self.assertFalse(result["artifacts"][artifact]["eligible"])
                    self.assertFalse(result["baseline_eligible"])

    def test_an_experiment_is_never_eligible(self):
        """Also with everything verified."""
        result = evaluated(change(["inventory", "artifacts", 1, "role"], "experiment"),
                           change(["inventory", "artifacts", 1, "isolation"], {"excluded": True, "evidence": ["ev-condition"]}))
        self.assertTrue(result["baseline_eligible"])
        self.assertEqual([r["code"] for r in result["artifacts"][1]["blocking"]], ["experiment-only"])

    def test_what_is_left_out_is_never_eligible(self):
        result = evaluated(change(["inventory", "artifacts", 1, "isolation"], {"excluded": True, "evidence": ["ev-condition"]}))
        self.assertTrue(result["baseline_eligible"])
        self.assertEqual([r["code"] for r in result["artifacts"][1]["blocking"]], ["left-out"])
        self.assertFalse(result["artifacts"][1]["consistent_as_declared"])

    def test_each_level_asks_its_own_question(self):
        """The comparison with the source for P2, the verifier for the others: neither stands in for the other."""
        documents, files = policy.base_case()[0], {a["sha256"]: Path(a["name"]) for a in policy.base_case()[0]["inventory"]["artifacts"]}
        with (patch.object(policy, "by_digest", return_value=files), patch.object(policy.verify, "attestation", return_value="verifier"),
              patch.object(policy.verify, "signature", return_value="signature"), patch.object(policy.verify, "openpgp", return_value="openpgp"),
              patch.object(policy.sources, "compare", return_value="source")):
            found = policy.verify_artifacts(Path(), documents, OUTSIDE["trust"], "gh")
            self.assertEqual(found, {ENGINE: "verifier", PANEL: "verifier", LIBRARY: "verifier", HELPER: "source"})
            trust = policy.base_outside()["trust"]
            for statement, asked in (("signature", "signature"), ("detached-signature", "openpgp"), ("release", "verifier")):
                trust["identities"][2] |= {"statement": statement, "public_key": "synthetic"}
                self.assertEqual(policy.verify_artifacts(Path(), documents, trust, "gh")[LIBRARY], asked)

    # --- Identity of the components

    def test_the_content_whoever_made_the_record_again(self):
        """Codes that a stale record would hide: here the record is made again for each change."""
        def codes(*changes):
            return {b["code"] for b in evaluated(*changes)["artifacts"][0]["blocking"]}
        first = ["content", "records", 0]
        self.assertFalse({"content-of-another", "absent-but-seen", "content-not-explained", "advisory-left-out"} & codes())
        self.assertIn("content-of-another", codes({"path": ["observations", ENGINE, "subject_sha256"], "set": "9" * 64}))
        # Only the explanation names what the inventory calls absent.
        gone = [change(["inventory", "artifacts", 0, "components", 1, "presence"], "absent"), {"path": ["observations", ENGINE, "names", 1], "remove": True}]
        self.assertIn("absent-but-seen", codes(*gone))
        for ids in (["ev-nobody"], ["ev-raw"]):
            raw = {"path": ["documents", "evidence", "records"], "append": policy.base_case()[0]["evidence"]["records"][1] | {"id": "ev-raw", "sanitized": False}}
            self.assertIn("content-not-explained", codes(raw, change([*first, "files", 0, "evidence"], ids)))
        # An answer under another name of a finding is that finding.
        for vulnerability, left_out in (("SYN-2030-0002", False), ("SYN-ALIAS-0002", False), ("SYN-2030-0009", True)):
            answer = {"path": ["documents", "scans", "advisory_sources", 0, "answers"], "append": {"component": "codec", "vulnerability": vulnerability}}
            self.assertEqual("advisory-left-out" in codes(answer), left_out, vulnerability)

    def test_nothing_twice_in_the_content(self):
        document = policy.base_case()[0]["content"]
        record = document["records"][0]
        self.assertEqual(policy.structure_errors("content", document), [])
        for records in ([record, record], [record | {"files": record["files"] * 2}], [record | {"names": record["names"] * 2}]):
            self.assertTrue(policy.structure_errors("content", document | {"records": records}))

    def test_what_is_a_version(self):
        for text, known in (("1.0", True), ("20260101", True), ("v3", True), ("latest", False), ("main", False), ("in-engine-2.0", False), ("unknown 2", False), (None, False)):
            self.assertEqual(policy.known_version(text), known, text)
        copies = {policy.stated_version({"version": None, "copy": {"files_sha256": d * 64}}) for d in "12"}
        self.assertEqual(len(copies), 2, "a decision about one copy is not about another")
        self.assertEqual((policy.stated_version({"version": "1.0"}), policy.stated_version({"version": None})), ("1.0", None))

    def test_the_rules_have_every_file_in_their_digest(self):
        """A change in any of them is another policy, and an approval is for one."""
        import shutil
        with tempfile.TemporaryDirectory() as temp:
            here = Path(temp, "contract")
            shutil.copytree(policy.HERE, here, ignore=shutil.ignore_patterns("__pycache__"))
            with patch.object(policy, "HERE", here):
                before = policy.policy_sha256()
                self.assertEqual(before, OWN_RULES)
                for name in ("policy.py", "observe.py", "marks.json", "sources.py", "verify.py", "contract.schema.json", "fixtures/base.json", "fixtures/controls.json"):
                    data = (here / name).read_bytes()
                    (here / name).write_bytes(data + b"\n")
                    self.assertNotEqual(policy.policy_sha256(), before, name)
                    (here / name).write_bytes(data)

    def test_two_copies_are_two_components(self):
        copy_of_codec = policy.base_case()[0]["inventory"]["artifacts"][0]["components"][1] | {"id": "codec-2", "location": "other"}
        result = evaluated({"path": ["documents", "inventory", "artifacts", 0, "components"], "append": copy_of_codec})
        self.assertIn("sbom-and-inventory-differ", policy.reason_codes(result))

    def test_parent(self):
        for parent in ("nobody", "codec"):
            self.assertFalse(evaluated(change(["inventory", "artifacts", 0, "components", 1, "parent"], parent))["structure"]["valid"])

    def test_no_rule_names_a_product_or_a_vulnerability(self):
        text = (policy.HERE / "policy.py").read_text().lower()
        for word in ("duckdb", "pyarrow", "synthea", "brotli", "cve-", "3.10", "aws", "gcp", "azure"):
            self.assertNotIn(word, text)


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.result = evaluated()
        self.now = policy.parse_time(self.result["evaluated_at"]) + timedelta(hours=1)

    def errors(self, result=None, context=OUTSIDE["context"], asked=OUTSIDE["context"], **fields):
        data = policy.encode(result or self.result)
        approval = {"contract_version": policy.VERSION, "result_sha256": policy.sha256(data), "artifacts": [ENGINE, PANEL, LIBRARY, HELPER],
                    "context": context, "approved_by": "approver", "approved_at": policy.format_time(self.now)} | fields
        return policy.approval_errors(approval, data, self.now, OUTSIDE["trust"], asked)

    def test_approval(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(artifacts=[ENGINE, LIBRARY, HELPER]), [])

    def test_refused(self):
        refused = {
            "another result": {"result_sha256": "0" * 64}, "pending artifact": {"artifacts": [ENGINE, LIBRARY, HELPER, "c" * 64]},
            "required left out": {"artifacts": [PANEL]}, "one required left out": {"artifacts": [ENGINE, LIBRARY]},
            "for another cloud": {"context": "another-cloud"}, "used in another cloud": {"asked": "another-cloud"},
            "both for another cloud": {"context": "another-cloud", "asked": "another-cloud"}, "an experiment": {"artifacts": [ENGINE, LIBRARY, HELPER, "f" * 64]}, "no approver": {"approved_by": ""},
            "before the evaluation": {"approved_at": "2030-01-01T00:00:00Z"}, "future": {"approved_at": "2030-01-02T23:00:00Z"},
            "not eligible": {"result": evaluated(change(["exceptions", "exceptions"], []))},
            "baseline refused, artifacts eligible": {"result": evaluated(
                change(["kev", "retrieved_at"], "2030-01-01T00:00:00Z"))},
            "other rules": {"result": self.result | {"policy_sha256": "0" * 64}},
            "other expected identities": {"result": self.result | {"trust_sha256": "0" * 64}},
            "nothing verified": {"result": evaluated({"path": ["verification", ENGINE], "remove": True})},
        }
        for name, fields in refused.items():
            with self.subTest(name):
                self.assertTrue(self.errors(**fields))
        self.assertTrue(policy.approval_errors(None, policy.encode(self.result), self.now, OUTSIDE["trust"], OUTSIDE["context"]))
        self.assertTrue(policy.approval_errors({}, b"", self.now, OUTSIDE["trust"], OUTSIDE["context"]))


class CommandTests(unittest.TestCase):
    """The program as a pipeline would call it, on the clean case moved to the present."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        documents, sboms, base_now, _ = policy.base_case()
        shift = datetime.now(timezone.utc) - base_now

        def move(node):
            if isinstance(node, dict):
                return {k: policy.format_time(policy.parse_time(v) + shift) if k.endswith("_at") else move(v)
                        for k, v in node.items()}
            return [move(v) for v in node] if isinstance(node, list) else node
        self.runs = move(OUTSIDE["runs"])
        for name, content in documents.items():
            if name != "controls":
                (self.dir / f"{name}.json").write_bytes(policy.encode(move(content)))
        for name, data in sboms.items():
            (self.dir / name).write_bytes(data)
        # Outside the evaluated directory: the expected identities, and a verifier that is not there.
        self.outside = tempfile.TemporaryDirectory()
        self.addCleanup(self.outside.cleanup)
        self.trust = Path(self.outside.name) / "trust.json"
        self.trust.write_bytes(policy.encode(OUTSIDE["trust"]))

    def run_policy(self, command="evaluate", *options, trust=None, context=OUTSIDE["context"]):
        return subprocess.run([sys.executable, str(policy.HERE / "policy.py"), command, str(self.dir), "--trust",
                               str(trust or self.trust), *(["--context", context] if context else []), *options], capture_output=True, text=True)

    def main(self, *options, conditions=None, verification=None, runs=None, observations=None):
        """The program in this process, with the synthetic answers in the place of the verifier's."""
        output = io.StringIO()
        with (patch.object(sys, "argv", ["policy.py", *options, "--trust", str(self.trust), "--context", OUTSIDE["context"]]), redirect_stdout(output),
              patch.object(policy, "verify_artifacts", return_value=OUTSIDE["verification"] if verification is None else verification),
              patch.object(policy, "observed_content", return_value=OUTSIDE["observations"] if observations is None else observations),
              patch.object(policy, "observed_runs", return_value=self.runs if runs is None else runs),
              patch.object(policy, "observed_conditions", return_value=conditions or OUTSIDE["conditions"])):
            return policy.main(), output.getvalue()

    def approve(self):
        data = (self.dir / "result.json").read_bytes()
        (self.dir / "approval.json").write_bytes(policy.encode({
            "contract_version": policy.VERSION, "result_sha256": policy.sha256(data), "artifacts": [ENGINE, LIBRARY, HELPER],
            "context": OUTSIDE["context"], "approved_by": "approver", "approved_at": policy.format_time(datetime.now(timezone.utc))}))
        return self.run_policy("check-approval").returncode

    def test_evaluate_and_approve(self):
        code, output = self.main("evaluate", str(self.dir), "--execution", "run-1")
        self.assertEqual(code, 0, output)
        self.assertNotEqual(self.run_policy("check-approval").returncode, 0, "eligible is not approved")
        self.assertEqual(self.approve(), 0)

    def test_a_context_is_needed_and_does_not_change(self):
        self.assertEqual(self.main("evaluate", str(self.dir), "--execution", "run-1")[0], 0)
        self.assertEqual(self.approve(), 0)
        self.assertNotEqual(self.run_policy("check-approval", context="another-cloud").returncode, 0)
        for command in ("evaluate", "check-approval"):
            done = self.run_policy(command, context=None)
            self.assertEqual(done.returncode, 2)
            self.assertIn("--context is needed", done.stderr)

    def test_without_a_verification_there_is_nothing_to_approve(self):
        # Without the one finding whose decision needs a configuration: here only the verification is missing.
        scans = json.loads((self.dir / "scans.json").read_text())
        del scans["scans"][0]["findings"][0]
        (self.dir / "scans.json").write_bytes(policy.encode(scans))
        code, output = self.main("evaluate", str(self.dir), "--execution", "run-1", verification={})
        self.assertEqual(code, 1)
        self.assertIn("consistent as declared: True; baseline eligible: False", output)
        self.assertNotEqual(self.approve(), 0)

    def test_expected_identities_from_the_evaluated_directory(self):
        inside = self.dir / "trust.json"
        inside.write_bytes(self.trust.read_bytes())
        link = Path(self.outside.name) / "link.json"
        link.symlink_to(inside)
        for path in (inside, link):
            done = self.run_policy("evaluate", "--execution", "run-1", trust=path)
            self.assertEqual(done.returncode, 2)
            self.assertIn("must not come from the evaluated directory", done.stderr)

    def test_a_condition_needs_the_configuration_itself(self):
        """Its content, in this evaluation: not what a document says of it."""
        code, output = self.main("evaluate", str(self.dir), "--execution", "run-1", conditions={"9" * 64: ["no-new-threads"]})
        self.assertEqual(code, 1)
        self.assertIn("critical: SYN-2030-0001", output)
        directory = Path(self.outside.name) / "configurations"
        directory.mkdir()
        (directory / "good.json").write_text(json.dumps(PROFILE))
        (directory / "other.json").write_text("{}")
        self.assertEqual(policy.observed_conditions(directory),
                         {policy.sha256((directory / "good.json").read_bytes()): ["no-new-threads"], policy.sha256(b"{}"): []})
        self.assertEqual(policy.observed_conditions(None), {})
        with patch.object(policy, "observed_conditions", side_effect=RuntimeError("asked")), self.assertRaisesRegex(RuntimeError, "asked"):
            with patch.object(sys, "argv", ["policy.py", "evaluate", str(self.dir), "--trust", str(self.trust), "--context", "c",
                                            "--configurations", str(directory)]), redirect_stdout(io.StringIO()):
                policy.main()

    def test_a_run_is_read_and_not_declared(self):
        """The documents are in order: without the record of the run, or with one of another launcher, nothing rests on it."""
        for runs in ([], [{"error": "written by another launcher"}]):
            code, output = self.main("evaluate", str(self.dir), "--execution", "run-1", runs=runs)
            self.assertEqual(code, 1)
            for line in ("critical: SYN-2030-0001", "high-not-reviewed: SYN-2030-0003", "p3-isolation-not-shown"):
                self.assertIn(line, output)
        self.assertEqual(policy.observed_runs(None), [])
        directory = Path(self.outside.name) / "runs"
        directory.mkdir()
        (directory / "run.json").write_text('{"launcher_sha256": "0"}')
        with patch.object(policy, "LAUNCHER", self.trust):
            self.assertEqual(policy.observed_runs(directory), [{"error": "written by another launcher"}])
        with patch.object(policy, "observed_runs", side_effect=RuntimeError("asked")), self.assertRaisesRegex(RuntimeError, "asked"):
            with patch.object(sys, "argv", ["policy.py", "evaluate", str(self.dir), "--trust", str(self.trust), "--context", "c",
                                            "--runs", str(directory)]), redirect_stdout(io.StringIO()):
                policy.main()

    def test_exception_needs_its_execution(self):
        code, output = self.main("evaluate", str(self.dir))
        self.assertEqual(code, 1)
        self.assertIn("high-not-reviewed", output)

    def test_missing_or_unreadable_document(self):
        names = [n for n in policy.DOCUMENTS if n != "controls"]
        for name, content in [(n, None) for n in names] + [("scans", "{"), ("kev", "[]")]:
            path = self.dir / f"{name}.json"
            good = path.read_bytes()
            with self.subTest(document=name, content=content):
                path.unlink() if content is None else path.write_text(content)
                (self.dir / "result.json").write_text('{"baseline_eligible": true}')
                self.assertNotEqual(self.run_policy("evaluate", "--execution", "run-1").returncode, 0)
                self.assertFalse(json.loads((self.dir / "result.json").read_text())["baseline_eligible"])
                path.write_bytes(good)

    def test_an_error_leaves_no_earlier_result(self):
        (self.dir / "result.json").write_text('{"baseline_eligible": true}')
        (self.dir / "controls.json").mkdir()
        self.assertNotEqual(self.run_policy("evaluate", "--execution", "run-1").returncode, 0)
        self.assertFalse((self.dir / "result.json").exists())

    def test_forged_controls_record_is_replaced(self):
        (self.dir / "controls.json").write_text('{"controls": []}')
        self.assertEqual(self.main("evaluate", str(self.dir), "--execution", "run-1")[0], 0)
        self.assertGreaterEqual(len(json.loads((self.dir / "controls.json").read_text())["controls"]), 184)


if __name__ == "__main__":
    unittest.main(verbosity=2)
