"""Test eligibility and reconciliation of the Phase 12 scale report."""

import copy
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from fhir_scale import Campaign, TARGETS, reconcile, scale


def publication(total, sent, new, updated, deleted, resets=()):
    return dict.fromkeys(TARGETS, {"instances": total, "sent": sent, "new": new,
                                  "updated": updated, "deleted": deleted, "state_resets": resets})


class ScaleCampaignTests(unittest.TestCase):
    def test_audit_confirms_both_fresh_publication_and_incremental_delta(self):
        before = publication(100, 100, 100, 0, 0)
        after = publication(103, 8, 4, 4, 1)
        audited_before = dict.fromkeys(TARGETS, {"instances": 100})
        audited_after = dict.fromkeys(TARGETS, {"instances": 103})
        reconcile(before, audited_before, after, audited_after)
        for key, value in (("deleted", 0), ("state_resets", ["Patient"]), ("sent", 100), ("instances", 104)):
            with self.subTest(key=key):
                defect = copy.deepcopy(after)
                defect["patient-access"][key] = value
                with self.assertRaisesRegex(RuntimeError, "incremental"):
                    reconcile(before, audited_before, defect, audited_after)
        with self.assertRaisesRegex(RuntimeError, "clean initial"):
            reconcile(before, audited_after)

    def test_retry_profile_limits_dbt_workers_without_changing_duckdb_threads(self):
        import yaml

        with tempfile.TemporaryDirectory() as directory, patch.object(scale, "PROFILES", Path(directory)):
            scale.write_profile(0.50, 4, 1)
            profile = yaml.safe_load((Path(directory) / "profiles.yml").read_text())
        target = profile["payer_data_readiness"]["outputs"]["local"]
        self.assertEqual(target["threads"], 1)
        self.assertEqual(target["config_options"]["threads"], 4)
        self.assertEqual(target["config_options"]["memory_limit"],
                         f"{int(scale.TOTAL_MEMORY * 0.50 / 1024 ** 2)}MB")

    def test_stale_evidence_is_preserved_when_launch_is_refused(self):
        with tempfile.TemporaryDirectory() as directory, patch("fhir_scale.scale.OUT", Path(directory)):
            args = Namespace(factor=1, host_storage=Path(directory), seed=42,
                             min_free_gib=12, step_minutes=180, memory_limit=0.35, threads=4)
            campaign = Campaign(args)
            campaign.path.mkdir(parents=True)
            report = campaign.path / "campaign.json"
            report.write_text("prior evidence")
            with self.assertRaisesRegex(RuntimeError, "Evidence already exists"):
                campaign.prepare(campaign.path.parent, 330)
            campaign.save()
            self.assertEqual(report.read_text(), "prior evidence")


if __name__ == "__main__":
    unittest.main()
