"""Verify the interpretation and cleanup of the two controlled HAPI defects."""

import copy
import unittest
from pathlib import Path
from unittest.mock import patch

import reference_regression as regression

PATIENT = "patient-access"
PROVIDER = "provider-access"
RESOURCE = {"resourceType": "ExplanationOfBenefit", "id": "eob-1",
            "insurance": [{"focal": True, "coverage": {"reference": "Coverage/cov-1"}}],
            "meta": {"versionId": "1"}}
PUBLICATION = {
    PATIENT: {"loads": [{"model": "gold.fhir_explanation_of_benefit", "changed_ids": ["eob-1"]}]},
    PROVIDER: {"deletions": [{"type": "ExplanationOfBenefit", "ids": ["eob-1"]}]},
}


class FakeHapi:
    def __init__(self, *, active=True, refuses_update=False):
        self.active = copy.deepcopy(RESOURCE) if active else None
        self.refuses_update = refuses_update
        self.writes = []
        self.returned_version = 1

    def request(self, method, url, body=None, *, version=None):
        if method == "GET":
            if url.endswith("/_history/1"):
                return 200, copy.deepcopy(RESOURCE)
            return (200, copy.deepcopy(self.active)) if self.active else (410, {})
        self.writes.append((method, version))
        if method == "PUT" and self.refuses_update:
            return 422, {}
        if method == "DELETE":
            self.active = None
            return 204, {}
        self.returned_version += 1
        self.active = copy.deepcopy(body)
        self.active["meta"] = {"versionId": str(self.returned_version)}
        return 200, {}


class CampaignTests(unittest.TestCase):
    def test_initial_report_must_be_a_full_load_of_new_resources(self):
        reports = {PATIENT: {"loads": [{"count": 3, "new": 3, "sent": 3}], "deletions": [],
                             "search_parameters_load": {"count": 5, "new": 5, "sent": 5}}}
        regression.require_initial_publication(reports)
        reports[PATIENT]["loads"][0]["new"] = 0
        with self.assertRaisesRegex(RuntimeError, "fresh initial publication"):
            regression.require_initial_publication(reports)

    def test_update_is_detected_and_original_is_restored(self):
        hapi = FakeHapi()
        finding = {"kind": "missing_path", "model": "fhir_explanation_of_benefit",
                   "item": "$.insurance[*].coverage.reference", "status": "missing_required_path",
                   "instances": 1, "example_id": "eob-1"}
        report = {"status": "integrity_failed", "integrity": {"coverage": [finding]}, "identities": []}
        evidence = {}
        with patch.object(regression, "resource_request", return_value=hapi.request),              patch.object(regression, "audit", return_value=(1, {PATIENT: report})):
            regression.malformed_update(Path("unused"), PUBLICATION, evidence)
        self.assertEqual(evidence["outcome"], "detected")
        self.assertEqual(regression.strip_meta(hapi.active), regression.strip_meta(RESOURCE))
        self.assertEqual(hapi.writes, [("PUT", "1"), ("PUT", "2")])

    def test_update_is_restored_when_the_auditor_does_not_detect_it(self):
        hapi = FakeHapi()
        evidence = {"outcome": "inconclusive"}
        with patch.object(regression, "resource_request", return_value=hapi.request),              patch.object(regression, "audit", return_value=(1, {PATIENT: {"status": "incomplete_retrieval"}})):
            with self.assertRaisesRegex(RuntimeError, "did not isolate"):
                regression.malformed_update(Path("unused"), PUBLICATION, evidence)
        self.assertTrue(evidence["restored"])
        self.assertEqual(evidence["outcome"], "inconclusive")

    def test_protective_server_rejection_is_reported_as_masked(self):
        hapi = FakeHapi(refuses_update=True)
        evidence = {}
        with patch.object(regression, "resource_request", return_value=hapi.request),              patch.object(regression, "audit") as audit:
            regression.malformed_update(Path("unused"), PUBLICATION, evidence)
        audit.assert_not_called()
        self.assertEqual(evidence["outcome"], "masked_by_hapi")
        self.assertTrue(evidence["restored"])

    def test_skipped_delete_is_detected_and_already_deleted_state_is_restored(self):
        hapi = FakeHapi(active=False)
        finding = {"type": "ExplanationOfBenefit", "unexpected": 1, "unexpected_example": "eob-1"}
        report = {"status": "integrity_failed", "integrity": {"valid": True}, "identities": [finding]}
        evidence = {}
        with patch.object(regression, "resource_request", return_value=hapi.request),              patch.object(regression, "audit", return_value=(1, {PROVIDER: report})):
            regression.skipped_delete(Path("unused"), PUBLICATION, evidence)
        self.assertEqual(evidence["outcome"], "detected")
        self.assertEqual((evidence["initial_http"], evidence["final_http"]), (410, 410))
        self.assertEqual(hapi.writes, [("PUT", None), ("DELETE", "2")])
        self.assertIsNone(hapi.active)


if __name__ == "__main__":
    unittest.main()
