"""The security contract's policy (ADR 0013), independent of any cloud provider.

Three separate steps, and none stands in for another:

  1. structure   the documents follow contract.schema.json. Says nothing about security.
  2. policy      each artifact is evaluated; the result says whether it is *eligible*.
  3. approval    a person approves one result; `check-approval` verifies that the approval names
                 that result and only eligible artifacts. This program never approves.

Everything fails closed: a missing or unreadable document, a failed or empty scan, an unknown
value or an unexpected error gives "not eligible" and a non-zero exit code.

    python security/contract/policy.py run-controls DIR   run the negative controls, write DIR/controls.json
    python security/contract/policy.py evaluate DIR       run them again, read DIR/*.json and the SBOMs, write DIR/result.json
    python security/contract/policy.py check-approval DIR verify DIR/approval.json against DIR/result.json
"""

import argparse
import copy
import functools
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jsonschema

HERE = Path(__file__).resolve().parent
VERSION = "1.0.0"
DOCUMENTS = ("inventory", "scans", "kev", "provenance", "decisions", "exceptions", "evidence", "controls")
MAX_AGE = timedelta(hours=24)       # scanner database, KEV, the scan itself and the controls' run
RELEASES = {"component-absent", "version-not-affected", "not-applicable"}
# For a vulnerability known to be exploited, only that the affected code is not there.
RELEASES_EXPLOITED = {"component-absent", "version-not-affected"}
# These support a review. Alone they prove nothing.
WEAK_BASES = {"not-loaded-at-run-time", "scanner-silence"}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(document: dict) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode()


def policy_sha256() -> str:
    """Identifies the rules: this program, the schema and the controls."""
    files = ("policy.py", "contract.schema.json", "fixtures/base.json", "fixtures/controls.json")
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
    elif name in ("scans", "provenance"):
        repeated("artifact", [r["artifact_sha256"] for r in document["scans" if name == "scans" else "records"]])
    elif name in ("decisions", "exceptions"):
        repeated("id", [r["id"] for r in document[name]])
    elif name == "evidence":
        repeated("id", [r["id"] for r in document["records"]])
    elif name == "controls":
        repeated("id", [r["id"] for r in document["controls"]])
    return errors


# --- 2. Policy ----------------------------------------------------------------------------

def provenance_state(record: dict | None, artifact: dict) -> tuple[str, str]:
    """verified, absent, inconclusive or invalid. A digest that matches shows integrity, not who
    built the artifact: without a signature or an attestation the provenance is absent. A signature,
    or an attestation of a publication or a release, shows who distributed it, not how it was
    built: only an attestation of the build verifies the provenance."""
    if record is None:
        return "absent", "no provenance record"
    attestation, issuer, source, build = (record[k] for k in ("attestation", "issuer", "source", "build"))
    checks = {"integrity": record["integrity"], "signature": record["signature"], "attestation": attestation["status"],
              "issuer": issuer["status"], "source": source["status"], "build": build["status"]}
    invalid = [name for name, status in checks.items() if status == "invalid"]
    if attestation["status"] == "verified" and attestation["subject_sha256"] != artifact["sha256"]:
        invalid.append("attestation of another digest")
    if issuer["status"] == "verified" and issuer["observed"] != issuer["expected"]:
        invalid.append("another issuer")
    if build["status"] == "verified" and build["observed"] != build["expected"]:
        invalid.append("another build process")
    if source["status"] == "verified":
        invalid += [f"another {part}" for part in ("repository", "revision")
                    if source[f"observed_{part}"] != source[f"expected_{part}"]]
    if invalid:
        return "invalid", ", ".join(invalid)
    if checks["signature"] == checks["attestation"] == "absent":
        return "absent", "neither signature nor attestation"
    missing = [name for name in ("integrity", "attestation", "issuer", "source", "build") if checks[name] != "verified"]
    if attestation["statement"] != "build":
        missing.append("attestation of the build")
    if missing:
        return "inconclusive", "not verified: " + ", ".join(missing)
    return "verified", "integrity, signer, source and build verified"


