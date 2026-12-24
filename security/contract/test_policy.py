"""Offline tests of the security contract (item 13.3), on synthetic fixtures only."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import jsonschema

sys.path.insert(0, str(Path(__file__).resolve().parent))
import policy  # noqa: E402

ENGINE, PANEL = "a" * 64, "b" * 64


def evaluated(*changes):
    documents, sboms, now, execution = policy.base_case()
    policy.apply_changes({"documents": documents, "sboms": sboms}, list(changes))
    result = policy.evaluate(documents, sboms, now, execution)
    assert policy.structure_errors("result", result) == []
    return result


def change(path, value):
    return {"path": ["documents", *path], "set": value}


class StructureTests(unittest.TestCase):
    def test_schema_is_valid_and_closed(self):
        schema = json.loads((policy.HERE / "contract.schema.json").read_text())
        jsonschema.Draft202012Validator.check_schema(schema)
        self.assertLessEqual({*policy.DOCUMENTS, "result", "approval"}, set(schema["$defs"]))

        def objects(node):
            if isinstance(node, dict):
                if "properties" in node and node.get("type") == "object":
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
                         {"engine": True, "panel": True, "server": False})
        self.assertEqual({f["vulnerability"]: (f["verdict"], f["applicability"], f["known_exploited"])
                          for f in result["artifacts"][0]["findings"]},
                         {"SYN-2030-0001": ("released", "shown-not-applicable", False),
                          "SYN-2030-0002": ("released", "shown-not-applicable", True),
                          "SYN-2030-0003": ("excepted", "assumed-applicable", False),
                          "SYN-2030-0004": ("recorded", "assumed-applicable", False)})

    def test_negative_controls(self):
        controls = policy.registered_controls()
        self.assertGreaterEqual(len(controls), 79)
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
        self.assertTrue(policy.evaluate(documents, sboms, now, execution)["baseline_eligible"])
        documents["controls"]["executed_at"] = documents["kev"]["retrieved_at"]
        self.assertTrue(policy.evaluate(documents, sboms, at + timedelta(hours=24), execution)["baseline_eligible"])
        self.assertFalse(policy.evaluate(documents, sboms, at + timedelta(hours=24, seconds=1), execution)["baseline_eligible"])

    def test_no_rule_names_a_product_or_a_vulnerability(self):
        text = (policy.HERE / "policy.py").read_text().lower()
        for word in ("duckdb", "pyarrow", "synthea", "brotli", "cve-", "3.10", "aws", "gcp", "azure"):
            self.assertNotIn(word, text)


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.result = evaluated()
        self.now = policy.parse_time(self.result["evaluated_at"]) + timedelta(hours=1)

    def errors(self, result=None, **fields):
        data = policy.encode(result or self.result)
        approval = {"contract_version": "1.0.0", "result_sha256": policy.sha256(data), "artifacts": [ENGINE, PANEL],
                    "approved_by": "approver", "approved_at": policy.format_time(self.now)} | fields
        return policy.approval_errors(approval, data, self.now)

    def test_approval(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(artifacts=[ENGINE]), [])

    def test_refused(self):
        refused = {
            "another result": {"result_sha256": "0" * 64}, "pending artifact": {"artifacts": [ENGINE, "c" * 64]},
            "required left out": {"artifacts": [PANEL]}, "no approver": {"approved_by": ""},
            "before the evaluation": {"approved_at": "2030-01-01T00:00:00Z"}, "future": {"approved_at": "2030-01-02T23:00:00Z"},
            "not eligible": {"result": evaluated(change(["exceptions", "exceptions"], []))},
            "baseline refused, artifacts eligible": {"result": evaluated(
                change(["kev", "retrieved_at"], "2030-01-01T00:00:00Z"))},
            "other rules": {"result": self.result | {"policy_sha256": "0" * 64}},
        }
        for name, fields in refused.items():
            with self.subTest(name):
                self.assertTrue(self.errors(**fields))
        self.assertTrue(policy.approval_errors(None, policy.encode(self.result), self.now))
        self.assertTrue(policy.approval_errors({}, b"", self.now))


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
        for name, content in documents.items():
            if name != "controls":
                (self.dir / f"{name}.json").write_bytes(policy.encode(move(content)))
        for name, data in sboms.items():
            (self.dir / name).write_bytes(data)

    def run_policy(self, command="evaluate", *options):
        return subprocess.run([sys.executable, str(policy.HERE / "policy.py"), command, str(self.dir), *options],
                              capture_output=True, text=True)

    def test_evaluate_and_approve(self):
        done = self.run_policy("evaluate", "--execution", "run-1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        data = (self.dir / "result.json").read_bytes()
        self.assertNotEqual(self.run_policy("check-approval").returncode, 0, "eligible is not approved")
        now = policy.format_time(datetime.now(timezone.utc))
        (self.dir / "approval.json").write_bytes(policy.encode({
            "contract_version": "1.0.0", "result_sha256": policy.sha256(data), "artifacts": [ENGINE],
            "approved_by": "approver", "approved_at": now}))
        self.assertEqual(self.run_policy("check-approval").returncode, 0)

    def test_exception_needs_its_execution(self):
        self.assertNotEqual(self.run_policy().returncode, 0)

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
        self.assertEqual(self.run_policy("evaluate", "--execution", "run-1").returncode, 0)
        self.assertGreaterEqual(len(json.loads((self.dir / "controls.json").read_text())["controls"]), 74)


if __name__ == "__main__":
    unittest.main(verbosity=2)
