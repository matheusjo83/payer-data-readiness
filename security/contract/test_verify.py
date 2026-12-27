"""Offline tests of the question to the verifier (item 13.3), with a stand-in for the GitHub CLI."""

import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import policy  # noqa: E402
import verify  # noqa: E402

STAND_IN = """#!/usr/bin/env python3
import json, pathlib, sys
here = pathlib.Path(__file__).parent
(here / "call.json").write_text(json.dumps(sys.argv[1:]))
sys.stdout.write((here / "answer").read_text())
sys.exit(int((here / "exit").read_text()))
"""
DATA = b"synthetic artifact"
DIGEST = hashlib.sha256(DATA).hexdigest()
EXPECTED = {"artifact": "tool", "version": "1", "issuer": "https://issuer.example.invalid",
            "repository": "https://github.com/synthetic/tool", "revision": "r1",
            "build": "https://github.com/synthetic/tool/.github/workflows/build.yml@refs/tags/v1"}
ANSWER = {"verificationResult": {
    "signature": {"certificate": {"issuer": EXPECTED["issuer"], "sourceRepositoryURI": EXPECTED["repository"],
                                  "sourceRepositoryDigest": "r1", "buildSignerURI": EXPECTED["build"]}},
    "statement": {"predicateType": "https://slsa.dev/provenance/v1", "subject": [{"digest": {"sha256": DIGEST}}]}}}
GOOD = {"statement": "build", "subject_sha256": DIGEST} | {k: EXPECTED[k] for k in ("issuer", "repository", "revision", "build")}


class VerifyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.tool, self.file = self.dir / "gh", self.dir / "artifact"
        self.tool.write_text(STAND_IN)
        self.tool.chmod(0o755)
        self.file.write_bytes(DATA)

    def ask(self, answer, code=0, expected=EXPECTED):
        (self.dir / "answer").write_text(answer if isinstance(answer, str) else json.dumps(answer))
        (self.dir / "exit").write_text(str(code))
        return verify.attestation(self.file, expected, str(self.tool))

    def test_what_is_asked_and_what_is_answered(self):
        self.assertEqual(self.ask([ANSWER]), GOOD)
        call = json.loads((self.dir / "call.json").read_text())
        self.assertEqual(call[:3], ["attestation", "verify", str(self.file)])
        self.assertEqual((call[call.index("--repo") + 1], call[call.index("--cert-oidc-issuer") + 1]),
                         ("synthetic/tool", EXPECTED["issuer"]))

    def test_a_bundle_next_to_the_file(self):
        bundle = self.file.with_name("artifact.sigstore.jsonl")
        bundle.write_text("{}")
        self.assertEqual(self.ask([ANSWER]), GOOD)
        self.assertEqual(json.loads((self.dir / "call.json").read_text())[-2:], ["--bundle", str(bundle)])

    def test_the_answer_comes_from_the_certificate(self):
        """Not from what was expected: another revision is reported as it is, for the policy to refuse."""
        other = copy.deepcopy(ANSWER)
        other["verificationResult"]["signature"]["certificate"]["sourceRepositoryDigest"] = "r2"
        self.assertEqual(self.ask([other]), GOOD | {"revision": "r2"})
        self.assertEqual(self.ask([other, ANSWER]), GOOD, "the expected one, if there are several")

    def test_a_publication_is_not_a_build(self):
        other = copy.deepcopy(ANSWER)
        other["verificationResult"]["statement"]["predicateType"] = "https://docs.pypi.org/attestations/publish/v1"
        self.assertEqual(self.ask([other])["statement"], "other")
        self.assertEqual(self.ask([other, ANSWER])["statement"], "build")

    def test_no_success_without_an_answer(self):
        other = copy.deepcopy(ANSWER)
        other["verificationResult"]["statement"]["subject"] = [{"digest": {"sha256": "0" * 64}}]
        for answer, code in (([ANSWER], 1), ([], 0), ("", 0), ("{", 0), ("null", 0), ([{}], 0), ([other], 0)):
            with self.subTest(answer=str(answer)[:20], code=code):
                self.assertEqual(set(self.ask(answer, code)), {"error"})
        self.assertEqual(set(self.ask([ANSWER], expected=EXPECTED | {"repository": "https://git.example.invalid/a/b"})), {"error"})
        self.tool.unlink()
        self.assertEqual(verify.attestation(self.file, EXPECTED, str(self.tool)), {"error": "FileNotFoundError"})

    def test_only_inventoried_and_expected_files_are_asked_about(self):
        self.ask([ANSWER])
        documents = policy.base_case()[0]
        engine = documents["inventory"]["artifacts"][0]
        engine |= {"name": "tool", "version": "1", "sha256": DIGEST}
        trust = {"contract_version": policy.VERSION, "identities": [EXPECTED]}
        files = self.dir / "files"
        files.mkdir()

        def ask(directory=files, trust=trust):
            return policy.verify_artifacts(directory, documents, trust, str(self.tool))
        self.assertEqual(ask(), {}, "the file is not there")
        (files / "any name").write_bytes(DATA)
        self.assertEqual(ask(), {DIGEST: GOOD})
        self.assertEqual(ask(trust=trust | {"identities": []}), {})
        self.assertEqual(ask(None), {})
        documents["inventory"] = None
        self.assertEqual(ask(), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
