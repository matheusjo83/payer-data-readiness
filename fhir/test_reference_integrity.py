"""Offline fixtures for the shared SQL and publication preflight."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import duckdb

import publish
import publish_check
import reference_integrity as integrity

sys.path.insert(0, str(integrity.ROOT / "scripts"))
import scale_api  # noqa: E402

FIXTURE = json.loads((integrity.ROOT / "fhir/fixtures/reference_integrity/cases.json").read_text())
PARAMETERS = [json.loads(p.read_text()) for p in sorted(integrity.SEARCH_PARAMETERS.glob("*.json"))]


def database(resources):
    con = duckdb.connect()
    con.execute("create schema gold")
    for model, rows in resources.items():
        con.execute(f"create table gold.{model} (id varchar, resource json)")
        if rows:
            con.executemany(f"insert into gold.{model} values (?, ?)", [
                (resource["id"], json.dumps(resource)) for resource in rows
            ])
    return con


def evaluate(con, server, models=None):
    return integrity.evaluate(
        con, server, {model: f"gold.{model}" for model in FIXTURE["resources"]}, PARAMETERS,
        FIXTURE["external_origins"], models=models,
    )


class ReferenceIntegrityTests(unittest.TestCase):
    def test_clean_destinations(self):
        with database(FIXTURE["resources"]) as con:
            patient = evaluate(con, "patient-access")
            provider = evaluate(con, "provider-access")
        self.assertTrue(patient["valid"], patient["coverage"])
        self.assertTrue(provider["valid"], provider["coverage"])
        observation = {(r["item"], r["status"]): r["instances"]
                       for r in patient["coverage"] if r["kind"] == "reference"}
        self.assertEqual(observation["$.payor[*].reference", "resolved"], 2)
        self.assertEqual(observation["$.provider.reference", "external"], 1)
        self.assertTrue({"contained", "logical_identifier"} <= {r["status"] for r in provider["coverage"]})

    def test_controlled_defects(self):
        for case in FIXTURE["cases"]:
            with self.subTest(case=case["name"]):
                resources = copy.deepcopy(FIXTURE["resources"])
                if "remove_model_rows" in case:
                    resources[case["remove_model_rows"]] = []
                else:
                    node = resources[case["model"]][0]
                    for step in case["edit"][:-1]:
                        node = node[step]
                    if case.get("delete"):
                        del node[case["edit"][-1]]
                    else:
                        node[case["edit"][-1]] = case["value"]
                with database(resources) as con:
                    report = evaluate(con, case["server"])
                self.assertFalse(report["valid"])
                findings = [r for r in report["coverage"] if r["status"] == case["status"]]
                self.assertTrue(findings, report["coverage"])
                if "path" in case:
                    self.assertIn(case["path"], [r["example_path"] for r in findings])

    def test_target_exists_only_on_other_destination(self):
        # Group.member.entity is Patient in the published person groups. Use a
        # synthetic Group contract to exercise a destination-exclusive EOB target.
        resources = copy.deepcopy(FIXTURE["resources"])
        fixture = FIXTURE["destination_only"]
        provider = list(integrity.CONTRACT["servers"][fixture["server"]])
        index = next(i for i, spec in enumerate(provider) if spec[0] == fixture["model"])
        model, kind, profiles, paths = provider[index]
        provider[index] = (model, kind, profiles, [
            (path, fixture["test_target_type"] if path == fixture["path"] else target, required)
            for path, target, required in paths
        ])
        member = resources[model][0]["member"][0]
        patient_ids = {row["id"] for row in resources["fhir_explanation_of_benefit"]}
        for case in fixture["cases"]:
            with self.subTest(case=case):
                member["entity"]["reference"] = case["reference"]
                if case["status"] == "missing_target":
                    self.assertIn(case["reference"].split("/")[1], patient_ids)
                with database(resources) as con:
                    report = evaluate(con, fixture["server"], provider)
                self.assertEqual(report["valid"], case["status"] == "resolved", report["coverage"])
                self.assertIn(case["status"], [row["status"] for row in report["coverage"]
                                               if row["model"] == model and row["item"] == fixture["path"]])

    def test_every_entry_point_stops_before_writes(self):
        resources = copy.deepcopy(FIXTURE["resources"])
        resources["fhir_explanation_of_benefit"][0]["provider"]["reference"] = "Organization/shared"
        resources["fhir_provider_group"][0]["member"][0]["entity"]["reference"] = "Patient/absent"
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            specs = {name: (url, models, tmp / report.name, client)
                     for name, (url, models, report, client) in publish.SERVERS.items()}
            with patch.object(publish, "SERVERS", specs), patch.object(publish_check, "REPORT", tmp / "check.json"),                  patch.object(publish.lakehouse, "connect", side_effect=lambda **_: database(resources)),                  patch.object(publish, "wait_for_server") as wait, patch.object(publish, "put_all") as put,                  patch.object(publish, "State") as state:
                url, models, report, client = specs["provider-access"]
                for full in (False, True):
                    with self.subTest(full=full):
                        with self.assertRaisesRegex(RuntimeError, "reference integrity failed"):
                            publish.publish("provider-access", url, models, report, client, 10, full=full)
                with patch.object(sys, "argv", ["publish.py"]), self.assertRaisesRegex(
                    RuntimeError, "reference integrity failed"
                ):
                    publish.main()
                with self.assertRaisesRegex(RuntimeError, "reference integrity failed"):
                    publish_check.run_publish("incremental")
                with self.assertRaisesRegex(RuntimeError, "reference integrity failed"):
                    with scale_api.publication_inputs(tmp / "api_postgres.json"):
                        self.fail("The scale publisher reached its write phase")
                self.assertTrue((tmp / "fhir_reference_integrity_provider-access.json").exists())
                wait.assert_not_called()
                put.assert_not_called()
                state.assert_not_called()


    def test_streamed_incremental_publish_batches_only_changed_rows(self):
        current = [{"resourceType": "Patient", "id": rid, "active": True} for rid in "abcdef"]
        previous = {
            r["id"]: publish.digest(r | {"active": r["id"] != "b"})
            for r in current if r["id"] in "abdf"
        }
        previous["z"] = "former"
        calls = []
        state = Mock()
        state.of_type.side_effect = lambda rtype: previous.copy() if rtype == "Patient" else {}
        state.con.execute.return_value.fetchall.return_value = []
        con = duckdb.connect()
        try:
            con.execute("create table export (id varchar, resource json)")
            con.executemany("insert into export values (?, ?)", [(r["id"], json.dumps(r)) for r in current])

            def send(base, resources, batch, client, ledger):
                if resources:
                    calls.append([r["id"] for r in resources])

            with tempfile.TemporaryDirectory() as folder, patch.object(publish, "wait_for_server"), \
                 patch.object(publish, "State", return_value=state), patch.object(publish, "server_count", return_value=6), \
                 patch.object(publish, "put_all", side_effect=send), patch.object(publish, "delete_all") as delete:
                report = publish._publish(
                    "patient-access", "http://localhost/fhir", [("Patient", "export")],
                    Path(folder) / "publish.json", "admin-patient-access", 2, False, con, [],
                )
                delete.assert_called_once()
                self.assertEqual(delete.call_args.args[1:3], ("Patient", ["z"]))
            self.assertEqual(calls, [["b", "c"], ["e"]])
            load = report["loads"][0]
            self.assertEqual((load["count"], load["sent"], load["new"], load["changed"], load["unchanged"]),
                             (6, 3, 2, 1, 3))
            self.assertEqual(load["changed_ids"], ["b"])
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
