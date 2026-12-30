"""Offline tests of the question to the verifier (item 13.3), with a stand-in for the GitHub CLI."""

import base64
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa, utils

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
EXPECTED = {"level": "P1", "artifact": "tool", "version": "1", "architecture": "amd64", "sha256": DIGEST, "issuer": "https://issuer.example.invalid",
            "repository": "https://github.com/synthetic/tool", "revision": "r1",
            "build": "https://github.com/synthetic/tool/.github/workflows/build.yml@refs/tags/v1"}
ANSWER = {"verificationResult": {
    "signature": {"certificate": {"issuer": EXPECTED["issuer"], "sourceRepositoryURI": EXPECTED["repository"],
                                  "sourceRepositoryDigest": "r1", "buildSignerURI": EXPECTED["build"]}},
    "statement": {"predicateType": "https://slsa.dev/provenance/v1", "subject": [{"digest": {"sha256": DIGEST}}]}}}
# As GitHub signs a release: its own certificate, the same for every repository, and the release named in the statement.
PACKAGE = "pkg:github/synthetic/tool@v1"
RELEASED = EXPECTED | {"level": "P3", "sha256": DIGEST, "statement": "release", "issuer": "https://releases.example.invalid", "revision": "5" * 40, "build": PACKAGE}
RELEASE = {"verificationResult": {
    "signature": {"certificate": {"subjectAlternativeName": RELEASED["issuer"], "certificateIssuer": "CN=synthetic"}},
    "statement": {"predicateType": "https://in-toto.io/attestation/release/v0.2",
                  "predicate": {"purl": PACKAGE, "repository": "synthetic/tool", "tag": "v1"},
                  "subject": [{"uri": PACKAGE, "digest": {"sha1": "5" * 40}}, {"name": "artifact", "digest": {"sha256": DIGEST}}]}}}
PGP = json.loads((policy.HERE / "fixtures/openpgp.json").read_text())
ISSUER = f"openpgp:{PGP['fingerprints']['good']}"
SIGNED = EXPECTED | {"level": "P3", "sha256": DIGEST, "statement": "detached-signature", "public_key": PGP["keys"]["good"], "issuer": ISSUER,
                     "repository": verify.NOT_SHOWN, "revision": "signed at 2026-06-01T00:00:00Z", "build": verify.NOT_SHOWN}
IDENTITY = ("issuer", "repository", "revision", "build")
GOOD = {"statement": "build", "subject_sha256": DIGEST} | {k: EXPECTED[k] for k in ("issuer", "repository", "revision", "build")}


