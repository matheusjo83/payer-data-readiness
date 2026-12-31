"""Asks a verifier about the attestation of an artifact's build, on the artifact's bytes (ADR 0013).

For level P1 the attestation is of the build. For level P3 it is of the publication or of the release, and says who
published the file. policy.py calls it during an evaluation, so that "verified" is never only a word in a document. It
runs the GitHub CLI, which checks the signature, the certificate and the transparency log. The answer
is taken from the signed certificate and statement, not from what was asked for; policy.py compares it
with the expected identities. Any failure is an error in the answer, never a success.

The attestations are asked of GitHub, or read from FILE.sigstore.jsonl next to the artifact's FILE if
it is there. An OpenPGP signature is read from FILE.asc. The signature is checked in all cases, so those files need no trust."""

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# What each kind of attestation says. The verifier looks for one kind at a time: that of the build unless told otherwise.
STATEMENTS = {"https://slsa.dev/provenance/v1": "build", "https://slsa.dev/provenance/v0.2": "build",
              "https://docs.pypi.org/attestations/publish/v1": "publication",
              "https://in-toto.io/attestation/release/v0.1": "release", "https://in-toto.io/attestation/release/v0.2": "release"}
NOT_SHOWN = "not shown by the signature"
PREDICATES = {"publication": "https://docs.pypi.org/attestations/publish/v1"}
# OpenPGP's numbers for SHA-256, SHA-384 and SHA-512. gpgv takes weaker ones too.
STRONG = {"8", "9", "10"}
TIMEOUT = 120


def attestation(path: Path, expected: dict, tool: str = "gh") -> dict:
    """{statement, subject_sha256, issuer, repository, revision, build}, or {error}."""
    repository = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)", expected["repository"])
    if not repository:
        return {"error": "no verifier for this kind of repository"}
    if expected.get("statement") == "release":
        return release(path, repository[1], expected, tool)
    bundle = path.with_name(path.name + ".sigstore.jsonl").resolve()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    predicate = PREDICATES.get(expected.get("statement", "build"))
    found = ask([tool, "attestation", "verify", str(path.resolve()), "--repo", repository[1],
                 "--cert-oidc-issuer", expected["issuer"], "--format", "json",
                 *(["--predicate-type", predicate] if predicate else []),
                 *(["--bundle", str(bundle)] if bundle.is_file() else [])], digest, read)
    if isinstance(found, dict):
        return found
    found = [f for f in found if f["subject_sha256"] == digest]
    if not found:
        return {"error": "no attestation of this digest"}
    # Several may be valid: the kind asked for counts among others, and the expected one among those.
    return max(found, key=lambda f: (f["statement"] == expected.get("statement", "build"), sum(f[k] == expected[k] for k in expected if k in f)))