class Evaluation:
    def __init__(self, documents: dict, sboms: dict[str, bytes], now: datetime, execution: str | None):
        self.d, self.sboms, self.now, self.execution = documents, sboms, now, execution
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
            if c["presence"] == "inconclusive" or c["version"] is None or c["confidence"] == "low":
                out.append(reason("component-inconclusive", f"{c['id']}: presence, version or confidence"))
            if c["coverage"] == "inconclusive" or (c["coverage"] == "not-covered" and not c.get("other_check")):
                out.append(reason("component-not-covered", f"{c['id']}: no scanner coverage and no other check"))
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
            listed = {(c["name"], c.get("version")) for c in content["components"]}
            is_cyclonedx = content["bomFormat"] == "CycloneDX"
        except (ValueError, KeyError, TypeError) as exc:
            return [reason("sbom-unusable", f"not readable: {type(exc).__name__}")]
        out = []
        if not is_cyclonedx or subject != {a["sha256"]} or sbom["subject_sha256"] != a["sha256"]:
            out.append(reason("sbom-of-another-artifact", "the SBOM does not name this artifact's digest"))
        inventoried = {(c["name"], c["version"]) for c in a["components"] if c["presence"] != "absent"}
        for name, version in sorted(listed ^ inventoried, key=str):
            out.append(reason("sbom-and-inventory-differ", f"{name} {version} is in only one of them"))
        return out

    def scan_blocks(self, a: dict, scan: dict | None) -> list[dict]:
        if scan is None:
            return [reason("scan-missing", "no scan of this digest")]
        out = []
        if scan["outcome"] != "completed":
            out.append(reason("scan-failed", scan["scanner"]["name"]))
        if scan["components_identified"] == 0:
            out.append(reason("scan-empty", "the scanner identified no component: this is not zero findings"))
        covered = sum(c["coverage"] in ("covered", "cpe-only") and c["presence"] == "present" for c in a["components"])
        if 0 < scan["components_identified"] < covered:
            out.append(reason("scan-partial", f"{scan['components_identified']} identified, {covered} declared covered"))
        if a["sbom"] and scan["sbom_sha256"] != a["sbom"]["sha256"]:
            out.append(reason("scan-of-another-sbom", "the scan read another SBOM"))
        for what, value in (("the scanner's database", scan["database"]["built_at"]), ("the scan", scan["finished_at"])):
            if problem := self.age_problem(what, value):
                out.append(reason("scan-not-current", problem))
        if problem := self.evidence_problem(scan["database"]["update_evidence"]):
            out.append(reason("evidence-unusable", f"database update: {problem}"))
        return out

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
                    and s["component_version"] == component["version"] and s["artifact_sha256"] == a["sha256"]]

        for s in about(self.d["decisions"]["decisions"]):
            problem = self.statement_problem(s, "decided_at")
            bases = {self.evidence[i]["basis"] for i in s["evidence"] if i in self.evidence}
            if not problem and not bases - WEAK_BASES:
                problem = "its evidence alone does not show it (not loaded, or the scanner said nothing)"
            if not problem and s["classification"] not in (RELEASES_EXPLOITED if exploited else RELEASES):
                problem = f"{s['classification']} does not release this vulnerability"
            if problem:
                notes.append(reason("decision-not-used", f"{s['id']}: {problem}"))
            else:
                return line | {"applicability": "shown-not-applicable", "verdict": "released", "basis": s["id"]}, None
        exception = None
        for s in about(self.d["exceptions"]["exceptions"]):
            problem = self.statement_problem(s, "approved_at")
            if not problem and (exploited or f["severity"] != "high"):
                problem = "exceptions exist only for High vulnerabilities not known to be exploited"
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

    def artifact(self, a: dict) -> dict:
        scan = next((s for s in self.d["scans"]["scans"] if s["artifact_sha256"] == a["sha256"]), None)
        record = next((r for r in self.d["provenance"]["records"] if r["artifact_sha256"] == a["sha256"]), None)
        blocking = self.inventory_blocks(a) + self.sbom_blocks(a) + self.scan_blocks(a, scan)
        notes, findings = [], []
        for f in scan["findings"] if scan else []:
            line, block = self.finding(a, f, notes)
            findings.append(line)
            if block:
                blocking.append(block)
        state, detail = provenance_state(record, a)
        if state != "verified":
            blocking.append(reason(f"provenance-{state}", detail))
        elif problem := self.evidence_problem(record["evidence"]):
            blocking.append(reason("evidence-unusable", f"provenance: {problem}"))
        return {"name": a["name"], "sha256": a["sha256"], "role": a["role"], "eligible": not blocking,
                "provenance": state, "blocking": blocking, "findings": findings, "notes": notes}