class ConditionTests(unittest.TestCase):
    """What a syscall profile enforces, by its content."""

    def profile(self, **changes):
        clone = {"names": ["clone"], "action": "SCMP_ACT_ALLOW", "args": [{"index": 0, "value": 0x7E030000, "op": "SCMP_CMP_MASKED_EQ"}]}
        return {"defaultAction": "SCMP_ACT_ERRNO", "archMap": [{"architecture": "SCMP_ARCH_X86_64", "subArchitectures": []}],
                "syscalls": [{"names": ["fork", "read"], "action": "SCMP_ACT_ALLOW"}, clone | changes.pop("clone", {}), *changes.pop("more", [])]} | changes

    def test_forbids(self):
        argument = {"index": 0, "value": 0x10000, "op": "SCMP_CMP_MASKED_EQ"}
        for name, changes in {"clone without the flag": {}, "only that flag": {"clone": {"args": [argument]}},
                              "without clone": {"syscalls": []},
                              "clone3 refused by name": {"more": [{"names": ["clone3"], "action": "SCMP_ACT_ERRNO"}]},
                              "another action": {"defaultAction": "SCMP_ACT_KILL_PROCESS"}}.items():
            with self.subTest(name):
                self.assertTrue(verify.forbids_threads(self.profile(**changes)))

    def test_does_not_forbid(self):
        argument, amd64 = {"index": 0, "value": 0x10000, "op": "SCMP_CMP_MASKED_EQ"}, {"architecture": "SCMP_ARCH_X86_64", "subArchitectures": []}
        allowed = lambda *names: {"names": list(names), "action": "SCMP_ACT_ALLOW"}  # noqa: E731
        for name, changes in {
                "what is not named is allowed": {"defaultAction": "SCMP_ACT_ALLOW"}, "only logged": {"defaultAction": "SCMP_ACT_LOG"},
                "clone without conditions": {"clone": {"args": []}}, "clone without arguments": {"clone": {"args": None}},
                "the flag as an alternative": {"clone": {"args": [argument, {"index": 0, "value": 0x10000, "op": "SCMP_CMP_EQ"}]}},
                "with one more argument": {"clone": {"args": [argument, {"index": 1, "value": 1, "op": "SCMP_CMP_EQ"}]}},
                "a second rule for clone": {"more": [allowed("clone")]},
                "a rule for some capability": {"more": [allowed("clone") | {"includes": {"caps": ["CAP_SYS_ADMIN"]}}]},
                "clone3": {"more": [allowed("read", "clone3")]}, "clone3 with a condition": {"more": [allowed("clone3") | {"args": [argument]}]},
                "clone only logged": {"more": [allowed("clone") | {"action": "SCMP_ACT_LOG"}]},
                "Docker's own": {"clone": {"args": [argument | {"value": 2114060288}]}},
                "the flag asked for": {"clone": {"args": [argument | {"valueTwo": 0x10000}]}},
                "another argument": {"clone": {"args": [argument | {"index": 1}]}}, "another comparison": {"clone": {"args": [argument | {"op": "SCMP_CMP_NE"}]}},
                "calls of 32 bits": {"archMap": [amd64 | {"subArchitectures": ["SCMP_ARCH_X86"]}]},
                "one more architecture": {"archMap": [amd64, {"architecture": "SCMP_ARCH_AARCH64"}]}, "another architecture": {"archMap": [{"architecture": "SCMP_ARCH_AARCH64"}]},
                "the older list": {"architectures": ["SCMP_ARCH_X86_64"]}, "the older name": {"more": [{"name": "clone", "names": [], "action": "SCMP_ACT_ALLOW"}]}}.items():
            with self.subTest(name):
                self.assertFalse(verify.forbids_threads(self.profile(**changes)))

    def test_what_is_not_understood_enforces_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "profile.json"
            for content, expected in ((json.dumps(self.profile()).encode(), ["no-new-threads"]), (b"{}", []), (b"[]", []), (b"", []), (b"\xff\x00", []),
                                      (json.dumps({"defaultAction": "SCMP_ACT_ERRNO"}).encode(), []), (json.dumps(self.profile(syscalls=[1])).encode(), [])):
                with self.subTest(content=content[:20]):
                    path.write_bytes(content)
                    self.assertEqual(verify.conditions(path), expected)


