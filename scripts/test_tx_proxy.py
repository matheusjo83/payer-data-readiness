"""Offline tests of the terminology proxy (item 13.4): what may leave, what may not, and that an answer that did not come
is never a code that was checked. A stand-in takes the place of the server."""

import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "fhir")]
import tx_proxy as tx  # noqa: E402

ICD = "http://hl7.org/fhir/sid/icd-10-cm"
VALIDATE = f"{tx.BASE}/ValueSet/$validate-code"
OPERATIONS = f"{tx.BASE}/CodeSystem/$validate-code"


def question(*more, code="E11.9"):
    return {"resourceType": "Parameters", "parameter": [{"name": "coding", "valueCoding": {"system": ICD, "code": code}}, *more]}


def answered(result=True, *more):
    return 200, {"content-type": "application/fhir+json"}, json.dumps(
        {"resourceType": "Parameters", "parameter": [{"name": "result", "valueBoolean": result}, *more]}).encode()


class Rewriting(unittest.TestCase):
    """A request is made again from what is allowed: nothing else can be in it."""
    def sent(self, body, path=VALIDATE):
        return tx.rewritten(path, json.dumps(body).encode())

    def refused(self, body, path=VALIDATE):
        with self.assertRaises(tx.Refused):
            self.sent(body, path)

    def test_what_the_validator_asks(self):
        said = question({"name": "url", "valueUri": "http://hl7.org/fhir/ValueSet/x"}, {"name": "lenient-display-validation", "valueBoolean": True})
        self.assertEqual(self.sent(said), said)
        batch = {"resourceType": "Parameters", "parameter": [{"name": "validation", "resource": said}]}
        self.assertEqual(self.sent(batch, f"{tx.BASE}/ValueSet/$batch-validate-code"), batch)

    def test_a_record_of_a_person_does_not_leave(self):
        person = {"resourceType": "Patient", "id": "1", "name": [{"family": "Someone"}]}
        for body in (person, {"resourceType": "Bundle", "type": "batch", "entry": [{"resource": person, "request": {"method": "POST", "url": "Patient"}}]},
                     question({"name": "tx-resource", "resource": person}), question({"name": "valueSet", "resource": person}), question({"name": "patient", "resource": person}),
                     question({"name": "tx-resource", "resource": {"resourceType": "ValueSet", "contained": [person]}}),
                     question({"name": "tx-resource", "resource": {"resourceType": "ValueSet", "extension": [{"x": person}]}}),
                     question({"name": "validation", "resource": question({"name": "tx-resource", "resource": person})}), [person], "text", None):
            with self.subTest(body=str(body)[:60]):
                self.refused(body)
        self.refused({"resourceType": "Bundle", "type": "transaction", "entry": []}, tx.BASE)

    def test_other_values(self):
        for p in ({"name": "identifier", "valueString": "x"}, {"name": "code", "valueIdentifier": {"value": "x"}}, {"name": "coding", "valueCoding": {"system": ICD, "extension": []}},
                  {"name": "coding", "valueCoding": {"system": "member 123", "code": "1"}}, {"name": "display", "valueString": "x" * 1001}, {"name": "display", "valueString": "a\nb"},
                  {"name": "abstract", "valueBoolean": "true"}, {"name": "code"}, {"name": "code", "valueCode": "a", "valueString": "b"},
                  {"name": "codeableConcept", "valueCodeableConcept": {"coding": [], "subject": "x"}}, {"valueString": "x"}):
            with self.subTest(p=p):
                self.refused(question(p))
        for data in (b"", b"<Parameters/>", b"\xff", b"[" * 100000):
            with self.assertRaises(tx.Refused):
                tx.rewritten(VALIDATE, data)

    def test_free_text_and_narratives_are_left_out(self):
        concept = {"name": "codeableConcept", "valueCodeableConcept": {"coding": [{"system": ICD, "code": "E11.9", "userSelected": True}], "text": "what somebody wrote"}}
        value_set = {"name": "tx-resource", "resource": {"resourceType": "ValueSet", "url": "http://x.org/v", "text": {"div": "narrative"}, "contact": [{"name": "Someone"}],
                                                         "compose": {"include": [{"system": ICD}]}}}
        out = json.dumps(self.sent({"resourceType": "Parameters", "parameter": [concept, value_set]}))
        for gone in ("somebody", "narrative", "Someone", "userSelected"):
            self.assertNotIn(gone, out)
        self.assertIn("compose", out)

    def test_queries(self):
        find, one = tx.GETS[f"{tx.BASE}/ValueSet"], tx.GETS[f"{tx.BASE}/ValueSet/$validate-code"]
        self.assertEqual(tx.query("/p", "url=http://x.org/v", find), "/p?url=http%3A%2F%2Fx.org%2Fv")
        self.assertEqual(tx.query("/p", "", tx.GETS[f"{tx.BASE}/metadata"]), "/p")
        said = "url=http://x.org/v&code=E11.9&default-to-latest-version=true&system-version=http://loinc.org|2.81&inferSystem=true"
        self.assertEqual(parse_qs(tx.query("/p", said, one)[3:]), parse_qs(said))
        self.assertLessEqual(one.keys(), tx.SIMPLE)
        self.assertIn("urn%3Auuid", tx.query("/p", "url=urn:uuid:1e655f61-91f4-4eff-bafe-8878913fea50&code=NM", one))
        for text, allowed in (("name=Someone", find), ("", find), ("_summary=true", find), ("url=/etc/passwd", find), ("url=urn:uuid:1e655f61-91f4-4eff-bafe-8878913fea50", find), ("url=urn:uuid:x&code=1", one), ("mode=other", tx.GETS[f"{tx.BASE}/metadata"]),
                              ("code=a%0Ab", one), ("patient=1", one)):
            with self.subTest(text=text), self.assertRaises(tx.Refused):
                tx.query("/p", text, allowed)


