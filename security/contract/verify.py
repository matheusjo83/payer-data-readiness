"""Asks a verifier about the attestation of an artifact's build, on the artifact's bytes (ADR 0013).

policy.py calls it during an evaluation, so that "verified" is never only a word in a document. It
runs the GitHub CLI, which checks the signature, the certificate and the transparency log. The answer
is taken from the signed certificate and statement, not from what was asked for; policy.py compares it
with the expected identities. Any failure is an error in the answer, never a success.

The attestations are asked of GitHub, or read from FILE.sigstore.jsonl next to the artifact's FILE if
it is there. The signature is checked in both cases, so that file needs no trust."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

BUILD_STATEMENTS = {"https://slsa.dev/provenance/v1", "https://slsa.dev/provenance/v0.2"}
TIMEOUT = 120


def attestation(path: Path, expected: dict, tool: str = "gh") -> dict:
    """{statement, subject_sha256, issuer, repository, revision, build}, or {error}."""
    repository = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)", expected["repository"])
    if not repository:
        return {"error": "no verifier for this kind of repository"}
    bundle = path.with_name(path.name + ".sigstore.jsonl").resolve()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        done = subprocess.run([tool, "attestation", "verify", str(path.resolve()), "--repo", repository[1],
                               "--cert-oidc-issuer", expected["issuer"], "--format", "json",
                               *(["--bundle", str(bundle)] if bundle.is_file() else [])],
                              capture_output=True, text=True, timeout=TIMEOUT, env=os.environ | {"GH_PROMPT_DISABLED": "1"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": type(exc).__name__}
    if done.returncode:
        return {"error": f"the verifier refused it (exit {done.returncode})"}
    try:
        found = [read(entry["verificationResult"], digest) for entry in json.loads(done.stdout)]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"error": f"the verifier's answer was not understood ({type(exc).__name__})"}
    found = [f for f in found if f["subject_sha256"] == digest]
    if not found:
        return {"error": "no attestation of this digest"}
    # Several may be valid: a build among publications counts, and the expected one among builds.
    return max(found, key=lambda f: (f["statement"] == "build", sum(f[k] == expected[k] for k in expected if k in f)))


def read(result: dict, digest: str) -> dict:
    certificate, statement = result["signature"]["certificate"], result["statement"]
    subjects = {s["digest"].get("sha256") for s in statement["subject"]}
    return {"statement": "build" if statement["predicateType"] in BUILD_STATEMENTS else "other",
            "subject_sha256": digest if digest in subjects else None,
            "issuer": certificate["issuer"], "repository": certificate["sourceRepositoryURI"],
            "revision": certificate["sourceRepositoryDigest"], "build": certificate["buildSignerURI"]}
