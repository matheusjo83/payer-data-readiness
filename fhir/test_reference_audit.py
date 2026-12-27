"""Exercise administrative pagination and audit server payloads without a live HAPI."""
import contextlib
import copy
import io
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
from collections import defaultdict
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

import reference_audit as audit
from reference_integrity import CONTRACT, ROOT, SEARCH_PARAMETERS

BASE = "http://localhost:8092/fhir"
FIXTURE = json.loads((ROOT / "fhir/fixtures/reference_integrity/cases.json").read_text())
SERVER = "provider-access"


def bundle(total, resources=(), next_link=None):
    data = {"resourceType": "Bundle", "type": "searchset", "total": total,
            "entry": [{"resource": resource, "search": {"mode": "match"}} for resource in resources]}
    if next_link:
        data["link"] = [{"relation": "next", "url": next_link}]
    return data


def search_fixture():
    resources = defaultdict(list)
    for model, kind, _, _ in CONTRACT["servers"][SERVER]:
        resources[kind].extend(copy.deepcopy(FIXTURE["resources"][model]))
    resources["SearchParameter"] = [json.loads(p.read_text()) for p in sorted(SEARCH_PARAMETERS.glob("*.json"))]
    return resources


class AuditTests(unittest.TestCase):
    def test_paging_rejects_incomplete_or_unsafe_traversal(self):
        patient = {"resourceType": "Patient", "id": "one"}
        foreign = "https://elsewhere.example/fhir?_getpages=second"
        loop = f"{BASE}/Patient?_count=1&_total=accurate"
        okay = f"{BASE}?_getpages=second"
        for first, second, error in (
            (bundle(2, [patient]), bundle(2), "differs"),
            (bundle(2, [patient], foreign), None, "configured gateway"),
            (bundle(2, [patient], loop), None, "Repeated"),
            (bundle(2, [patient], okay), bundle(3, [patient]), "changed"),
            (bundle(1, [patient]), bundle(0), "differs"),
            (bundle(1, [{"id": "one", "resourceType": "Group"}]), None, "wrong-type"),
        ):
            with self.subTest(error=error):
                calls = []
                responses = iter([first, second])

                def get(url):
                    self.assertTrue(url.startswith(BASE))
                    calls.append(url)
                    return next(responses)

                with self.assertRaisesRegex(audit.AuditError, error):
                    audit.search_pages(BASE, "Patient", 1, get, lambda *_: None, {"pages": 0, "rows": 0})
                if error in ("configured gateway", "Repeated"):
                    self.assertEqual(len(calls), 1)

    def test_client_disables_redirects_and_summarizes_http_errors(self):
        self.assertIsNone(audit.NoRedirect().redirect_request(None, None, 302, "", {}, "https://elsewhere.example"))

        class Client:
            def headers(self):
                return {"Authorization": "Bearer synthetic-test"}

        with patch("reference_audit.urllib.request.build_opener") as build:
            build.return_value.open.side_effect = urllib.error.HTTPError(BASE, 302, "redirect", {}, None)
            get = audit.gateway_reader(Client())
            with self.assertRaisesRegex(audit.AuditError, "HTTP 302"):
                get(f"{BASE}/Patient")
            self.assertIsInstance(build.call_args.args[0], audit.NoRedirect)
            build.return_value.open.assert_called_once()

    def audit(self, observed):
        report = {"retrieval": {}}

        def get(url):
            parts = urlsplit(url)
            query = parse_qs(parts.query)
            kind = parts.path.split("/")[-1]
            if "_getpages" in query:
                kind, offset = query["_getpages"][0].split("-")
                offset = int(offset)
            else:
                offset = 0
            rows = observed[kind]
            if "_summary" in query:
                return bundle(len(rows))
            next_link = f"{BASE}?_getpages={kind}-{offset + 1}" if offset + 1 < len(rows) else None
            return bundle(len(rows), rows[offset:offset + 1], next_link)

        with duckdb.connect() as con:
            con.execute("attach ':memory:' as lakehouse")
            con.execute("attach ':memory:' as audit_store")
            con.execute("create schema lakehouse.gold")
            for model, _, _, _ in CONTRACT["servers"][SERVER]:
                con.execute(f"create table lakehouse.gold.{model} (id varchar)")
                ids = [(r["id"],) for r in FIXTURE["resources"][model]]
                if ids:
                    con.executemany(f"insert into lakehouse.gold.{model} values (?)", ids)
            audit.audit_destination(con, SERVER, BASE, 1, get, report)
        return report

    def test_real_pages_are_audited_independently_of_gold_payloads(self):
        rows = search_fixture()
        rows["Group"].append({
            "resourceType": "Group", "id": "p2p-match-0000000000000123",
            "meta": {"profile": [audit.MATCH_GROUPS[0]]},
        })
        report = self.audit(rows)
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["retrieval"]["Group"]["pages"], 2)
        self.assertEqual(next(r["api_created"] for r in report["identities"] if r["type"] == "Group"), 1)
        self.assertTrue(any(r["status"] == "contained" for r in report["integrity"]["coverage"]))

        # IDs and HAPI totals still match after the payload is corrupted.
        rows["Group"][0]["member"][0]["extension"][0]["valueReference"]["reference"] = "Coverage/absent"
        report = self.audit(rows)
        self.assertEqual(report["status"], "integrity_failed", report)
        self.assertTrue(any(r["status"] == "missing_target" for r in report["integrity"]["coverage"]))

    def test_equal_totals_do_not_hide_replaced_or_duplicate_identities(self):
        rows = search_fixture()
        rows["Patient"][0]["id"] = "unexpected"
        report = self.audit(rows)
        self.assertEqual(report["status"], "integrity_failed", report)
        patient = next(row for row in report["identities"] if row["type"] == "Patient")
        self.assertEqual((patient["missing"], patient["unexpected"]), (1, 1))
        rows["Patient"].append(rows["Patient"][0])
        report = self.audit(rows)
        self.assertEqual(report["status"], "incomplete_retrieval", report)
        self.assertFalse(report["retrieval"]["Patient"]["complete"])
        self.assertNotIn("integrity", report)


