"""Offline tests of the reference audit metrics in the quality history (item 12.5)."""

import sys
import unittest
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))

import quality_history as qh  # noqa: E402


def audit(status="passed", complete=True, violations=0, seconds=12.5):
    coverage = [
        {"kind": "reference", "model": "fhir_coverage", "item": "$.beneficiary.reference",
         "status": "resolved", "instances": 10},
        {"kind": "reference", "model": "fhir_explanation_of_benefit", "item": "$.patient.reference",
         "status": "contained", "instances": 5},
        {"kind": "resource", "model": "fhir_patient", "item": "Patient", "status": "valid", "instances": 7},
    ]
    if violations:
        coverage.append({"kind": "reference", "model": "fhir_coverage", "item": "$.payor[*].reference",
                         "status": "missing_target", "instances": violations})
    report = {
        "server": "patient-access", "status": status, "seconds": seconds,
        "retrieval": {"Patient": {"complete": complete, "rows": 7}, "Coverage": {"complete": True, "rows": 10}},
    }
    if complete:
        report["identities"] = [
            {"type": "Patient", "matched": 7, "missing": 0, "unexpected": 1, "duplicate_identities": 0},
            {"type": "Coverage", "matched": 10, "missing": 2, "unexpected": 0, "duplicate_identities": 0},
        ]
        report["integrity"] = {"coverage": coverage}
    return report


def reader(files):
    return lambda path: files.get(path)


def values(metrics):
    return {(m["area"], m["metric"], m["dimension"]): m["value"] for m in metrics}


INITIAL = "data/fhir_reference_audit/initial/fhir_reference_audit_patient-access.json"
INCREMENTAL = "data/fhir_reference_audit/incremental/fhir_reference_audit_patient-access.json"


class ReferenceHistoryTest(unittest.TestCase):
    def test_passing_audit(self):
        v = values(qh.reference_audit_metrics(reader({INITIAL: audit()})))
        dim = "patient-access:initial"
        self.assertEqual(v[("fhir", "reference_audit_passed", dim)], 1.0)
        self.assertEqual(v[("fhir", "reference_audit_complete", dim)], 1.0)
        self.assertEqual(v[("fhir", "reference_audit_references", dim)], 15.0)
        self.assertEqual(v[("fhir", "reference_audit_violations", dim)], 0.0)
        self.assertEqual(v[("fhir", "reference_audit_resources_matched", dim)], 17.0)
        self.assertEqual(v[("fhir", "reference_audit_resources_missing", dim)], 2.0)
        self.assertEqual(v[("fhir", "reference_audit_resources_unexpected", dim)], 1.0)
        self.assertEqual(v[("performance", "reference_audit_seconds", dim)], 12.5)

    def test_violations_are_counted(self):
        v = values(qh.reference_audit_metrics(reader({INCREMENTAL: audit("integrity_failed", violations=3)})))
        dim = "patient-access:incremental"
        self.assertEqual(v[("fhir", "reference_audit_passed", dim)], 0.0)
        self.assertEqual(v[("fhir", "reference_audit_violations", dim)], 3.0)
        self.assertEqual(v[("fhir", "reference_audit_references", dim)], 18.0)

    def test_incomplete_retrieval_records_no_counts(self):
        v = values(qh.reference_audit_metrics(reader({INITIAL: audit("incomplete_retrieval", complete=False)})))
        dim = "patient-access:initial"
        self.assertEqual(v[("fhir", "reference_audit_passed", dim)], 0.0)
        self.assertEqual(v[("fhir", "reference_audit_complete", dim)], 0.0)
        self.assertNotIn(("fhir", "reference_audit_violations", dim), v)
        self.assertNotIn(("fhir", "reference_audit_references", dim), v)

    def test_audit_error_without_retrieval_is_incomplete(self):
        report = {"server": "patient-access", "status": "audit_error", "retrieval": {}, "seconds": 1.0}
        v = values(qh.reference_audit_metrics(reader({INITIAL: report})))
        self.assertEqual(v[("fhir", "reference_audit_complete", "patient-access:initial")], 0.0)

    def test_absent_reports_add_nothing(self):
        self.assertEqual(qh.reference_audit_metrics(reader({})), [])

    def test_preflight(self):
        preflight = {"valid": True, "coverage": audit()["integrity"]["coverage"]}
        v = values(qh.reference_audit_metrics(reader({"data/fhir_reference_integrity_provider-access.json": preflight})))
        self.assertEqual(v[("fhir", "reference_preflight_passed", "provider-access")], 1.0)
        self.assertEqual(v[("fhir", "reference_preflight_references", "provider-access")], 15.0)

    def test_reports_feed_the_snapshot(self):
        names = {(m["metric"], m["dimension"]) for m in qh.from_reports(reader({INITIAL: audit()}))}
        self.assertIn(("reference_audit_passed", "patient-access:initial"), names)


class InsertTests(unittest.TestCase):
    def test_metrics_arrive_as_they_were_read(self):
        """Exactly: the parity checks compare them with the snapshots."""
        con = duckdb.connect()
        con.execute("create schema bronze; create table bronze._quality_metrics "
                    "(run_key varchar, area varchar, metric varchar, dimension varchar, value double)")
        records = [{"run_key": "a", "metrics": [qh.metric("load", "x", 0.1 + 0.2), qh.metric("load", "y", None, "d'é"),
                                                qh.metric("load", "z", True), qh.metric("load", "n", 3)]},
                   {"run_key": "b", "metrics": []}, {"run_key": "c", "metrics": [qh.metric("fhir", "x", 1e300)]}]
        qh.insert_metrics(con, records)
        self.assertEqual(con.execute("select * from bronze._quality_metrics").fetchall(), [
            ("a", "load", "x", "", 0.1 + 0.2), ("a", "load", "y", "d'é", None), ("a", "load", "z", "", 1.0),
            ("a", "load", "n", "", 3.0), ("c", "fhir", "x", "", 1e300)])
        qh.insert_metrics(con, [])


if __name__ == "__main__":
    unittest.main()