def evaluate(documents: dict, sboms: dict[str, bytes], now: datetime, execution: str | None = None) -> dict:
    """The consolidated result. `documents` maps each name of DOCUMENTS to its content; a missing
    one is an error of structure."""
    result = {"contract_version": VERSION, "policy_sha256": policy_sha256(), "evaluated_at": format_time(now),
              "inputs": {n: sha256(encode(d)) for n, d in documents.items() if n in DOCUMENTS and d is not None},
              "structure": {"valid": False, "errors": []}, "artifacts": [], "blocking": [],
              "baseline_eligible": False, "solution_eligible": False}
    errors = [e for n in DOCUMENTS for e in
              (structure_errors(n, documents[n]) if documents.get(n) is not None else [f"{n}: missing or unreadable"])]
    if errors:
        result["structure"]["errors"] = errors
        result["blocking"] = [reason("structure-invalid", f"{len(errors)} errors")]
        return result
    result["structure"]["valid"] = True
    evaluation = Evaluation(documents, sboms, now, execution)
    shared = evaluation.shared_blocks()
    inventory = documents["inventory"]["artifacts"]
    artifacts = result["artifacts"] = [evaluation.artifact(a) for a in inventory]
    known = {a["sha256"] for a in inventory}
    if any(s["artifact_sha256"] not in known for s in documents["scans"]["scans"]):
        shared.append(reason("scan-outside-inventory", "a scanned artifact is not in the inventory"))
    if not any(a["role"] == "required" for a in artifacts):
        shared.append(reason("nothing-required", "the inventory has no required artifact"))
    for given, a in zip(inventory, artifacts):
        if a["eligible"]:
            continue
        if a["role"] == "required":
            shared.append(reason("required-not-eligible", a["name"]))
        elif a["role"] == "candidate":
            problem = (evaluation.evidence_problem(given["isolation"]["evidence"]) if "isolation" in given
                       else "not shown to be isolated and left out")
            if problem:
                shared.append(reason("candidate-not-eligible", f"{a['name']}: {problem}"))
    for a in artifacts:         # a pending artifact is never eligible, whatever its findings
        if a["role"] == "pending":
            a["eligible"] = False
            a["blocking"].append(reason("evaluation-pending", "registered, not evaluated for approval"))
    result["blocking"] = shared
    result["baseline_eligible"] = not shared
    result["solution_eligible"] = not shared and all(a["eligible"] for a in artifacts)
    return result


# --- Negative controls --------------------------------------------------------------------

def registered_controls() -> list[dict]:
    return json.loads((HERE / "fixtures/controls.json").read_text())["controls"]


def base_case(sbom_changes: list[dict] = ()) -> tuple[dict, dict[str, bytes], datetime, str]:
    """The fixtures' clean case, all synthetic, with its digests filled in. `sbom_changes` alter
    the content of the SBOMs before that."""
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
    documents["controls"] = {"contract_version": VERSION, "policy_sha256": policy_sha256(),
                             "executed_at": base["now"],
                             "controls": [{"id": c["id"], "outcome": "detected"} for c in registered_controls()]}
    return documents, sboms, now, base["execution"]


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
    """Without the pending artifacts: they are refused in the clean case too, which shows nothing."""
    return ({r["code"] for r in result["blocking"]}
            | {r["code"] for a in result["artifacts"] if a["role"] != "pending" for r in a["blocking"]})


def run_control(control: dict) -> str:
    """detected only if the baseline is refused for the reason the control states."""
    documents, sboms, now, execution = base_case(control.get("sbom_changes", []))
    apply_changes({"documents": documents, "sboms": sboms}, control["changes"])
    result = evaluate(documents, sboms, now, execution)
    return "detected" if not result["baseline_eligible"] and control["expect"] in reason_codes(result) else "missed"


def run_controls(now: datetime) -> dict:
    documents, sboms, base_now, execution = base_case()
    clean = evaluate(documents, sboms, base_now, execution)["baseline_eligible"]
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

def approval_errors(approval: dict | None, result_bytes: bytes, now: datetime) -> list[str]:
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


def main() -> int:
    ap = argparse.ArgumentParser(description="Security contract: structure, policy and approval checks.")
    ap.add_argument("command", choices=("run-controls", "evaluate", "check-approval"))
    ap.add_argument("directory", type=Path)
    ap.add_argument("--execution", help="the named execution, for exceptions limited to one")
    args = ap.parse_args()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    if args.command == "run-controls":
        record = run_controls(now)
        (args.directory / "controls.json").write_bytes(encode(record))
        missed = [c for c in record["controls"] if c["outcome"] != "detected"]
        print(f"{len(record['controls']) - len(missed)} of {len(record['controls'])} controls detected their defect")
        return 1 if missed or not record["controls"] else 0
    if args.command == "check-approval":
        path = args.directory / "result.json"
        errors = approval_errors(read_json(args.directory / "approval.json"),
                                 path.read_bytes() if path.is_file() else b"", now)
        print("\n".join(errors) or "approval valid")
        return 1 if errors else 0
    output = args.directory / "result.json"
    output.unlink(missing_ok=True)      # an earlier result must not outlive a failed evaluation
    # The controls run here, with these rules: a record found in the directory is not trusted.
    (args.directory / "controls.json").write_bytes(encode(run_controls(now)))
    documents = {n: read_json(args.directory / f"{n}.json") for n in DOCUMENTS}
    sboms = {p.name: p.read_bytes() for p in args.directory.glob("*.json") if p.stem not in DOCUMENTS}
    result = evaluate(documents, sboms, now, args.execution)
    if errors := structure_errors("result", result):
        raise ValueError(f"result does not follow the schema: {errors[0]}")
    output.write_bytes(encode(result))
    for r in result["blocking"] + [r for a in result["artifacts"] for r in a["blocking"]]:
        print(f"{r['code']}: {r['detail']}")
    print(f"baseline eligible: {result['baseline_eligible']}; whole solution eligible: {result['solution_eligible']}")
    return 0 if result["baseline_eligible"] else 1


if __name__ == "__main__":
    sys.exit(main())