def ask(command: list[str], digest: str, reader) -> list[dict] | dict:
    """The verifier's answers as `reader` reads them, or {error}."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT, env=os.environ | {"GH_PROMPT_DISABLED": "1"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": type(exc).__name__}
    if done.returncode:
        return {"error": f"the verifier refused it (exit {done.returncode})"}
    try:
        answer = json.loads(done.stdout)
        return [reader(entry["verificationResult"], digest) for entry in (answer if isinstance(answer, list) else [answer])]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"error": f"the verifier's answer was not understood ({type(exc).__name__})"}


def release(path: Path, repository: str, expected: dict, tool: str) -> dict:
    """GitHub's own statement of what an immutable release has. GitHub signs it, for every repository with the same certificate, so
    the certificate says nothing of the repository: the signed statement does, by its package URL. It is a statement about
    files that were uploaded, whoever built them."""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    tag = expected["build"].removeprefix(f"pkg:github/{repository}@")
    if tag == expected["build"] or not re.fullmatch(r"[\w.+/-]+", tag) or tag.startswith("-"):
        return {"error": "the release expected is not one of the repository"}
    found = ask([tool, "release", "verify-asset", tag, str(path.resolve()), "--repo", repository, "--format", "json"], digest, read_release)
    if isinstance(found, dict):
        return found
    return next((f for f in found if f["subject_sha256"] == digest), {"error": "no attestation of this digest"})


def openpgp(path: Path, expected: dict, tool: str = "gpgv") -> dict:
    """For a file whose publisher signs it with OpenPGP, as Apache's projects do: FILE.asc, by the one key in trust.json.
    gpgv ends well also for a key that expired or was revoked and for a weak digest, so its status lines are read:
    one signature, good, with a strong digest. It says who signed and when, and nothing about the source or the build."""
    armored = path.with_name(path.name + ".asc").resolve()
    if not armored.is_file():
        return {"error": "no signature next to the file"}
    try:
        key = base64.b64decode(expected["public_key"], validate=True)
        with tempfile.TemporaryDirectory() as home:
            ring = Path(home) / "key.gpg"
            ring.write_bytes(key)
            done = subprocess.run([tool, "--homedir", home, "--keyring", str(ring), "--status-fd", "1", str(armored), str(path.resolve())],
                                  capture_output=True, text=True, errors="replace", timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        return {"error": type(exc).__name__}
    if done.returncode:
        return {"error": f"the verifier refused it (exit {done.returncode})"}
    lines = [line.split()[1:] for line in done.stdout.splitlines() if line.startswith("[GNUPG:] ")]
    said = [line[0] for line in lines]
    valid = [line for line in lines if line[0] == "VALIDSIG"]
    if said.count("NEWSIG") != 1 or said.count("GOODSIG") != 1 or len(valid) != 1 or len(valid[0]) != 11:
        return {"error": "not one good signature: " + (", ".join(s for s in said if s.endswith("SIG") and s != "VALIDSIG") or "none")}
    if valid[0][8] not in STRONG:
        return {"error": "signed with a weak digest"}
    return {"statement": "detached-signature", "subject_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "issuer": f"openpgp:{valid[0][10]}",
            "repository": NOT_SHOWN, "revision": f"signed at {datetime.fromtimestamp(int(valid[0][3]), timezone.utc):%Y-%m-%dT%H:%M:%SZ}",
            "build": NOT_SHOWN}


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


CLONE_THREAD = 0x10000
REFUSING = {"SCMP_ACT_ERRNO", "SCMP_ACT_KILL", "SCMP_ACT_KILL_THREAD", "SCMP_ACT_KILL_PROCESS", "SCMP_ACT_TRAP"}


def conditions(path: Path) -> list[str]:
    """The conditions that a configuration file enforces, by its content and not by its name. [] for anything not understood."""
    try:
        return ["no-new-threads"] if forbids_threads(json.loads(path.read_bytes())) else []
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def run_record(path: Path, launcher: Path) -> dict:
    """What the launcher of a context (local_sandbox/run.py) wrote of one run: each container it started, with what the container program
    itself said it applied. Read here in full, because a document could leave a container out. {error} for anything not understood, or
    written by another launcher than the one reviewed with this code. Whoever can write the record can invent it: it shows what ran to
    people who trust the machine it ran on, and not to others."""
    try:
        r = json.loads(path.read_bytes())
        if r["launcher_sha256"] != hashlib.sha256(launcher.read_bytes()).hexdigest():
            return {"error": "written by another launcher"}
        containers, tried, inside = r["containers"], r["tried"], r["tried"]["pipeline"]
        shut = (bool(inside["outside"]) and all(inside["outside"].values()) and inside["interfaces"] == ["lo"]
                and inside["credential_like"] == [] and containers[0]["network"] == "none")
        return {"context": r["context"], "finished_at": r["finished_at"], "configuration_sha256": r["profile_sha256"],
                # A run that stopped, or that did not try to create a thread in each kind of container, shows nothing.
                "complete": r["completed"] is True and all(tried[c["role"]]["a_thread"] for c in containers),
                "containers": [{"image_sha256": c["image_sha256"], "architecture": c["architecture"],
                                "conditions": ["no-new-threads"] if forbids_threads(c["seccomp"]) else [],
                                "isolated": (shut and c["network"] in ("none", "shared") and c["read_only"] is True
                                             and c["privileged"] is False and c["capabilities_dropped"] == ["ALL"])} for c in containers]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        return {"error": f"not understood ({type(exc).__name__})"}


def forbids_threads(profile: dict) -> bool:
    """Whether a container's syscall profile (Docker's format) leaves no way to create a thread, on x86-64 only. The kernel has two:
    clone, whose flags are its first argument there, and clone3, whose flags no profile can read. So everything has to be refused but
    what is named, clone3 not named, and clone only with the flag CLONE_THREAD compared with zero. Other architectures order the
    arguments in another way, or add the calls of 32 bits, so one more in the list is a no."""
    if profile["defaultAction"] not in REFUSING or profile.get("architectures"):
        return False
    if [(a["architecture"], a.get("subArchitectures") or []) for a in profile["archMap"]] != [("SCMP_ARCH_X86_64", [])]:
        return False
    for rule in profile["syscalls"]:
        # A rule that holds only with some capability or version is taken as one that holds.
        if rule["action"] in REFUSING:
            continue
        if "name" in rule or "clone3" in rule["names"]:
            return False
        if "clone" in rule["names"]:
            # One comparison and no other: the container runtime takes two of the same argument as alternatives, not as both.
            args = rule.get("args") or []
            a = args[0] if len(args) == 1 else {"index": None, "op": None}
            if not ((a["index"], a["op"]) == (0, "SCMP_CMP_MASKED_EQ") and a["value"] & CLONE_THREAD and not a.get("valueTwo", 0) & CLONE_THREAD):
                return False
    return True


def read(result: dict, digest: str) -> dict:
    certificate, statement = result["signature"]["certificate"], result["statement"]
    subjects = {s["digest"].get("sha256") for s in statement["subject"]}
    return {"statement": STATEMENTS.get(statement["predicateType"], "other"),
            "subject_sha256": digest if digest in subjects else None,
            "issuer": certificate["issuer"], "repository": certificate["sourceRepositoryURI"],
            "revision": certificate["sourceRepositoryDigest"], "build": certificate["buildSignerURI"]}


def read_release(result: dict, digest: str) -> dict:
    statement = result["statement"]
    package = statement["predicate"]["purl"]
    repository = re.fullmatch(r"pkg:github/([\w.-]+/[\w.-]+)@.+", package)[1]
    # One subject is the release itself, by its package URL and the digest of its tag. The others are its files.
    revision, = (s["digest"]["sha1"] for s in statement["subject"] if s.get("uri") == package)
    return {"statement": STATEMENTS.get(statement["predicateType"], "other"),
            "subject_sha256": digest if digest in {s["digest"].get("sha256") for s in statement["subject"]} else None,
            "issuer": result["signature"]["certificate"]["subjectAlternativeName"], "repository": f"https://github.com/{repository}",
            "revision": revision, "build": package}