class MainTests(unittest.TestCase):
    def run_main(self, statuses, *args):
        """The exit code and the reports, with each audit answering the given status."""
        with tempfile.TemporaryDirectory() as directory:
            meet = threading.Barrier(len(statuses), timeout=20)

            def one(server, base, page_size):
                meet.wait()   # only passes if every audit has started
                return {"server": server, "status": statuses[server], "seconds": 0}
            with patch.object(audit, "audit", one), patch("sys.argv", ["audit", "--output-dir", directory, *args]), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = audit.main()
            return code, {p.stem.removeprefix("fhir_reference_audit_"): json.loads(p.read_text())["status"]
                          for p in Path(directory).iterdir()}

    def test_both_at_once_and_one_failure_is_enough(self):
        passed, failed = "passed", "integrity_failed"
        self.assertEqual(self.run_main({"patient-access": passed, "provider-access": passed})[0], 0)
        for statuses in ({"patient-access": passed, "provider-access": failed}, {"patient-access": failed, "provider-access": passed}):
            self.assertEqual(self.run_main(statuses), (1, statuses))

    def test_one_server(self):
        self.assertEqual(self.run_main({"provider-access": "passed"}, "--server", "provider-access"), (0, {"provider-access": "passed"}))

    def test_an_error_stays_in_its_report(self):
        with patch.object(audit.lakehouse, "connect", side_effect=duckdb.IOException("password=secret")):
            report = audit.audit("patient-access", BASE, 500)
        self.assertEqual((report["status"], report["error"]), ("audit_error", "IOException"))


if __name__ == "__main__":
    unittest.main()
