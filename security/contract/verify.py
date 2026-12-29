"""Asks a verifier about the attestation of an artifact's build, on the artifact's bytes (ADR 0013).

For level P1 the attestation is of the build. For level P3 it is of the publication or of the release, and says who
published the file. policy.py calls it during an evaluation, so that "verified" is never only a word in a document. It
runs the GitHub CLI, which checks the signature, the certificate and the transparency log. The answer
is taken from the signed certificate and statement, not from what was asked for; policy.py compares it
with the expected identities. Any failure is an error in the answer, never a success.

The attestations are asked of GitHub, or read from FILE.sigstore.jsonl next to the artifact's FILE if
it is there. The signature is checked in both cases, so that file needs no trust."""

import base64
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

# What each kind of attestation says. The verifier looks for one kind at a time: that of the build unless told otherwise.
STATEMENTS = {"https://slsa.dev/provenance/v1": "build", "https://slsa.dev/provenance/v0.2": "build",
              "https://docs.pypi.org/attestations/publish/v1": "publication", "https://in-toto.io/attestation/release/v0.1": "release"}
NOT_SHOWN = "not shown by the signature"
PREDICATES = {"publication": "https://docs.pypi.org/attestations/publish/v1", "release": "https://in-toto.io/attestation/release/v0.1"}
TIMEOUT = 120


def attestation(path: Path, expected: dict, tool: str = "gh") -> dict:
    """{statement, subject_sha256, issuer, repository, revision, build}, or {error}."""
    repository = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)", expected["repository"])
    if not repository:
        return {"error": "no verifier for this kind of repository"}
    bundle = path.with_name(path.name + ".sigstore.jsonl").resolve()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    predicate = PREDICATES.get(expected.get("statement", "build"))
    try:
        done = subprocess.run([tool, "attestation", "verify", str(path.resolve()), "--repo", repository[1],
                               "--cert-oidc-issuer", expected["issuer"], "--format", "json",
                               *(["--predicate-type", predicate] if predicate else []),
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
    # Several may be valid: the kind asked for counts among others, and the expected one among those.
    return max(found, key=lambda f: (f["statement"] == expected.get("statement", "build"), sum(f[k] == expected[k] for k in expected if k in f)))


def signature(path: Path, expected: dict) -> dict:
    """For a file that its publisher signs instead of attesting: a DuckDB extension. The last 256 bytes are an RSA signature of all
    the others, and the 256 before them say which extension, engine and platform it is, so the signature covers that too.
    The key is the one in trust.json. It says who signed, and nothing about the source: `repository` says so."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, utils
    except ImportError:
        return {"error": "no program here to verify a signature"}
    data = path.read_bytes()
    signed, piece = data[:-256], 1 << 20
    whole = hashlib.sha256(b"".join(hashlib.sha256(signed[i:i + piece]).digest() for i in range(0, len(signed), piece))).digest()
    try:
        key = serialization.load_der_public_key(base64.b64decode(expected["public_key"], validate=True))
        key.verify(data[-256:], whole, padding.PKCS1v15(), utils.Prehashed(hashes.SHA256()))
        fields = [data[-512 + at:-480 + at].rstrip(b"\0").decode("ascii") for at in range(0, 256, 32)]
    except (InvalidSignature, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"error": f"the signature does not verify ({type(exc).__name__})"}
    # The order in the file: from the last to the first.
    _, platform, engine, version = reversed(fields[4:8])
    public = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return {"statement": "signature", "subject_sha256": hashlib.sha256(data).hexdigest(), "issuer": f"sha256:{hashlib.sha256(public).hexdigest()}",
            "repository": NOT_SHOWN, "revision": version, "build": f"{engine} {platform}"}


def read(result: dict, digest: str) -> dict:
    certificate, statement = result["signature"]["certificate"], result["statement"]
    subjects = {s["digest"].get("sha256") for s in statement["subject"]}
    return {"statement": STATEMENTS.get(statement["predicateType"], "other"),
            "subject_sha256": digest if digest in subjects else None,
            "issuer": certificate["issuer"], "repository": certificate["sourceRepositoryURI"],
            "revision": certificate["sourceRepositoryDigest"], "build": certificate["buildSignerURI"]}