class WithStandIn(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.tool, self.file = self.dir / "gh", self.dir / "artifact"
        self.tool.write_text(STAND_IN)
        self.tool.chmod(0o755)
        self.file.write_bytes(DATA)


class VerifyTests(WithStandIn):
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
        self.assertEqual(self.ask([other])["statement"], "publication")
        self.assertEqual(self.ask([other, ANSWER])["statement"], "build")
        self.assertNotIn("--predicate-type", json.loads((self.dir / "call.json").read_text()))
        other["verificationResult"]["statement"]["predicateType"] = "https://synthetic.example.invalid/v1"
        self.assertEqual(self.ask([other])["statement"], "other")

    def test_the_publisher_is_asked_about_by_its_own_kind(self):
        predicate, other = "https://docs.pypi.org/attestations/publish/v1", copy.deepcopy(ANSWER)
        other["verificationResult"]["statement"]["predicateType"] = predicate
        self.assertEqual(self.ask([ANSWER, other], expected=EXPECTED | {"level": "P3", "statement": "publication"}), GOOD | {"statement": "publication"})
        call = json.loads((self.dir / "call.json").read_text())
        self.assertEqual(call[call.index("--predicate-type") + 1], predicate)

    def test_a_release(self):
        """What GitHub states of an immutable release: one answer, not a list, and the identity is in the signed statement."""
        good = {"statement": "release", "subject_sha256": DIGEST} | {k: RELEASED[k] for k in IDENTITY}
        self.assertEqual(self.ask(RELEASE, expected=RELEASED), good)
        self.assertEqual(json.loads((self.dir / "call.json").read_text()),
                         ["release", "verify-asset", "v1", str(self.file), "--repo", "synthetic/tool", "--format", "json"])
        for kind, expected in (("release/v0.1", "release"), ("release/v0.3", "other"), ("another/v0.2", "other")):
            other = copy.deepcopy(RELEASE)
            other["verificationResult"]["statement"]["predicateType"] = f"https://in-toto.io/attestation/{kind}"
            self.assertEqual(self.ask([other], expected=RELEASED), good | {"statement": expected}, kind)
        # Another repository's release may have the same file: it is reported as it is, for the policy to refuse.
        other = json.loads(json.dumps(RELEASE).replace("pkg:github/synthetic/tool@", "pkg:github/another/tool@"))
        self.assertEqual(self.ask(other, expected=RELEASED), good | {"repository": "https://github.com/another/tool", "build": "pkg:github/another/tool@v1"})

    def test_a_release_not_understood(self):
        def without(change):
            other = copy.deepcopy(RELEASE)
            change(other["verificationResult"])
            return other
        changes = {"no file": lambda r: r["statement"]["subject"].pop(1), "another file": lambda r: r["statement"]["subject"][1].update(digest={"sha256": "0" * 64}),
                   "no release": lambda r: r["statement"]["subject"].pop(0), "two releases": lambda r: r["statement"]["subject"].append(r["statement"]["subject"][0]),
                   "no name of the release": lambda r: r["statement"]["predicate"].pop("purl"),
                   "a package of another kind": lambda r: r["statement"]["predicate"].update(purl="pkg:pypi/tool@v1"),
                   "no signer": lambda r: r["signature"]["certificate"].pop("subjectAlternativeName")}
        for name, change in changes.items():
            with self.subTest(name):
                self.assertEqual(set(self.ask(without(change), expected=RELEASED)), {"error"})
        self.assertEqual(set(self.ask(RELEASE, 1, RELEASED)), {"error"})
        (self.dir / "call.json").unlink()
        for build in ("v1", "pkg:github/another/tool@v1", "pkg:github/synthetic/tool@--help", "pkg:github/synthetic/tool@"):
            with self.subTest(build):
                self.assertEqual(set(self.ask(RELEASE, expected=RELEASED | {"build": build})), {"error"})
        self.assertFalse((self.dir / "call.json").exists(), "nothing was asked")

    def test_a_signature_next_to_the_file(self):
        """Real OpenPGP signatures by synthetic keys. The system's gpgv ends well for most of the bad ones."""
        def ask(signature="good", key="good", data=DATA):
            self.file.write_bytes(data)
            self.file.with_name("artifact.asc").write_text(PGP["signatures"].get(signature, signature))
            return verify.openpgp(self.file, SIGNED | {"public_key": PGP["keys"].get(key, key)})
        self.assertEqual(ask(), {"statement": "detached-signature", "subject_sha256": DIGEST} | {k: SIGNED[k] for k in IDENTITY})
        self.assertEqual(ask("other", "other")["issuer"], f"openpgp:{PGP['fingerprints']['other']}")
        for name, given in {"another file": {"data": DATA + b"."}, "another key's": {"signature": "other"}, "revoked": {"signature": "other", "key": "revoked"},
                            "expired": {"signature": "expired", "key": "expired"}, "SHA-1": {"signature": "sha1", "key": "rsa"},
                            "SHA-224": {"signature": "sha224", "key": "rsa"}, "not a signature": {"signature": "synthetic"}, "nothing": {"signature": ""},
                            "not a key": {"key": "a2V5"}, "a key not in base64": {"key": "?"},
                            "two signatures": {"signature": PGP["signatures"]["good"] + PGP["signatures"]["other"]}}.items():
            with self.subTest(name):
                self.assertEqual(set(ask(**given)), {"error"})
        self.file.with_name("artifact.asc").unlink()
        self.assertEqual(verify.openpgp(self.file, SIGNED), {"error": "no signature next to the file"})
        self.file.with_name("artifact.asc").write_text(PGP["signatures"]["good"])
        self.assertEqual(verify.openpgp(self.file, SIGNED, str(self.dir / "absent")), {"error": "FileNotFoundError"})

    def test_what_the_status_lines_have_to_say(self):
        """With a stand-in that always ends well: one signature, good and of a strong digest."""
        good = f"[GNUPG:] GOODSIG 1 x\n[GNUPG:] VALIDSIG {'A' * 40} 2026-06-01 1780272000 0 4 0 22 10 00 {'B' * 40}\n"
        new = "[GNUPG:] NEWSIG\n"
        self.file.with_name("artifact.asc").write_text("x")
        self.tool.write_text("#!/usr/bin/env python3\nimport pathlib, sys\nsys.stdout.write((pathlib.Path(__file__).parent / 'answer').read_text())\n")
        for name, said, ok in (("good", new + good, True), ("two", new + new + good + good, False), ("one of two", new + good + new + "[GNUPG:] ERRSIG 2\n", False),
                               ("not good", new + good.replace("GOODSIG", "EXPSIG"), False), ("not valid", new + "[GNUPG:] GOODSIG 1 x\n", False),
                               ("cut", new + good[:-42] + "\n", False), ("weak", new + good.replace(" 10 00", " 2 00"), False), ("silent", "", False),
                               ("only words", (new + good).replace("[GNUPG:] ", ""), False)):
            with self.subTest(name):
                (self.dir / "answer").write_text(said)
                answer = verify.openpgp(self.file, SIGNED, str(self.tool))
                self.assertEqual("error" not in answer, ok)
                if ok:      # a subkey signs: the identity is that of the whole key
                    self.assertEqual(answer["issuer"], "openpgp:" + "B" * 40)

    def test_a_signed_file(self):
        """Made here with a key of its own: all the bytes are covered, those that say what it is included."""
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        footer = b"".join(f.ljust(32, b"\0") for f in (b"", b"", b"", b"CPP", b"abc123", b"v2.0.1", b"linux_amd64", b"4"))
        body = b"x" * ((1 << 20) + 7) + footer
        pieces = b"".join(hashlib.sha256(body[i:i + (1 << 20)]).digest() for i in range(0, len(body), 1 << 20))
        signed = body + key.sign(hashlib.sha256(pieces).digest(), padding.PKCS1v15(), utils.Prehashed(hashes.SHA256()))
        expected = {"statement": "signature", "public_key": base64.b64encode(public).decode()}
        self.file.write_bytes(signed)
        self.assertEqual(verify.signature(self.file, expected), {
            "statement": "signature", "subject_sha256": hashlib.sha256(signed).hexdigest(), "issuer": f"sha256:{hashlib.sha256(public).hexdigest()}",
            "repository": verify.NOT_SHOWN, "revision": "abc123", "build": "v2.0.1 linux_amd64"})
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        for name, data, key in (("first byte", b"y" + signed[1:], None), ("platform", signed.replace(b"linux_amd64", b"linux_arm64"), None),
                                ("signature", signed[:-1] + bytes([signed[-1] ^ 1]), None), ("nothing", b"", None),
                                ("another key", signed, base64.b64encode(other).decode()), ("no key", signed, "synthetic")):
            with self.subTest(name):
                self.file.write_bytes(data)
                self.assertEqual(set(verify.signature(self.file, expected | ({"public_key": key} if key else {}))), {"error"})

    def test_a_verifier_that_ends_badly(self):
        """Whatever it wrote before that."""
        self.file.with_name("artifact.asc").write_text("x")
        self.tool.write_text(f"#!/bin/sh\nprintf '[GNUPG:] NEWSIG\\n[GNUPG:] GOODSIG 1 x\\n[GNUPG:] VALIDSIG {'A' * 40} d 1780272000 0 4 0 22 10 00 {'B' * 40}\\n'\nexit $(cat {self.dir}/exit)\n")
        for code, ok in ((0, True), (1, False), (2, False)):
            (self.dir / "exit").write_text(str(code))
            self.assertEqual("error" not in verify.openpgp(self.file, SIGNED, str(self.tool)), ok, code)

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
        engine |= {"name": "tool", "version": "1", "architecture": "amd64", "sha256": DIGEST}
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


class RefusedTests(WithStandIn):
    """From the verifier's answer to the decision, for each kind of statement: with everything in order the file is accepted, and
    each thing that may be wrong with it is enough to refuse it."""
    KINDS = {"build": EXPECTED, "publication": EXPECTED | {"level": "P3", "sha256": DIGEST, "statement": "publication"}, "release": RELEASED,
             "detached-signature": SIGNED}

    def decide(self, kind, expected=None, architecture="amd64", answer=None, code=0, asc="good", record=None, late=False, data=DATA):
        identity = self.KINDS[kind] | {"artifact": "library", "version": "1.0.0"} | (expected or {})
        documents, sboms, now, execution = policy.base_case()
        documents = json.loads(json.dumps(documents).replace("d" * 64, DIGEST))
        outside = json.loads(json.dumps(policy.base_outside()).replace("d" * 64, DIGEST))
        sboms = {name: content.replace(b"d" * 64, DIGEST.encode()) for name, content in sboms.items()}
        library, stated = documents["inventory"]["artifacts"][3], self.KINDS[kind]
        library["architecture"] = architecture
        library["sbom"]["sha256"] = policy.sha256(sboms[library["sbom"]["path"]])
        for scan in documents["scans"]["scans"]:
            if scan["artifact_sha256"] == DIGEST:
                scan["sbom_sha256"] = library["sbom"]["sha256"]
        entry = next(r for r in documents["provenance"]["records"] if r["artifact_sha256"] == DIGEST)
        entry["attestation"]["statement"] = kind
        entry["issuer"]["observed"], entry["build"]["observed"] = stated["issuer"], stated["build"]
        entry["source"] |= {"observed_repository": stated["repository"], "observed_revision": stated["revision"]}
        if record:
            record(entry)
        for approval in documents["p3_approvals"]["approvals"]:
            approval |= {"architecture": architecture, "inventory_sha256": policy.sha256(policy.encode(library)),
                         "identity": {"issuer": identity["issuer"], "repository": identity["repository"], "statement": kind if kind != "build" else "publication"}}
            if late:
                approval["expires_at"] = policy.format_time(now)
        outside["trust"]["identities"][2] = identity
        if answer is None:
            answer = {"build": [ANSWER], "release": RELEASE}.get(kind)
        if kind == "publication" and answer is None:
            answer = json.loads(json.dumps([ANSWER]).replace("https://slsa.dev/provenance/v1", verify.PREDICATES["publication"]))
        files = self.dir / f"files-{len(list(self.dir.iterdir()))}"
        files.mkdir()
        (files / "artifact").write_bytes(data)
        if asc:
            (files / "artifact.asc").write_text(PGP["signatures"].get(asc, asc))
        (self.dir / "answer").write_text(json.dumps(answer))
        (self.dir / "exit").write_text(str(code))
        self.assertEqual(policy.structure_errors("trust", outside["trust"]), [])
        outside["verification"].pop(DIGEST)
        outside["verification"] |= policy.verify_artifacts(files, documents, outside["trust"], str(self.tool))
        policy.bind_content(documents, outside["observations"])
        result = policy.evaluate(documents=documents, sboms=sboms, now=now, execution=execution, **outside)
        return result["artifacts"][3]

    def test_in_order(self):
        for kind in self.KINDS:
            with self.subTest(kind):
                result = self.decide(kind)
                self.assertEqual((result["provenance"], result["eligible"], result["blocking"]), ("verified", True, []))

    def refused(self, kind, state, **given):
        result = self.decide(kind, **given)
        self.assertFalse(result["eligible"], kind)
        self.assertIn(result["provenance"], state, kind)
        self.assertEqual([r["code"] for r in result["blocking"] if not r["code"].startswith("provenance")], [], kind)

    def test_another_identity(self):
        """The document says the same as the trusted file, and the signature says another: the signature counts."""
        for kind in self.KINDS:
            issuer = {"expected": {"issuer": "openpgp:" + "0" * 40 if kind == "detached-signature" else "https://another.example.invalid"}}
            self.refused(kind, {"invalid"}, record=lambda r, i=issuer: r["issuer"].update(observed=i["expected"]["issuer"]), **issuer)

    def test_another_digest(self):
        other = lambda a: json.loads(json.dumps(a).replace(DIGEST, "0" * 64))    # noqa: E731
        published = json.loads(json.dumps([ANSWER]).replace("https://slsa.dev/provenance/v1", verify.PREDICATES["publication"]))
        for kind, answer in (("build", [ANSWER]), ("publication", published), ("release", RELEASE)):
            self.refused(kind, {"inconclusive"}, answer=other(answer))
        # The file itself is another: it is not the inventoried one, so nothing is verified about that one.
        for kind in self.KINDS:
            self.refused(kind, {"declared"}, data=DATA + b".")
            if kind != "build":
                self.refused(kind, {"invalid"}, expected={"sha256": "0" * 64})

    def test_another_architecture(self):
        for kind in self.KINDS:
            self.refused(kind, {"inconclusive"}, architecture="arm64")

    def test_another_repository(self):
        text = {"build": [ANSWER], "release": RELEASE,
                "publication": json.loads(json.dumps([ANSWER]).replace("https://slsa.dev/provenance/v1", verify.PREDICATES["publication"]))}
        for kind, answer in text.items():
            self.refused(kind, {"invalid"}, answer=json.loads(json.dumps(answer).replace("synthetic/tool", "another/tool")))
        # An OpenPGP signature shows none, so none can be expected of it.
        self.refused("detached-signature", {"invalid"}, expected={"repository": "https://github.com/synthetic/tool"},
                     record=lambda r: r["source"].update(observed_repository="https://github.com/synthetic/tool"))

    def test_a_signature_that_does_not_verify(self):
        for kind in ("build", "publication", "release"):
            self.refused(kind, {"inconclusive"}, code=1)
        for asc in ("other", "sha1", "synthetic"):
            self.refused("detached-signature", {"inconclusive"}, asc=asc)

    def test_a_publication_presented_as_a_build(self):
        """The file is the right one and the signature is good, and still nobody showed how it was built."""
        for kind in ("publication", "release"):
            answer = json.loads(json.dumps([ANSWER]).replace("https://slsa.dev/provenance/v1", {"publication": verify.PREDICATES["publication"]}.get(kind, "https://in-toto.io/attestation/release/v0.2")))
            self.refused("build", {"invalid"}, answer=answer)
            self.refused("build", {"inconclusive"}, answer=answer, record=lambda r, k=kind: r["attestation"].update(statement=k))
        self.refused("build", {"inconclusive"}, answer=[], record=lambda r: r["attestation"].update(statement="detached-signature"))

    def test_expired(self):
        for kind in ("publication", "release", "detached-signature"):
            result = self.decide(kind, late=True)
            self.assertEqual((result["provenance"], result["eligible"]), ("verified", False))
            self.assertEqual([r["code"] for r in result["blocking"]], ["p3-expired"])
        self.refused("detached-signature", {"inconclusive"}, asc="expired", expected={"public_key": PGP["keys"]["expired"]})

    def test_incomplete(self):
        def without(answer, *path):
            answer = copy.deepcopy(answer)
            node = answer["verificationResult"]
            for part in path[:-1]:
                node = node[part]
            del node[path[-1]]
            return answer
        published = json.loads(json.dumps(ANSWER).replace("https://slsa.dev/provenance/v1", verify.PREDICATES["publication"]))
        for kind, answer in (("build", ANSWER), ("publication", published)):
            self.refused(kind, {"inconclusive"}, answer=[without(answer, "signature", "certificate", "sourceRepositoryDigest")])
        self.refused("release", {"inconclusive"}, answer=without(RELEASE, "statement", "predicate", "purl"))
        self.refused("detached-signature", {"inconclusive"}, asc=None)
        for kind in self.KINDS:
            self.refused(kind, {"inconclusive"}, record=lambda r: r["build"].update(observed=None))
            self.refused(kind, {"inconclusive"}, record=lambda r: r["source"].update(status="absent"))


class RunRecordTests(unittest.TestCase):
    """What the launcher wrote of a run, one thing wrong at a time."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.launcher = self.dir / "run.py"
        self.launcher.write_text("the reviewed launcher")
        profile = {"defaultAction": "SCMP_ACT_ERRNO", "archMap": [{"architecture": "SCMP_ARCH_X86_64", "subArchitectures": []}],
                   "syscalls": [{"names": ["read"], "action": "SCMP_ACT_ALLOW"}]}
        container = {"image_sha256": "6" * 64, "architecture": "amd64", "seccomp": profile, "network": "none", "read_only": True,
                     "privileged": False, "capabilities_dropped": ["ALL"], "role": "source"}
        self.record = {"context": "local-sandbox", "finished_at": "2030-01-02T06:00:00Z", "profile_sha256": "8" * 64, "completed": True,
                       "launcher_sha256": hashlib.sha256(self.launcher.read_bytes()).hexdigest(),
                       "tried": {"source": {"a_thread": "refused"}, "pipeline": {
                           "a_thread": "refused", "outside": {"192.0.2.1": "unreachable", "192.0.2.2": "unreachable"}, "interfaces": ["lo"], "credential_like": []}},
                       "containers": [container, copy.deepcopy(container) | {"role": "pipeline", "network": "shared", "image_sha256": "7" * 64}]}

    def read(self, change=lambda r: None):
        record = copy.deepcopy(self.record)
        change(record)
        path = self.dir / "run.json"
        path.write_text(json.dumps(record))
        return verify.run_record(path, self.launcher)

    def test_a_good_one(self):
        seen = {"architecture": "amd64", "conditions": ["no-new-threads"], "isolated": True}
        self.assertEqual(self.read(), {
            "context": "local-sandbox", "finished_at": "2030-01-02T06:00:00Z", "configuration_sha256": "8" * 64, "complete": True,
            "containers": [seen | {"image_sha256": "6" * 64}, seen | {"image_sha256": "7" * 64}]})

    def test_not_understood(self):
        for change in (lambda r: r.pop("containers"), lambda r: r["containers"].clear(), lambda r: r["tried"].pop("pipeline"),
                       lambda r: r["tried"].pop("source"), lambda r: r["containers"][1].pop("seccomp"), lambda r: r.update(containers=None)):
            self.assertIn("not understood", self.read(change)["error"])
        (self.dir / "bad.json").write_text("{")
        self.assertIn("not understood", verify.run_record(self.dir / "bad.json", self.launcher)["error"])
        self.assertIn("not understood", verify.run_record(self.dir / "run.json", self.dir / "none.py")["error"])

    def test_another_launcher(self):
        self.assertEqual(self.read(lambda r: r.update(launcher_sha256="0" * 64)), {"error": "written by another launcher"})

    def test_a_run_that_shows_nothing(self):
        for change in (lambda r: r.update(completed=False), lambda r: r.update(completed="yes"),
                       lambda r: r["tried"]["source"].update(a_thread=None), lambda r: r["tried"]["pipeline"].update(a_thread=None)):
            self.assertIs(self.read(change)["complete"], False)

    def test_the_condition_is_read_in_each_container(self):
        seen = self.read(lambda r: r["containers"][1]["seccomp"].update(defaultAction="SCMP_ACT_ALLOW"))
        self.assertEqual([c["conditions"] for c in seen["containers"]], [["no-new-threads"], []])

    def test_not_isolated(self):
        """What the pipeline could reach is about them all: they share its network."""
        inside = lambda **k: lambda r: r["tried"]["pipeline"].update(k)   # noqa: E731
        every = (inside(outside={}), inside(outside={"192.0.2.1": "unreachable", "192.0.2.2": None}), inside(interfaces=["eth0", "lo"]),
                 inside(credential_like=["SOME_TOKEN"]), lambda r: r["containers"][0].update(network="shared"))
        for change in every:
            self.assertEqual([c["isolated"] for c in self.read(change)["containers"]], [False, False])
        for one in ({"network": "bridge"}, {"read_only": False}, {"privileged": True}, {"capabilities_dropped": []}):
            with self.subTest(one):
                self.assertEqual([c["isolated"] for c in self.read(lambda r, o=one: r["containers"][1].update(o))["containers"]], [True, False])


if __name__ == "__main__":
    unittest.main(verbosity=2)
