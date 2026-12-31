"""The security contract's policy (ADR 0013), independent of any cloud provider.

Three separate steps, and none stands in for another:

  1. structure   the documents follow contract.schema.json. Says nothing about security.
  2. policy      each artifact is evaluated; the result says whether it is *eligible*.
  3. approval    a person approves one result; `check-approval` verifies that the approval names
                 that result and only eligible artifacts. This program never approves.

Everything fails closed: a missing or unreadable document, a failed or empty scan, an unknown
value or an unexpected error gives "not eligible" and a non-zero exit code.

The documents only state things. Two inputs are not theirs to state: what is expected of each artifact
(trust.json, reviewed with this code), and whether that holds, which this program finds out again on the
artifact's bytes (--artifacts). Without that, documents in order are "consistent as declared", never eligible.
The same bytes say what is inside (observe.py): an inventory that leaves something out of what they say is refused, however complete
it says it is. What they do not say stays unknown: the record of the content has to explain each file of machine code, Java or JavaScript.

An artifact has one of four levels of provenance:

  P1  its build is shown: an attestation of the build, signed by the expected identity
  P2  its source is shown: every file is in the source, or the project's own rebuild gives the same file
  P3  only its publisher is shown. Eligible with a person's approval of that one file, for one architecture and
      one context, under five conditions (p3_blocks) and for 90 days at the most
  P4  none of them. Never eligible: only for isolated experiments

No level releases a finding. A decision or an exception is for one file, architecture and context, and for 90 days at the most.
A critical vulnerability whose code is there is released only by a condition that every use enforces (condition_problem).
An evaluation is for one context (--context): nothing passes from one to another.

    python security/contract/policy.py run-controls DIR   run the negative controls, write DIR/controls.json
    python security/contract/policy.py evaluate DIR       run them again, read DIR/*.json and the SBOMs, write DIR/result.json
    python security/contract/policy.py check-approval DIR verify DIR/approval.json against DIR/result.json
"""

import argparse
import copy
import functools
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import jsonschema

import observe
import sources
import verify

HERE = Path(__file__).resolve().parent
VERSION = "3.4.0"
DOCUMENTS = ("inventory", "scans", "kev", "provenance", "decisions", "exceptions", "p3_approvals", "executions", "publications",
             "evidence", "content", "controls")
MAX_AGE = timedelta(hours=24)       # scanner database, KEV, the scan itself and the controls' run
VALIDITY = timedelta(days=90)       # the longest a decision or an exception lasts
P3_VALIDITY = timedelta(days=90)    # the longest an approval of level P3 lasts
P3_EVIDENCE_AGE = timedelta(days=30)    # how old its evidence may be when it is given: a new approval needs new evidence
RUN_AGE = timedelta(days=30)         # how old the run of a context may be that shows its isolation or a condition
WORSE = ("low", "medium", "high", "critical", "unknown")    # from the least to the worst
LAUNCHER = HERE.parents[1] / "local_sandbox/run.py"
RELEASES = {"component-absent", "version-not-affected", "not-applicable"}
# For a vulnerability known to be exploited, only that the affected code is not there.
RELEASES_EXPLOITED = {"component-absent", "version-not-affected"}
# These support a review. Alone they prove nothing.
WEAK_BASES = {"not-loaded-at-run-time", "scanner-silence"}
# The reasons that remain when the documents are in order and nobody verified the provenance.
DECLARED_ONLY = "provenance-declared-only"
NOT_OBSERVED = "content-not-observed"
# Of these kinds of package the URL has the package's own name and version. In the others the name may be a repository's.
NAMED_BY_URL = {"pypi", "cargo", "npm", "maven", "apk", "deb", "rpm"}
TRUST = HERE / "trust.json"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(document: dict) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode()


def policy_sha256() -> str:
    """Identifies the rules: this program, the schema and the controls."""
    files = ("policy.py", "observe.py", "marks.json", "sources.py", "verify.py", "contract.schema.json", "fixtures/base.json", "fixtures/controls.json")
    return sha256("".join(sha256((HERE / f).read_bytes()) for f in files).encode())


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def format_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def reason(code: str, detail: str) -> dict:
    return {"code": code, "detail": detail}


# --- 1. Structure -------------------------------------------------------------------------

@functools.cache
def validator(name: str) -> jsonschema.Draft202012Validator:
    schema = json.loads((HERE / "contract.schema.json").read_text())
    return jsonschema.Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": schema["$defs"]})


def structure_errors(name: str, document) -> list[str]:
    """Kept per content: the controls check the same unchanged documents dozens of times."""
    return list(errors_in(name, encode(document)))


@functools.lru_cache(maxsize=256)
def errors_in(name: str, data: bytes) -> tuple[str, ...]:
    return tuple(find_errors(name, json.loads(data)))