class Proxy(unittest.TestCase):
    """The program itself, on its socket, with a stand-in for the server."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.server = tx.serve(self.directory)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.calls, self.replies = [], []

        def ask(_, method, target, body, headers):
            self.calls.append((method, target, body, headers))
            reply = self.replies.pop(0) if self.replies else answered()
            if isinstance(reply, Exception):
                raise reply
            return reply
        for p in (patch.object(tx.Upstream, "ask", ask), patch.object(tx.Handler, "waits", (0, 0))):
            p.start()
            self.addCleanup(p.stop)

    def request(self, method, path, body=None, headers=None):
        connection = tx.Local(self.directory / "tx.sock")
        connection.request(method, path, json.dumps(body) if body is not None else None, headers or {})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def coverage(self):
        return tx.coverage(tx.lines(self.directory / "requests.jsonl"))

    def test_a_code(self):
        self.assertEqual(self.request("POST", VALIDATE + "?", question())[0], 200)
        method, target, body, headers = self.calls[0]
        self.assertEqual((method, target, json.loads(body)), ("POST", VALIDATE, question()))
        got = self.coverage()
        self.assertEqual((got["complete"], got["codes_by_system"]), (True, {ICD: {"valid": 1}}))
        self.assertNotIn("E11", (self.directory / "requests.jsonl").read_text())

    def test_no_header_of_the_client_leaves(self):
        self.request("POST", VALIDATE, question(), {"Authorization": "Bearer x", "Cookie": "a=b", "X-Forwarded-For": "10.0.0.1", "User-Agent": "someone", "X-Cache-Id": "abc-1"})
        self.assertEqual(self.calls[0][3], {"Host": tx.HOST, "User-Agent": tx.AGENT, "Accept": "application/fhir+json",
                                            "Content-Type": "application/fhir+json", "x-cache-id": "abc-1"})

    def test_what_is_refused_reaches_nobody(self):
        for method, path in (("GET", "https://example.org/"), ("CONNECT", "example.org:443"), ("GET", f"{tx.BASE}/Patient"), ("POST", f"{tx.BASE}/Patient"),
                             ("GET", f"{tx.BASE}/../r5/metadata"), ("PUT", f"{tx.BASE}/ValueSet/1"), ("DELETE", f"{tx.BASE}/ValueSet/1"), ("GET", f"{tx.BASE}/ValueSet"),
                             ("POST", f"{VALIDATE}?x=1"), ("POST", "//example.org/r4/ValueSet/$validate-code"), ("GET", "http://169.254.169.254/latest/meta-data")):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.request(method, path, question() if method == "POST" else None)[0], 403)
        self.assertEqual(self.request("POST", VALIDATE, {"resourceType": "Patient"})[0], 403)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.coverage()["complete"])

    def test_no_answer_is_not_a_valid_code(self):
        for reply, status in ((OSError("down"), 503), ((503, {}, b""), 503), ((302, {"location": "https://example.org/"}, b""), 502)):
            with self.subTest(status=status):
                self.replies[:] = [reply] * 3
                before = len(tx.lines(self.directory / "requests.jsonl"))
                self.assertEqual(self.request("POST", VALIDATE, question())[0], status)
                got = tx.coverage(tx.lines(self.directory / "requests.jsonl")[before:])
                self.assertEqual((got["complete"], got["unavailable"], got["codes_by_system"]), (False, 1, {}))
        self.assertTrue(all(c[1] == VALIDATE for c in self.calls), "the redirect was not followed")

    def test_it_asks_again(self):
        self.replies[:] = [OSError("reset"), (502, {}, b"")]
        self.assertEqual(self.request("POST", VALIDATE, question())[0], 200)
        self.assertEqual((len(self.calls), self.coverage()["complete"]), (3, True))

    def test_it_does_not_ask_for_ever(self):
        """Four times at the most, and no more once the time is over."""
        self.assertEqual((len(tx.WAITS), sum(tx.WAITS) * 1.5 < tx.LONGEST), (3, True))
        with patch.object(tx.Handler, "waits", (0, 0, 0)):
            self.replies[:] = [OSError("down")] * 9
            self.assertEqual(self.request("POST", VALIDATE, question())[0], 503)
            self.assertEqual(len(self.calls), 4)
            with patch.object(tx.Handler, "longest", -1):
                self.assertEqual(self.request("POST", VALIDATE, question())[0], 503)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.coverage()["unavailable"], 2)

    def test_what_came_back(self):
        fragment = {"name": "issues", "resource": {"resourceType": "OperationOutcome", "issue": [{"severity": "warning", "code": "code-invalid"}]}}
        for reply, said in ((answered(False), "invalid"), (answered(True, fragment), "not_in_fragment"), (answered(False, {"name": "x-caused-by-unknown-system", "valueCanonical": ICD}), "system_not_there"),
                            ((200, {}, b"<html>"), "error"), ((422, {}, b'{"resourceType": "OperationOutcome"}'), "error")):
            self.replies[:] = [reply]
            before = len(tx.lines(self.directory / "requests.jsonl"))
            self.request("POST", VALIDATE, question())
            self.assertEqual(tx.coverage(tx.lines(self.directory / "requests.jsonl")[before:])["codes_by_system"], {ICD: {said: 1}})
        self.replies[:] = [(500, {}, b"{}")]
        self.request("POST", VALIDATE, question())
        self.assertFalse(self.coverage()["complete"])

    def test_nothing_asked_is_not_complete(self):
        self.assertFalse(tx.coverage([])["complete"])
        self.request("GET", f"{tx.BASE}/metadata")
        self.assertFalse(self.coverage()["complete"])

    def test_the_socket_is_only_for_its_owner(self):
        self.assertEqual((self.directory / "tx.sock").stat().st_mode & 0o777, 0o600)


class Relay(unittest.TestCase):
    def test_from_the_address_to_the_socket(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX) as listener:
            path = f"{temp}/s"
            listener.bind(path)
            listener.listen()

            def echo():
                c, _ = listener.accept()
                with c:
                    c.sendall(c.recv(100)[::-1])
            threading.Thread(target=echo, daemon=True).start()
            code = ("import socket\nwith socket.create_connection(('127.0.0.1', 8080), 5) as s:\n    s.sendall(b'abc'); s.shutdown(1)\n    raise SystemExit(0 if s.recv(9) == b'cba' else 3)")
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", 8080)) == 0:
                    self.skipTest("port 8080 is in use here; in the container it is always free")
            import subprocess
            done = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/tx_proxy.py"), "relay", path, sys.executable, "-c", code], timeout=20)
            self.assertEqual(done.returncode, 0)


class Report(unittest.TestCase):
    """A validation whose codes were not all checked fails, and says why."""
    def test_the_summary(self):
        import validate
        ok = [{"operation": "x", "outcome": "answered", "status": 200, "systems": {ICD: {"valid": 1}}}]
        for requests, passes in ((ok, True), ([], False), ([*ok, {"operation": "x", "outcome": "unavailable", "why": "status 503"}], False),
                                 ([*ok, {"operation": "x", "outcome": "refused", "why": "y"}], False)):
            with self.subTest(requests=requests), tempfile.TemporaryDirectory() as temp, patch("builtins.print"):
                summary = validate.summarize([], {"Patient": 1}, {}, Path(temp), tx=tx.SERVER, coverage=tx.coverage(requests))
                self.assertEqual((summary["terminology_checked"], validate.report(summary, Path(temp)) == []), (passes, passes))


class Session(unittest.TestCase):
    """The whole validation is made again only when the server did not open the session, and what counts is the run that gave the results."""
    STOPPED = "at org.hl7.fhir.r4.utils.client.FHIRToolingClient.getCapabilitiesStatement(FHIRToolingClient.java:142)\nSocketException: Socket closed"
    DOWN = {"operation": "GET metadata", "outcome": "unavailable", "why": "TimeoutError", "codes": 0}

    def setUp(self):
        sys.path.insert(0, str(Path(tx.__file__).parents[1] / "fhir"))
        import validate
        self.v, self.waited = validate, []
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.dir / "requests.jsonl"
        self.enterContext(patch.object(validate.time, "sleep", self.waited.append))
        self.enterContext(patch.object(validate, "isolation", lambda *_: ["java"]))

    def run_with(self, *runs):
        """Each run: what the validator printed, what the proxy wrote down, whether there is a result."""
        left = list(runs)

        def run(cmd, **_):
            said, asked, result = left.pop(0)
            with open(self.log, "a") as f:
                f.writelines(json.dumps({"asked": self.v.time.time(), **r}) + "\n" for r in asked)
            if result:
                (self.dir / "results.json").write_text("{}")
            return subprocess.CompletedProcess(cmd, 0 if result else 1, said, "")
        with patch.object(self.v.subprocess, "run", run), patch("builtins.print"):
            try:
                return self.v.run_validator([], self.dir, tx=tx.SERVER, log=self.log)[1]
            finally:
                self.left = len(left)

    def test_again_after_a_session_that_did_not_open(self):
        good = {"operation": "POST ValueSet/$validate-code", "outcome": "answered", "status": 200, "ms": 9, "systems": {ICD: {"valid": 1}}}
        late = {**self.DOWN, "asked": 1.0}      # of the first run, written down during the second
        slow = {"operation": "GET metadata", "outcome": "answered", "status": 200, "ms": 25_000, "systems": {}}
        asked = self.run_with((self.STOPPED, [self.DOWN], False), (self.STOPPED, [slow], False), ("", [late, good], True))
        self.assertEqual((self.waited, tx.coverage(asked)["complete"], tx.coverage(asked)["requests"]), (list(self.v.SESSION_WAITS), True, 1))

    def test_not_for_ever(self):
        with self.assertRaisesRegex(SystemExit, "did not answer"):
            self.run_with(*[(self.STOPPED, [self.DOWN], False)] * 9)
        self.assertEqual((self.left, sum(self.waited) <= 120), (9 - 3, True))

    def test_any_other_failure_is_final(self):
        code = {"operation": "POST ValueSet/$validate-code", "outcome": "unavailable", "why": "TimeoutError", "codes": 1}
        fast = {"operation": "GET metadata", "outcome": "answered", "status": 200, "ms": 90, "systems": {}}
        refused = {"operation": "GET other", "outcome": "refused", "why": "x"}
        for said, asked in (("OutOfMemoryError", [self.DOWN]), (self.STOPPED, [self.DOWN, code]), (self.STOPPED, [fast]), (self.STOPPED, [refused])):
            with self.subTest(asked=asked), self.assertRaises(SystemExit):
                self.run_with((said, asked, False), ("", [], True))
            self.assertEqual((self.left, self.waited), (1, []))

    def test_an_answer_missing_in_the_run_that_counts(self):
        """There are results, but not of every code: not repeated, and not complete."""
        code = {"operation": "POST ValueSet/$validate-code", "outcome": "unavailable", "why": "TimeoutError", "codes": 1}
        self.assertFalse(tx.coverage(self.run_with(("", [code], True)))["complete"])


if __name__ == "__main__":
    unittest.main()