def find_errors(name: str, document) -> list[str]:
    errors = [f"{name}: {'/'.join(map(str, e.absolute_path)) or '(document)'}: {e.message[:200]}"
              for e in sorted(validator(name).iter_errors(document), key=lambda e: list(map(str, e.absolute_path)))]
    if errors:
        return errors

    def times(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key.endswith("_at"):
                    try:
                        parse_time(value)
                    except ValueError:
                        errors.append(f"{name}: {key}: not a date: {value}")
                else:
                    times(value)
        elif isinstance(node, list):
            for value in node:
                times(value)

    def repeated(what, values):
        errors.extend(f"{name}: {what} repeated: {v}" for v in sorted({v for v in values if values.count(v) > 1}))

    times(document)
    if name == "inventory":
        repeated("artifact", [a["sha256"] for a in document["artifacts"]])
        for a in document["artifacts"]:
            repeated(f"component of {a['name']}", [c["id"] for c in a["components"]])
            ids = {c["id"] for c in a["components"]}
            errors.extend(f"{name}: {c['id']}: parent is not another component of {a['name']}" for c in a["components"]
                          if "parent" in c and (c["parent"] not in ids or c["parent"] == c["id"]))
            if a["kind"] == "image" and a["architecture"] == "any":
                # An index names one image for each architecture. What was read, scanned and run is one of them.
                errors.append(f"{name}: {a['name']}: an image is for one architecture: the digest is that of its manifest, not of an index")
    elif name in ("scans", "provenance"):
        repeated("artifact", [r["artifact_sha256"] for r in document["scans" if name == "scans" else "records"]])
    elif name in ("decisions", "exceptions", "p3_approvals"):
        repeated("id", [r["id"] for r in document["approvals" if name == "p3_approvals" else name]])
    elif name == "publications":
        repeated("artifact", [r["artifact"] for r in document["records"]])
    elif name == "evidence":
        repeated("id", [r["id"] for r in document["records"]])
    elif name == "controls":
        repeated("id", [r["id"] for r in document["controls"]])
    elif name == "content":
        repeated("artifact", [r["artifact_sha256"] for r in document["records"]])
        for r in document["records"]:
            repeated("file", [f["path"] for f in r["files"]])
            repeated("name", [f"{n['name']} {n['version']}" for n in r["names"]])
    elif name == "trust":
        repeated("artifact", [" ".join(expectation_key(i)) for i in document["identities"]])
    return errors


# --- 2. Policy ----------------------------------------------------------------------------

def expectation_key(identity: dict) -> tuple[str, str, str]:
    return identity["artifact"], identity["version"], identity["architecture"]


def artifact_key(a: dict) -> tuple[str, str, str]:
    return a["name"], a["version"], a["architecture"]


def known_version(version: str | None) -> bool:
    """Whether it is a version of the library itself. That of what contains it (`in-engine-2.0`) is not, nor is a word for "I do not know"."""
    return version is not None and bool(re.search(r"\d", version)) and not re.match(r"(?i)(in|from|of|before|after|unknown|none|n/a)\b", version)


def stated_version(c: dict) -> str | None:
    """What a decision about a component names: its version, or the digest of its files if it is a copy that names none."""
    return c["version"] if c["version"] is not None else f"copy:{c['copy']['files_sha256']}" if "copy" in c else None


def identifier_problem(c: dict) -> str | None:
    """A question with another package's identifier gets an empty answer, which looks like no vulnerability."""
    if "purl" not in c:
        return None
    path = unquote(c["purl"].split("#")[0].split("?")[0])
    kind, _, rest = path.removeprefix("pkg:").partition("/")
    at = rest.rfind("@")
    name, version = (rest[:at], rest[at + 1:]) if at > 0 else (rest, None)
    if version != c["version"]:
        return f"the package URL is of version {version}"
    if kind in NAMED_BY_URL and observe.normal(c["name"].split("/")[-1].split(":")[-1]) != observe.normal(name.split("/")[-1]):
        return f"the package URL is of {name}"
    return None


def source_state(record: dict, artifact: dict, expected: dict, observed: dict | None) -> tuple[str, str]:
    """Level P2. No signature is needed: what counts is that the file corresponds to its source, found in this evaluation."""
    if record["integrity"] != "verified":
        return "inconclusive", "not verified: integrity"
    if expected["sha256"] != artifact["sha256"]:
        return "invalid", "another file than the one expected"
    if observed is None:
        return "declared", "not compared with its source in this evaluation"
    if "error" in observed:
        return "inconclusive", f"the comparison did not end: {observed['error']}"
    different = [k for k, v in {"subject_sha256": artifact["sha256"], "method": expected["method"], "source_sha256": expected["source_sha256"],
                                "recipe_sha256": expected["recipe_sha256"]}.items() if observed.get(k) != v]
    if different:
        return "invalid", "the comparison found another " + ", ".join(different)
    if observed.get("unexplained") != []:
        return "inconclusive", f"files not in the source and not explained: {len(observed.get('unexplained') or [])}"
    return "verified", "corresponds to its source, compared in this evaluation"


def provenance_state(record: dict | None, artifact: dict, expected: dict | None, observed: dict | None) -> tuple[str, str]:
    """verified, declared, absent, inconclusive or invalid.

    A digest that matches shows integrity, not who built the artifact: without a signature or an
    attestation the provenance is absent. A signature of the artifact, or an attestation of a
    publication or a release, shows who distributed it, not how it was built: it verifies the publisher,
    which is level P3 and not P1. The artifact's own signature is another thing: it may be absent, but one that
    is there has to verify.

    `expected` comes from the trusted file and `observed` from the verifier in this evaluation. What
    the record says never replaces either: alone it gives, at best, declared."""
    if record is None:
        return "absent", "no provenance record"
    attestation, source = record["attestation"], record["source"]
    checks = {"integrity": record["integrity"], "artifact signature": record["artifact_signature"],
              "attestation": attestation["status"], "attestation signature": attestation["signature"],
              "issuer": record["issuer"]["status"], "source": source["status"], "build": record["build"]["status"]}
    invalid = [name for name, status in checks.items() if status == "invalid"]
    if attestation["subject_sha256"] not in (None, artifact["sha256"]):
        invalid.append("attestation of another digest")
    if expected and expected["level"] != "P2":
        stated = {"issuer": record["issuer"]["observed"], "repository": source["observed_repository"],
                  "revision": source["observed_revision"], "build": record["build"]["observed"]}
        invalid += [f"another {part}" for part, value in stated.items() if value not in (None, expected[part])]
    if invalid:
        return "invalid", ", ".join(invalid)
    if expected and expected["level"] == "P2":
        return source_state(record, artifact, expected, observed)
    statement = expected["statement"] if expected and expected["level"] == "P3" else "build"
    if expected and expected["sha256"] != artifact["sha256"]:
        return "invalid", "another file than the one expected"
    if checks["artifact signature"] == checks["attestation"] == "absent":
        return "absent", "neither signature nor attestation"
    missing = [name for name, status in checks.items()
               if status != "verified" and (name, status) != ("artifact signature", "absent")]
    if attestation["statement"] != statement:
        missing.append(f"attestation of the {statement}")
    if attestation["subject_sha256"] is None:
        missing.append("subject of the attestation")
    if None in (record["issuer"]["observed"], source["observed_repository"], source["observed_revision"],
                record["build"]["observed"]):
        missing.append("an observed identity")
    if expected is None:
        missing.append("an expected identity in the trusted file")
    if missing:
        return "inconclusive", "not verified: " + ", ".join(missing)
    if observed is None:
        return "declared", "consistent, but only stated by the documents: no verification in this evaluation"
    if "error" in observed:
        return "inconclusive", f"the verifier did not confirm it: {observed['error']}"
    different = [part for part, value in {**{k: expected[k] for k in ("issuer", "repository", "revision", "build")},
                                          "statement": statement, "subject_sha256": artifact["sha256"]}.items()
                 if observed.get(part) != value]
    if different:
        return "invalid", "the verifier found another " + ", ".join(different)
    return "verified", ("integrity, signer, source and build verified in this evaluation" if statement == "build" else
                        "integrity and publisher verified in this evaluation, not the build")


class Evaluation:
    def __init__(self, documents: dict, sboms: dict[str, bytes], now: datetime, execution: str | None,
                 trust: dict, verification: dict[str, dict], conditions: dict[str, list[str]], runs: list[dict], observations: dict[str, dict], context: str):
        self.runs, self.observations = runs, observations
        self.d, self.sboms, self.now, self.execution, self.context = documents, sboms, now, execution, context
        self.expected = {expectation_key(i): i for i in trust["identities"]}
        self.verification, self.conditions = verification, conditions
        self.advisory_sources = {s["evidence"]: s for s in documents["scans"]["advisory_sources"]}
        self.evidence = {r["id"]: r for r in documents["evidence"]["records"]}
        self.exploited = set(documents["kev"]["vulnerabilities"])

    def age_problem(self, what: str, value: str) -> str | None:
        age = self.now - parse_time(value)
        if age < timedelta(0):
            return f"{what} is dated in the future ({value})"
        if age > MAX_AGE:
            return f"{what} is older than {MAX_AGE.total_seconds() / 3600:.0f} hours ({value})"
        return None

    def evidence_problem(self, ids: list[str]) -> str | None:
        for i in ids:
            if i not in self.evidence:
                return f"evidence {i} does not exist"
            if not self.evidence[i]["sanitized"]:
                return f"evidence {i} is not sanitized"
        return None

    def statement_problem(self, statement: dict, start: str) -> str | None:
        """Why a decision or an exception does not count, if it does not."""
        if parse_time(statement["expires_at"]) <= self.now:
            return "expired"
        if parse_time(statement[start]) > self.now:
            return "dated in the future"
        return self.evidence_problem(statement["evidence"])

    def bound_problem(self, s: dict, a: dict, start: str) -> str | None:
        """A decision or an exception counts for one context and one architecture, for a limited time, and, if it says so, only
        while nothing newer is published. Nothing extends it: another file, context or date needs another one."""
        if problem := self.statement_problem(s, start):
            return problem
        if parse_time(s["expires_at"]) - parse_time(s[start]) > VALIDITY:
            return f"given for more than {VALIDITY.days} days"
        if s["context"] != self.context:
            return "for another context"
        if s["architecture"] != a["architecture"]:
            return "for another architecture"
        if latest := s.get("while_latest"):
            published = next((r for r in self.d["publications"]["records"] if r["artifact"] == latest["artifact"]), None)
            if published is None:
                return "nobody looked for a newer version"
            if problem := self.age_problem("the look for a newer version", published["checked_at"]) or self.evidence_problem(published["evidence"]):
                return problem
            if published["latest_version"] != latest["version"]:
                return f"{latest['artifact']} {published['latest_version']} was published"
        return None

    def runs_problem(self) -> str | None:
        """Why the runs of this context, read in this evaluation, show nothing, if they do not. One that cannot be read may be of any."""
        if any("error" in r for r in self.runs):
            return "the record of a run was not accepted: " + next(r["error"] for r in self.runs if "error" in r)
        if not self.seen():
            return "no run of this context was read in this evaluation"
        for r in self.seen():
            if not r["complete"]:
                return "a run did not end well, or did not try what has to be refused"
            if not timedelta(0) <= self.now - parse_time(r["finished_at"]) <= RUN_AGE:
                return f"a run is older than {RUN_AGE.days} days, or dated in the future"
        return None

    def seen(self) -> list[dict]:
        return [r for r in self.runs if r["context"] == self.context]

    def isolation_problem(self) -> str | None:
        """The same, and why a container was not isolated, if one was not. Not what the documents say of it."""
        return self.runs_problem() or (None if all(c["isolated"] for r in self.seen() for c in r["containers"]) else
                                       "a container that ran in this context was not isolated")

    def condition_problem(self, s: dict, a: dict) -> str | None:
        """Why the condition a decision rests on is not shown, if it is not: it has to hold in every use of the artifact recorded in
        this context, by the images it names and no other, with a configuration whose content was read in this evaluation. And in every
        container that ran in the context, whatever the documents say of it: a use they leave out does not go unseen."""
        condition = s["condition"]
        runs = [r for r in self.d["executions"]["records"] if r["artifact_sha256"] == a["sha256"] and r["context"] == self.context]
        for r in runs:
            if problem := self.evidence_problem(r["evidence"]):
                return problem
            use = r.get("use")
            if use is None:
                return "a run does not say which image it was"
            if use["image_sha256"] not in condition["images"]:
                return "another image uses it in this context"
            if use["architecture"] != s["architecture"]:
                return "a run was on another architecture"
            if use["configuration_sha256"] != condition["configuration_sha256"]:
                return "a run had another configuration"
        if set(condition["images"]) - {r["use"]["image_sha256"] for r in runs}:
            return "an image it names has no run recorded in this context"
        if condition["name"] not in self.conditions.get(condition["configuration_sha256"], []):
            return f"no configuration with that digest was found to enforce {condition['name']} in this evaluation"
        if problem := self.runs_problem():
            return problem
        containers = [(r, c) for r in self.seen() for c in r["containers"]]
        for r, c in containers:
            if c["image_sha256"] not in condition["images"]:
                return "a container of another image ran in this context"
            if c["architecture"] != s["architecture"]:
                return "a container ran on another architecture"
            if r["configuration_sha256"] != condition["configuration_sha256"] or condition["name"] not in c["conditions"]:
                return f"a container ran without {condition['name']}"
        if set(condition["images"]) - {c["image_sha256"] for _, c in containers}:
            return "an image it names was not seen to run"
        return None

    def shared_blocks(self) -> list[dict]:
        """What stops every artifact: the KEV catalog and the negative controls."""
        out = []
        if problem := self.age_problem("the KEV catalog", self.d["kev"]["retrieved_at"]):
            out.append(reason("kev-not-current", problem))
        controls = self.d["controls"]
        if controls["policy_sha256"] != policy_sha256():
            out.append(reason("controls-not-run", "the negative controls ran with other rules"))
        elif problem := self.age_problem("the negative controls' run", controls["executed_at"]):
            out.append(reason("controls-not-run", problem))
        ran = {c["id"]: c["outcome"] for c in controls["controls"]}
        for control in registered_controls():
            if ran.get(control["id"]) != "detected":
                out.append(reason("controls-not-run", f"{control['id']}: {ran.get(control['id'], 'not executed')}"))
        return out

    def inventory_blocks(self, a: dict) -> list[dict]:
        out = []
        if a["completeness"] != "complete" or a["gaps"]:
            out.append(reason("inventory-incomplete", f"{a['completeness']}; open gaps: {len(a['gaps'])}"))
        for c in a["components"]:
            if problem := self.evidence_problem(c["evidence"] + c.get("other_check", [])):
                out.append(reason("evidence-unusable", f"{c['id']}: {problem}"))
            if c["presence"] == "absent":
                bases = {self.evidence[i]["basis"] for i in c["evidence"] if i in self.evidence}
                if not bases - WEAK_BASES:
                    out.append(reason("component-inconclusive", f"{c['id']}: absence not shown"))
                continue
            if c["presence"] == "inconclusive" or (c["version"] is None and "copy" not in c) or c["confidence"] == "low":
                out.append(reason("component-inconclusive", f"{c['id']}: presence, version or confidence"))
            if c["version"] is not None and not known_version(c["version"]):
                out.append(reason("version-not-known", f"{c['id']}: {c['version']} is not a version of it"))
            if "copy" in c:
                if c["version"] is not None or c["coverage"] in ("covered", "cpe-only"):
                    out.append(reason("version-not-known", f"{c['id']}: a copy without a version of its own, which no scanner can compare"))
                if problem := self.shown_problem(c["copy"]["evidence"]):
                    out.append(reason("version-not-known", f"{c['id']}: {problem}"))
            if problem := identifier_problem(c):
                out.append(reason("identifier-of-another", f"{c['id']}: {problem}"))
            for i in c.get("other_check", []):
                source = self.advisory_sources.get(i)
                problem = (self.age_problem("the advisories", source["retrieved_at"]) if source
                           else f"{i} is not a source of advisories")
                if problem:
                    out.append(reason("other-check-not-current", f"{c['id']}: {problem}"))
                elif c["id"] not in source["components"]:
                    out.append(reason("other-check-of-another", f"{c['id']}: {i} was not asked about it, or not by a name it knows"))
            if c["coverage"] == "inconclusive" or (c["coverage"] == "not-covered" and not c.get("other_check")):
                out.append(reason("component-not-covered", f"{c['id']}: no scanner coverage and no other check"))
        return out

    def shown_problem(self, ids: list[str]) -> str | None:
        """Why this evidence shows nothing by itself, if it does not."""
        return self.evidence_problem(ids) or (None if {self.evidence[i]["basis"] for i in ids} - WEAK_BASES else "its evidence alone does not show it")

    def content_blocks(self, a: dict) -> list[dict]:
        """The inventory against what the file itself says, read in this evaluation (observe.py). That an inventory is called complete
        is somebody's word. Here each name that the file has is in it, each file that no program can list is explained, and each
        component is tied to something that is there; all of it by a record made for this file, this inventory and this observation."""
        seen = self.observations.get(a["sha256"])
        if seen is None:
            return [reason(NOT_OBSERVED, "nobody read the file in this evaluation")]
        if "error" in seen:
            return [reason("content-not-readable", seen["error"])]
        record = next((r for r in self.d["content"]["records"] if r["artifact_sha256"] == a["sha256"]), None)
        if record is None:
            return [reason("content-not-reconciled", "no record compares this file with the inventory")]
        out = []
        for what, value in (("inventory", a), ("observation", seen)):
            if record[f"{what}_sha256"] != sha256(encode(value)):
                out.append(reason("content-of-another", f"the record is for another {what}"))
        if seen["subject_sha256"] != a["sha256"]:
            out.append(reason("content-of-another", "the observation is of another file"))
        present = {c["id"]: c for c in a["components"] if c["presence"] != "absent"}
        absent, tied = {c["id"] for c in a["components"]} - present.keys(), set()

        def explained(e: dict | None, what: str) -> bool:
            """An explanation counts if it is there, its evidence shows something and its components are in the inventory."""
            problem = ("nobody explains it" if e is None else self.shown_problem(e["evidence"]) or
                       next((f"{i} is not in the inventory" for i in e["components"] if i not in present and i not in absent), None))
            if problem:
                out.append(reason("content-not-explained", f"{what}: {problem}"))
                return False
            for i in absent & set(e["components"]):
                out.append(reason("absent-but-seen", f"{i}: {what}"))
            tied.update(e["components"])
            return True

        files = {(f["path"], f["sha256"]): f for f in record["files"]}
        for f in seen["files"]:
            explained(files.get((f["path"], f["sha256"])), f"{f['path']} ({f['kind']})")
        names = {(observe.normal(n["name"]), n["version"]): n for n in record["names"]}
        for name, version in sorted({(observe.normal(n["name"]), n["version"]) for n in seen["names"]}, key=str):
            what = f"{name} {version or ''}".strip()
            if exact := names.get((name, version)):
                explained(exact, what)
                continue
            owners = {i for i, c in present.items() if observe.normal(c["name"]) == name}
            if gone := {c["id"] for c in a["components"] if c["id"] in absent and observe.normal(c["name"]) == name}:
                if not owners:
                    out.append(reason("absent-but-seen", f"{min(gone)}: {what}"))
                    continue
            if not owners:
                out.append(reason("not-in-the-inventory", f"{what} is in the file"))
                continue
            same = {i for i in owners if version is None or present[i]["version"] == version}
            if not same:
                out.append(reason("another-version", f"{what} is in the file, and the inventory has {', '.join(sorted(str(present[i]['version']) for i in owners))}"))
            tied |= same
        out += [reason("component-not-seen", f"{i}: nothing in the file is tied to it") for i in sorted(present.keys() - tied)]
        return out

    def answer_blocks(self, a: dict, scan: dict | None) -> list[dict]:
        """Every answer of a source of advisories about a component is a finding, or is set aside with a reason that is shown."""
        ids = {c["id"] for c in a["components"] if c["presence"] != "absent"}
        found = {(f["component"], v) for f in scan["findings"] for v in (f["vulnerability"], *f["aliases"])} if scan else set()
        out = []
        for source in self.advisory_sources.values():
            aside = {(s["component"], s["vulnerability"]): s for s in source["set_aside"]}
            for answer in source["answers"]:
                key = answer["component"], answer["vulnerability"]
                if key[0] not in ids or key in found:
                    continue
                problem = self.shown_problem(aside[key]["evidence"]) if key in aside else "neither a finding nor set aside"
                if problem:
                    out.append(reason("advisory-left-out", f"{key[1]} in {key[0]}: {problem}"))
        return out

    def sbom_blocks(self, a: dict) -> list[dict]:
        sbom = a["sbom"]
        data = self.sboms.get(sbom["path"]) if sbom else None
        if data is None:
            return [reason("sbom-unusable", "the file is missing")]
        if sha256(data) != sbom["sha256"]:
            return [reason("sbom-unusable", "the file does not have the declared digest")]
        try:
            content = json.loads(data)
            subject = {h["content"] for h in content["metadata"]["component"]["hashes"] if h["alg"] == "SHA-256"}
            # Counted, not a set: two copies of a library are two components.
            listed = Counter((c["name"], c.get("version"), c.get("purl")) for c in content["components"])
            is_cyclonedx = content["bomFormat"] == "CycloneDX"
        except (ValueError, KeyError, TypeError) as exc:
            return [reason("sbom-unusable", f"not readable: {type(exc).__name__}")]
        out = []
        if not is_cyclonedx or subject != {a["sha256"]} or sbom["subject_sha256"] != a["sha256"]:
            out.append(reason("sbom-of-another-artifact", "the SBOM does not name this artifact's digest"))
        inventoried = Counter((c["name"], c["version"], c.get("purl")) for c in a["components"] if c["presence"] != "absent")
        for name, version, purl in sorted((listed - inventoried) + (inventoried - listed), key=str):
            out.append(reason("sbom-and-inventory-differ", f"{name} {version} ({purl}) is in only one of them"))
        return out

    def scan_blocks(self, a: dict, scan: dict | None) -> list[dict]:
        if scan is None:
            return [reason("scan-missing", "no scan of this digest")]
        out = []
        if scan["outcome"] != "completed":
            out.append(reason("scan-failed", scan["scanner"]["name"]))
        if scan["components_identified"] is None:
            out.append(reason("scan-identification-unknown", "nothing says which components the scanner looked at"))
        elif scan["components_identified"] == 0:
            out.append(reason("scan-empty", "the scanner identified no component: this is not zero findings"))
        covered = sum(c["coverage"] in ("covered", "cpe-only") and c["presence"] == "present" for c in a["components"])
        if 0 < (scan["components_identified"] or 0) < covered:
            out.append(reason("scan-partial", f"{scan['components_identified']} identified, {covered} declared covered"))
        for c in a["components"]:
            if c["presence"] == "present" and c["coverage"] in ("covered", "cpe-only") and c["id"] not in scan["components_with_data"]:
                out.append(reason("coverage-without-data", f"{c['id']}: the scanner's database has nothing about it to compare with"))
        if a["sbom"] and scan["sbom_sha256"] != a["sbom"]["sha256"]:
            out.append(reason("scan-of-another-sbom", "the scan read another SBOM"))
        for what, value in (("the scanner's database", scan["database"]["built_at"]), ("the scan", scan["finished_at"])):
            if problem := self.age_problem(what, value):
                out.append(reason("scan-not-current", problem))
        if problem := self.evidence_problem(scan["database"]["update_evidence"]):
            out.append(reason("evidence-unusable", f"database update: {problem}"))
        return out

    @staticmethod
    def classification_problem(s: dict, f: dict) -> str | None:
        """Someone decided about a severity. If it is worse today, nobody decided about this one."""
        return f"given for {s['severity']}, and it is {f['severity']} now" if WORSE.index(f["severity"]) > WORSE.index(s["severity"]) else None

    def finding(self, a: dict, f: dict, notes: list) -> tuple[dict, dict | None]:
        """One finding's line in the result and, if it blocks, the reason."""
        names = {f["vulnerability"], *f["aliases"]}
        exploited = bool(names & self.exploited)
        component = next((c for c in a["components"] if c["id"] == f["component"]), None)
        line = {"vulnerability": f["vulnerability"], "component": f["component"], "severity": f["severity"],
                "known_exploited": exploited, "applicability": "assumed-applicable", "verdict": "blocks", "basis": None}
        what = f"{f['vulnerability']} in {f['component']}"
        if component is None:
            return line, reason("finding-outside-inventory", what)

        def about(statements):
            return [s for s in statements if s["vulnerability"] in names and s["component"] == component["id"]
                    and s["component_version"] == stated_version(component) and s["artifact_sha256"] == a["sha256"]]

        for s in about(self.d["decisions"]["decisions"]):
            problem = self.bound_problem(s, a, "decided_at") or self.classification_problem(s, f)
            bases = {self.evidence[i]["basis"] for i in s["evidence"] if i in self.evidence}
            if not problem and not bases - WEAK_BASES:
                problem = "its evidence alone does not show it (not loaded, or the scanner said nothing)"
            if not problem and s["classification"] not in (RELEASES_EXPLOITED if exploited else RELEASES):
                problem = f"{s['classification']} does not release this vulnerability"
            if not problem and s["classification"] == "not-applicable" and f["severity"] in ("critical", "unknown") and "condition" not in s:
                # The affected code is there. Only something that is enforced, and is found to be, takes its place.
                problem = "it names no condition that is enforced"
            if not problem and "condition" in s:
                problem = self.condition_problem(s, a)
            if problem:
                notes.append(reason("decision-not-used", f"{s['id']}: {problem}"))
            else:
                return line | {"applicability": "shown-not-applicable", "verdict": "released", "basis": s["id"]}, None
        exception = None
        for s in about(self.d["exceptions"]["exceptions"]):
            problem = self.bound_problem(s, a, "approved_at")
            if not problem and s["premise"] == "isolated":
                problem = self.isolation_problem()
            if not problem and (exploited or f["severity"] != "high"):
                problem = "exceptions exist only for High vulnerabilities not known to be exploited"
            problem = problem or self.classification_problem(s, f)
            if not problem and self.execution not in s["scope"]:
                problem = "another execution"
            if problem:
                notes.append(reason("exception-not-used", f"{s['id']}: {problem}"))
            else:
                exception = s["id"]
        if exploited:
            return line, reason("known-exploited", what)
        if f["severity"] == "critical":
            return line, reason("critical", what)
        if f["severity"] == "unknown":
            return line, reason("unknown-severity", what)
        if f["severity"] == "high":
            if exception:
                return line | {"verdict": "excepted", "basis": exception}, None
            return line, reason("high-not-reviewed", what)
        return line | {"verdict": "recorded"}, None

    def p3_problem(self, a: dict, identity: dict, p: dict) -> str | None:
        """Why an approval of level P3 does not count, if it does not. It names this file, architecture and context already."""
        evidence = [*p["isolation_evidence"], *p["comparison"]["evidence"]]
        if problem := self.statement_problem(p | {"evidence": evidence}, "accepted_at"):
            return problem
        accepted = parse_time(p["accepted_at"])
        if parse_time(p["expires_at"]) - accepted > P3_VALIDITY:
            return f"given for more than {P3_VALIDITY.days} days"
        if any(p["identity"][k] != identity[k] for k in ("issuer", "repository", "statement")):
            return "it names another publisher"
        if p["inventory_sha256"] != sha256(encode(a)):
            return "the inventory is not the one it was given for"
        if any(not timedelta(0) <= accepted - parse_time(self.evidence[i]["collected_at"]) <= P3_EVIDENCE_AGE for i in evidence):
            return "its evidence was not collected for it: older than 30 days, or later than the approval"
        if not {self.evidence[i]["basis"] for i in p["comparison"]["evidence"]} - WEAK_BASES:
            return "nothing shows the comparison"
        # Without `computes`, taken as one that does.
        if a.get("computes", True) and p["comparison"]["method"] != "table-by-table":
            return "what computes or generates data is compared table by table"
        return None

    def p3_blocks(self, a: dict, identity: dict) -> list[dict]:
        """The five conditions of level P3. The first, the identity, is provenance_state's, and the second, that everything inside
        is known, inventory_blocks'. Here: the approval of a person, bound to file, architecture and context, with the
        comparison; that nothing newer was published; and that every run in this context was isolated."""
        out = []
        same = [p for p in self.d["p3_approvals"]["approvals"] if p["artifact_sha256"] == a["sha256"]]
        mine = [p for p in same if (p["artifact"], p["version"], p["architecture"]) == artifact_key(a) and p["context"] == self.context]
        problems = [(p, self.p3_problem(a, identity, p)) for p in mine]
        if not mine:
            out.append(reason("p3-not-approved", "approved for another architecture or context only" if same else "nobody approved it"))
        elif all(problem for _, problem in problems):
            out += [reason("p3-expired" if problem == "expired" else "p3-approval-not-valid", f"{p['id']}: {problem}") for p, problem in problems]
        published = next((r for r in self.d["publications"]["records"] if r["artifact"] == a["name"]), None)
        problem = ("nobody looked for a newer version" if published is None else
                   self.age_problem("the look for a newer version", published["checked_at"]) or self.evidence_problem(published["evidence"]))
        if problem:
            out.append(reason("p3-next-version-not-known", problem))
        elif published["latest_version"] != a["version"]:
            out.append(reason("p3-superseded", f"{published['latest_version']} was published"))
        runs = [r for r in self.d["executions"]["records"] if r["artifact_sha256"] == a["sha256"] and r["context"] == self.context]
        if not runs:
            out.append(reason("p3-isolation-not-shown", f"no run is recorded in {self.context}"))
        for r in runs:
            found = (r["network"], r["credentials"], r["write_access"])
            if found != ("none", "none", "task-only"):
                out.append(reason("p3-not-isolated", "a run had network {}, credentials {}, write access {}".format(*found)))
            elif problem := self.evidence_problem(r["evidence"]):
                out.append(reason("p3-isolation-not-shown", problem))
        if problem := self.isolation_problem():
            out.append(reason("p3-isolation-not-shown", problem))
        return out

    def artifact(self, a: dict) -> dict:
        scan = next((s for s in self.d["scans"]["scans"] if s["artifact_sha256"] == a["sha256"]), None)
        record = next((r for r in self.d["provenance"]["records"] if r["artifact_sha256"] == a["sha256"]), None)
        blocking = self.inventory_blocks(a) + self.content_blocks(a) + self.sbom_blocks(a) + self.scan_blocks(a, scan) + self.answer_blocks(a, scan)
        notes, findings = [], []
        for f in scan["findings"] if scan else []:
            line, block = self.finding(a, f, notes)
            findings.append(line)
            if block:
                blocking.append(block)
        expected = self.expected.get(artifact_key(a))
        state, detail = provenance_state(record, a, expected, self.verification.get(a["sha256"]))
        if state == "declared":
            blocking.append(reason(DECLARED_ONLY, detail))
        elif state != "verified":
            blocking.append(reason(f"provenance-{state}", detail))
        if record and (problem := self.evidence_problem(record["evidence"])):
            blocking.append(reason("evidence-unusable", f"provenance: {problem}"))
        if expected and expected["level"] == "P3":
            blocking += self.p3_blocks(a, expected)
        return {"name": a["name"], "sha256": a["sha256"], "architecture": a["architecture"], "role": a["role"], "eligible": not blocking,
                "level": expected["level"] if state == "verified" else "P4",
                "consistent_as_declared": all(b["code"] in (DECLARED_ONLY, NOT_OBSERVED) for b in blocking),
                "provenance": state, "blocking": blocking, "findings": findings, "notes": notes}


def evaluate(documents: dict, sboms: dict[str, bytes], now: datetime, execution: str | None = None, *,
             trust: dict, verification: dict[str, dict], conditions: dict[str, list[str]], runs: list[dict], observations: dict[str, dict], context: str) -> dict:
    """The consolidated result. `documents` maps each name of DOCUMENTS to its content; a missing
    one is an error of structure. `trust` is the reviewed file of expected identities, and
    `verification` what the verifier reported in this run, by digest: neither comes from the
    documents, and an artifact without its verification is not eligible. `conditions` is what was found in the
    content of each configuration file, by digest, in this run too, and `runs` what was read in the records of the contexts' runs.
    `observations` is what the artifacts' own bytes say they have inside, by digest, read in this run as well."""
    result = {"contract_version": VERSION, "policy_sha256": policy_sha256(), "trust_sha256": sha256(encode(trust)),
              "context": context, "evaluated_at": format_time(now),
              "inputs": {n: sha256(encode(d)) for n, d in documents.items() if n in DOCUMENTS and d is not None},
              "structure": {"valid": False, "errors": []}, "artifacts": [], "blocking": [],
              "consistent_as_declared": False, "baseline_eligible": False, "solution_eligible": False}
    errors = [e for n in DOCUMENTS for e in
              (structure_errors(n, documents[n]) if documents.get(n) is not None else [f"{n}: missing or unreadable"])]
    errors += structure_errors("trust", trust)
    if errors:
        result["structure"]["errors"] = errors
        result["blocking"] = [reason("structure-invalid", f"{len(errors)} errors")]
        return result
    result["structure"]["valid"] = True
    evaluation = Evaluation(documents, sboms, now, execution, trust, verification, conditions, runs, observations, context)
    shared = evaluation.shared_blocks()
    inventory = documents["inventory"]["artifacts"]
    artifacts = result["artifacts"] = [evaluation.artifact(a) for a in inventory]
    known = {a["sha256"] for a in inventory}
    if any(s["artifact_sha256"] not in known for s in documents["scans"]["scans"]):
        shared.append(reason("scan-outside-inventory", "a scanned artifact is not in the inventory"))
    if any(r["artifact_sha256"] not in known for r in documents["content"]["records"]):
        shared.append(reason("content-outside-inventory", "the content of a file that is not in the inventory"))
    if not any(a["role"] == "required" for a in artifacts):
        shared.append(reason("nothing-required", "the inventory has no required artifact"))

    def refused(flag: str) -> list[dict]:
        """The artifacts that stop the baseline, by one of the two readings."""
        out = []
        for given, a in zip(inventory, artifacts):
            if a[flag]:
                continue
            if a["role"] == "required":
                out.append(reason("required-not-eligible", a["name"]))
            elif a["role"] == "candidate":
                problem = (evaluation.evidence_problem(given["isolation"]["evidence"]) if "isolation" in given
                           else "not shown to be isolated and left out")
                if problem:
                    out.append(reason("candidate-not-eligible", f"{a['name']}: {problem}"))
            elif a["role"] == "experiment":
                problem = (evaluation.evidence_problem(given["isolation"]["evidence"]) if "isolation" in given
                           else "not shown to be isolated and left out")
                if problem:
                    out.append(reason("experiment-not-isolated", f"{a['name']}: {problem}"))
        return out

    result["consistent_as_declared"] = not shared and not refused("consistent_as_declared")
    shared += refused("eligible")
    # Never eligible, whatever the findings: what is not evaluated yet, what is only for experiments, and what is left out.
    for given, a in zip(inventory, artifacts):
        never = {"pending": reason("evaluation-pending", "registered, not evaluated for approval"),
                 "experiment": reason("experiment-only", "for isolated experiments, not for the baseline nor to be distributed")}.get(a["role"])
        if a["role"] == "candidate" and "isolation" in given:
            never = reason("left-out", "isolated and left out of the baseline")
        if never:
            a["eligible"] = a["consistent_as_declared"] = False
            a["blocking"].append(never)
    result["blocking"] = shared
    result["baseline_eligible"] = not shared
    result["solution_eligible"] = not shared and all(a["eligible"] for a in artifacts)
    return result


# --- Negative controls --------------------------------------------------------------------

def registered_controls() -> list[dict]:
    return json.loads((HERE / "fixtures/controls.json").read_text())["controls"]


def base_outside() -> dict:
    """What the clean case has outside its documents: the expected identities, the verifier's answers, what the
    configurations enforce and the context."""
    base = json.loads((HERE / "fixtures/base.json").read_text())
    return {k: base[k] for k in ("trust", "verification", "conditions", "runs", "observations", "context")}


def base_case(sbom_changes: list[dict] = ()) -> tuple[dict, dict[str, bytes], datetime, str]:
    """The fixtures' clean case, all synthetic, with its digests filled in. `sbom_changes` alter
    the content of the SBOMs before that. An approval of level P3 gets the digest of the inventory as it is here:
    a control that changes the inventory afterwards has another one."""
    base = json.loads((HERE / "fixtures/base.json").read_text())
    apply_changes(base["sboms"], sbom_changes)
    documents, now = base["documents"], parse_time(base["now"])
    sboms = {name: encode(content) for name, content in base["sboms"].items()}
    for a in documents["inventory"]["artifacts"]:
        if a["sbom"] is None:
            continue
        a["sbom"]["sha256"] = sha256(sboms[a["sbom"]["path"]])
        for s in documents["scans"]["scans"]:
            if s["artifact_sha256"] == a["sha256"]:
                s["sbom_sha256"] = a["sbom"]["sha256"]
    for approval in documents["p3_approvals"]["approvals"]:
        approval["inventory_sha256"] = sha256(encode(next(a for a in documents["inventory"]["artifacts"]
                                                          if a["sha256"] == approval["artifact_sha256"])))
    bind_content(documents, base["observations"])
    documents["controls"] = {"contract_version": VERSION, "policy_sha256": policy_sha256(),
                             "executed_at": base["now"],
                             "controls": [{"id": c["id"], "outcome": "detected"} for c in registered_controls()]}
    return documents, sboms, now, base["execution"]


def bind_content(documents: dict, observations: dict[str, dict]) -> None:
    """Each record of the content is for the inventory and the observation as they are here. A control that changes one of them
    afterwards has another."""
    for r in documents["content"]["records"]:
        r["inventory_sha256"] = sha256(encode(next(a for a in documents["inventory"]["artifacts"] if a["sha256"] == r["artifact_sha256"])))
        r["observation_sha256"] = sha256(encode(observations[r["artifact_sha256"]]))


def apply_changes(root: dict, changes: list[dict]) -> None:
    """Set, append to or remove the value at each path (a list of keys and indexes)."""
    for change in changes:
        *parents, last = change["path"]
        node = root
        for key in parents:
            node = node[key]
        if "append" in change:
            node[last].append(copy.deepcopy(change["append"]))
        elif change.get("remove"):
            del node[last]
        else:
            node[last] = copy.deepcopy(change["set"])


def reason_codes(result: dict) -> set[str]:
    """Without the artifacts that are refused in the clean case too, which would show nothing."""
    return ({r["code"] for r in result["blocking"]}
            | {r["code"] for a in result["artifacts"] if a["role"] not in ("pending", "experiment") for r in a["blocking"]})


def run_control(control: dict) -> str:
    """detected only if the baseline is refused for the reason the control states."""
    documents, sboms, now, execution = base_case(control.get("sbom_changes", []))
    root = {"documents": documents, "sboms": sboms, **base_outside()}
    apply_changes(root, control["changes"])
    result = evaluate(now=now, execution=execution, **root)
    return "detected" if not result["baseline_eligible"] and control["expect"] in reason_codes(result) else "missed"


def run_controls(now: datetime) -> dict:
    documents, sboms, base_now, execution = base_case()
    clean = evaluate(documents, sboms, base_now, execution, **base_outside())["baseline_eligible"]
    outcomes = []
    for control in registered_controls():
        try:
            # If the clean case is refused, a refusal shows nothing.
            outcome = run_control(control) if clean else "error"
        except Exception:
            outcome = "error"
        outcomes.append({"id": control["id"], "outcome": outcome})
    return {"contract_version": VERSION, "policy_sha256": policy_sha256(), "executed_at": format_time(now),
            "controls": outcomes}


# --- 3. Approval --------------------------------------------------------------------------

def approval_errors(approval: dict | None, result_bytes: bytes, now: datetime, trust: dict, context: str) -> list[str]:
    if approval is None:
        return ["approval: missing or unreadable"]
    try:
        result = json.loads(result_bytes)
    except ValueError:
        return ["result: unreadable"]
    errors = structure_errors("approval", approval) + structure_errors("result", result)
    if errors:
        return errors
    if approval["result_sha256"] != sha256(result_bytes):
        errors.append("approval: of another result")
    if result["policy_sha256"] != policy_sha256():
        errors.append("result: evaluated with other rules")
    if result["trust_sha256"] != sha256(encode(trust)):
        errors.append("result: evaluated with other expected identities")
    if not approval["context"] == result["context"] == context:
        errors.append("approval: for another context")
    if not result["baseline_eligible"]:
        errors.append("result: the baseline is not eligible")
    evaluated, approved = parse_time(result["evaluated_at"]), parse_time(approval["approved_at"])
    if not evaluated <= approved <= now or approved - evaluated > MAX_AGE:
        errors.append("approval: not within 24 hours after the evaluation")
    eligible = {a["sha256"] for a in result["artifacts"] if a["eligible"]}
    required = {a["sha256"] for a in result["artifacts"] if a["role"] == "required"}
    if set(approval["artifacts"]) - eligible:
        errors.append("approval: names an artifact that is not eligible")
    if required - set(approval["artifacts"]):
        errors.append("approval: leaves a required artifact out")
    return errors


# --- Command line -------------------------------------------------------------------------

def read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def by_digest(directory: Path | None) -> dict[str, Path]:
    return {sha256(p.read_bytes()): p for p in sorted(directory.iterdir()) if p.is_file()} if directory else {}


def verify_artifacts(directory: Path | None, documents: dict, trust: dict, tool: str, archives: Path | None = None,
                     builds: dict | None = None) -> dict[str, dict]:
    """What is found, here and now, about each inventoried artifact whose file is in `directory`: the verifier's answer about
    its attestation, or, for level P2, the comparison with its source in `archives` or with the builds of the project."""
    inventory = documents.get("inventory")
    if directory is None or inventory is None or structure_errors("inventory", inventory):
        return {}
    expected = {expectation_key(i): i for i in trust["identities"]}
    files, found, source_archives = by_digest(directory), {}, by_digest(archives)
    for a in inventory["artifacts"]:
        identity = expected.get(artifact_key(a))
        if a["sha256"] in files and identity:
            path = files[a["sha256"]]
            found[a["sha256"]] = (sources.compare(path, identity, source_archives, builds or {}) if identity["level"] == "P2" else
                                  verify.signature(path, identity) if identity.get("statement") == "signature" else
                                  verify.openpgp(path, identity) if identity.get("statement") == "detached-signature" else
                                  verify.attestation(path, identity, tool))
    return found


def observed_content(directory: Path | None, documents: dict) -> dict[str, dict]:
    """What the inventoried files in `directory` say they have inside, read now, by digest."""
    inventory = documents.get("inventory")
    if inventory is None or structure_errors("inventory", inventory):
        return {}
    return observe.read_all(by_digest(directory), {a["sha256"] for a in inventory["artifacts"]})


def observed_conditions(directory: Path | None) -> dict[str, list[str]]:
    """What each configuration file in `directory` enforces, read now, by digest."""
    return {digest: verify.conditions(path) for digest, path in by_digest(directory).items()}


def observed_runs(directory: Path | None) -> list[dict]:
    """What each record of a run in `directory` says, read now."""
    return [verify.run_record(path, LAUNCHER) for path in by_digest(directory).values()]


def main() -> int:
    ap = argparse.ArgumentParser(description="Security contract: structure, policy and approval checks.")
    ap.add_argument("command", choices=("run-controls", "evaluate", "check-approval"))
    ap.add_argument("directory", type=Path)
    ap.add_argument("--context", help="where this holds, for example one CI or one account of one cloud; needed but by run-controls")
    ap.add_argument("--execution", help="the named execution, for exceptions limited to one")
    ap.add_argument("--trust", type=Path, default=TRUST, help="the expected identities, outside the evaluated directory")
    ap.add_argument("--artifacts", type=Path, help="the artifacts' files, to verify their attestations and read their content now")
    ap.add_argument("--sources", type=Path, help="the authors' source archives, for level P2")
    ap.add_argument("--rebuilds", type=Path, help="the report of the project's own builds, for level P2")
    ap.add_argument("--configurations", type=Path, help="the configuration files that decisions with a condition name")
    ap.add_argument("--runs", type=Path, help="the records that the context's launcher wrote (local_sandbox/run.py)")
    ap.add_argument("--verifier", default="gh", help="the GitHub CLI that verifies them")
    args = ap.parse_args()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    if args.trust.resolve().is_relative_to(args.directory.resolve()):
        ap.error("the expected identities must not come from the evaluated directory")
    if not args.context and args.command != "run-controls":
        ap.error("--context is needed: an evaluation and an approval are for one")
    if args.command == "run-controls":
        record = run_controls(now)
        (args.directory / "controls.json").write_bytes(encode(record))
        missed = [c for c in record["controls"] if c["outcome"] != "detected"]
        print(f"{len(record['controls']) - len(missed)} of {len(record['controls'])} controls detected their defect")
        return 1 if missed or not record["controls"] else 0
    output = args.directory / "result.json"
    if args.command == "evaluate":
        output.unlink(missing_ok=True)  # an earlier result must not outlive a failed evaluation
    trust = json.loads(args.trust.read_text())
    if errors := structure_errors("trust", trust):
        raise ValueError(errors[0])
    if args.command == "check-approval":
        errors = approval_errors(read_json(args.directory / "approval.json"),
                                 output.read_bytes() if output.is_file() else b"", now, trust, args.context)
        print("\n".join(errors) or "approval valid")
        return 1 if errors else 0
    # The controls run here, with these rules: a record found in the directory is not trusted.
    (args.directory / "controls.json").write_bytes(encode(run_controls(now)))
    documents = {n: read_json(args.directory / f"{n}.json") for n in DOCUMENTS}
    sboms = {p.name: p.read_bytes() for p in args.directory.glob("*.json") if p.stem not in DOCUMENTS}
    result = evaluate(documents, sboms, now, args.execution, trust=trust,
                      verification=verify_artifacts(args.artifacts, documents, trust, args.verifier, args.sources,
                                                    read_json(args.rebuilds) if args.rebuilds else None),
                      conditions=observed_conditions(args.configurations), runs=observed_runs(args.runs),
                      observations=observed_content(args.artifacts, documents), context=args.context)
    if errors := structure_errors("result", result):
        raise ValueError(f"result does not follow the schema: {errors[0]}")
    output.write_bytes(encode(result))
    for r in result["blocking"] + [r for a in result["artifacts"] for r in a["blocking"]]:
        print(f"{r['code']}: {r['detail']}")
    levels = Counter(a["level"] for a in result["artifacts"])
    print("levels: " + ", ".join(f"{level} {levels[level]}" for level in ("P1", "P2", "P3", "P4")))
    print(f"consistent as declared: {result['consistent_as_declared']}; baseline eligible: {result['baseline_eligible']}; "
          f"whole solution eligible: {result['solution_eligible']}")
    return 0 if result["baseline_eligible"] else 1


if __name__ == "__main__":
    sys.exit(main())
