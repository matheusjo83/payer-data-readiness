"""Turns scanner reports and vulnerability data into the documents policy.py reads (ADR 0013).

Offline and reproducible: it reads files somebody else produced, runs no scanner and downloads
nothing, and the same files give the same bytes. It decides nothing about eligibility.

    python security/contract/collect.py INPUT OUTPUT

INPUT/collection.json says which files belong to which artifact and gives the digest of each. The
OUTPUT directory receives inventory.json, scans.json, kev.json and coverage.json.

A CVE number that is not in the KEV catalog says nothing about a library no scanner recognised. So
each component's coverage is worked out from the reports, not taken from the inventory: a component
is covered only if the scanner listed that name and version, or if a set of advisories that names
the library was compared with its version. Any other one stays not covered, and the policy blocks it.

Any doubt stops the collection (CollectError) or stays in the result as unknown or not covered."""

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import jsonschema
from packaging.version import InvalidVersion, Version

import policy

SEVERITIES = {"critical": "critical", "high": "high", "medium": "medium", "moderate": "medium", "low": "low",
              "negligible": "low"}
SHA256 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
TEXT = {"type": "string", "pattern": r"\S"}
TIME = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"}
IDS = {"type": "array", "items": TEXT, "minItems": 1}


def closed(**properties) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


FILE = closed(path={"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9._-]*$"}, sha256=SHA256)
COLLECTION = closed(
    contract_version={"const": policy.VERSION},
    inventory=FILE,
    kev=closed(file=FILE, source=TEXT, retrieved_at=TIME),
    advisories={"type": "array", "items": closed(file=FILE, evidence=TEXT)},
    runs={"type": "array", "items": closed(
        artifact_sha256=SHA256, architecture={"enum": ["amd64", "arm64", "any"]}, format={"enum": ["grype", "trivy"]},
        report=FILE, sbom_sha256=SHA256, exit_code={"type": "integer"}, finished_at=TIME,
        scanner=closed(name=TEXT, version=TEXT, configuration_sha256=SHA256),
        database=closed(version=TEXT, built_at=TIME, source=TEXT, sha256=SHA256, update_evidence=IDS))})
ADVISORIES = closed(
    source=TEXT, version=TEXT, retrieved_at=TIME,
    # Every library that was looked up. One without advisories is listed too: that is what tells
    # "looked up, nothing found" from "never looked up".
    libraries={"type": "array", "minItems": 1, "items": closed(
        name=TEXT, advisories={"type": "array", "items": closed(
            id=TEXT, aliases={"type": "array", "items": TEXT}, severity=TEXT,
            # Affected from `introduced` (null: the first version) up to, not including, `fixed`
            # (null: no corrected version).
            affected={"type": "array", "minItems": 1, "items": closed(
                introduced={"type": ["string", "null"]}, fixed={"type": ["string", "null"]})})})})


class CollectError(Exception):
    """The input cannot be used. Nothing is written."""


def check(schema: dict, document, what: str):
    error = next(iter(jsonschema.Draft202012Validator(schema).iter_errors(document)), None)
    if error:
        raise CollectError(f"{what}: {'/'.join(map(str, error.absolute_path)) or '(document)'}: {error.message[:200]}")
    return document


def load(directory: Path, file: dict) -> dict:
    """A file with the declared digest, as JSON."""
    try:
        data = (directory / file["path"]).read_bytes()
    except OSError as exc:
        raise CollectError(f"{file['path']}: missing or unreadable") from exc
    if policy.sha256(data) != file["sha256"]:
        raise CollectError(f"{file['path']}: does not have the declared digest")
    try:
        document = json.loads(data)
    except ValueError as exc:
        raise CollectError(f"{file['path']}: not JSON") from exc
    if not isinstance(document, dict):
        raise CollectError(f"{file['path']}: not a JSON object")
    return document


def normal_name(name: str) -> str:
    """The same rule as for Python packages: case and runs of - _ . make no difference."""
    return re.sub(r"[-_.]+", "-", name).lower()


def severity(value) -> str:
    """The scanner's word in the contract's terms. A word that is not in the list is unknown."""
    return SEVERITIES.get(str(value).strip().lower(), "unknown")


# --- Reports ------------------------------------------------------------------------------

def read_grype(report: dict) -> dict:
    """Grype lists only the packages with a match, so what it identified stays unknown (None)."""
    descriptor = report["descriptor"]
    status = descriptor["db"]["status"]
    return {"suppressed": len(report.get("ignoredMatches") or []),
            "database_usable": status.get("valid", True) is True and not status.get("error"), "scanner": descriptor["name"], "version": descriptor["version"],
            "database_built": status["built"], "identified": None,
            "findings": [{"name": m["artifact"]["name"], "version": m["artifact"]["version"],
                          "vulnerability": m["vulnerability"]["id"], "severity": m["vulnerability"].get("severity"),
                          "aliases": [r["id"] for r in m.get("relatedVulnerabilities") or []]}
                         for m in report["matches"]]}


def read_trivy(report: dict) -> dict:
    """Trivy lists the packages it identified with --list-all-pkgs. A result without that list
    leaves what was identified unknown."""
    results = report.get("Results") or []
    listed = all("Packages" in r for r in results)
    return {"suppressed": sum(len(r.get("ExperimentalModifiedFindings") or []) for r in results),
            "database_usable": True, "scanner": "trivy", "version": report["Trivy"]["Version"], "database_built": None,
            "identified": [(p["Name"], p.get("Version") or "") for r in results for p in r["Packages"]] if listed else None,
            "findings": [{"name": v["PkgName"], "version": v["InstalledVersion"], "vulnerability": v["VulnerabilityID"],
                          "severity": v.get("Severity"), "aliases": v.get("VendorIDs") or []}
                         for r in results for v in r.get("Vulnerabilities") or []]}


READERS = {"grype": read_grype, "trivy": read_trivy}


def read_report(run: dict, report: dict) -> dict:
    try:
        read = READERS[run["format"]](report)
    except (KeyError, TypeError, AttributeError) as exc:
        raise CollectError(f"{run['report']['path']}: not a {run['format']} report ({type(exc).__name__} {exc})") from exc
    if (normal_name(read["scanner"]), read["version"]) != (normal_name(run["scanner"]["name"]), run["scanner"]["version"]):
        raise CollectError(f"{run['report']['path']}: written by another scanner or version than declared")
    if read["database_built"] is not None and read["database_built"][:19] != run["database"]["built_at"][:19]:
        raise CollectError(f"{run['report']['path']}: used another database than declared")
    if not read["database_usable"]:
        raise CollectError(f"{run['report']['path']}: the scanner found its database not valid")
    # What to do with a finding is decided in the contract, with evidence, not by the scanner's settings.
    if read["suppressed"]:
        raise CollectError(f"{run['report']['path']}: {read['suppressed']} findings suppressed by the scanner's settings")
    return read


# --- Vulnerability data -------------------------------------------------------------------

def read_kev(entry: dict, catalog: dict) -> dict:
    """The catalog as published, checked against what it says about itself."""
    path = entry["file"]["path"]
    try:
        ids = [v["cveID"] for v in catalog["vulnerabilities"]]
        version, count, released = catalog["catalogVersion"], catalog["count"], catalog["dateReleased"]
        released_at = datetime.fromisoformat(released.replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise CollectError(f"{path}: not a KEV catalog ({type(exc).__name__})") from exc
    if not ids or count != len(ids) or len(set(ids)) != len(ids):
        raise CollectError(f"{path}: {len(ids)} entries, {len(set(ids))} different, {count} declared: incomplete")
    if released_at.tzinfo is None or released_at > policy.parse_time(entry["retrieved_at"]):
        raise CollectError(f"{path}: released after it was retrieved")
    return {"contract_version": policy.VERSION, "source": entry["source"], "catalog_version": version,
            "retrieved_at": entry["retrieved_at"], "sha256": entry["file"]["sha256"], "vulnerabilities": sorted(ids)}


def is_affected(version: str, ranges: list[dict]) -> bool | None:
    """None if a version cannot be ordered: letters such as 1.1.1k are not guessed at."""
    try:
        v = Version(version)
        return any((r["introduced"] is None or v >= Version(r["introduced"]))
                   and (r["fixed"] is None or v < Version(r["fixed"])) for r in ranges)
    except InvalidVersion:
        return None


# --- Correlation --------------------------------------------------------------------------

def collect_artifact(artifact: dict, run: dict | None, report: dict | None, advisories: list[tuple[str, dict]]):
    """The artifact with its coverage worked out, its scan, and its lines in the coverage report."""
    present = [c for c in artifact["components"] if c["presence"] != "absent"]
    by_package = {}
    for c in present:
        by_package.setdefault((normal_name(c["name"]), c["version"]), c["id"])
    findings, lines = [], []

    def add(vulnerability, aliases, component, word, found_by):
        findings.append({"vulnerability": vulnerability, "aliases": sorted(set(aliases) - {vulnerability}),
                         "component": component, "severity": severity(word), "found_by": found_by})

    identified = None
    if report:
        if report["identified"] is not None:
            identified = {(normal_name(n), v) for n, v in report["identified"]}
        for f in report["findings"]:
            package = (normal_name(f["name"]), f["version"])
            # A package the inventory does not have keeps its name: the policy blocks it.
            outside = "outside-inventory:" + re.sub(r"[^A-Za-z0-9._+-]", "_", f"{f['name']}@{f['version']}")
            add(f["vulnerability"], f["aliases"], by_package.get(package, outside), f["severity"], "scanner")

    components = []
    for c in artifact["components"]:
        c = {k: v for k, v in c.items() if k != "other_check"}
        if c["presence"] == "absent":
            components.append(c | {"coverage": "not-covered"})
            continue
        name, checked, undecided = normal_name(c["name"]), [], []
        for evidence, source in advisories:
            for library in source["libraries"]:
                if normal_name(library["name"]) != name:
                    continue
                checked.append(evidence)
                for a in library["advisories"]:
                    affected = None if c["version"] is None else is_affected(c["version"], a["affected"])
                    if affected is None:
                        undecided.append(a["id"])
                    if affected is not False:       # not decided counts as affected
                        add(a["id"], a["aliases"], c["id"], a["severity"], "other-check")
        if c["version"] is not None and identified is not None and (name, c["version"]) in identified:
            coverage = "covered"
        elif run and identified is None:
            coverage = "inconclusive"
        else:
            coverage = "not-covered"
        # Advisories decide where the scanner did not recognise the component, never against it.
        if checked and coverage != "covered":
            coverage = "not-covered"
        components.append(c | {"coverage": coverage} | ({"other_check": sorted(set(checked))} if checked else {}))
        lines.append({"component": c["id"], "version": c["version"], "scanner": coverage,
                      "advisories": sorted(set(checked)), "versions_not_ordered": sorted(set(undecided)),
                      "covered": coverage == "covered" or bool(checked)})

    merged = {}
    for f in findings:          # the same finding from two sources: the worse severity, all the names
        key = (f["component"], f["vulnerability"])
        if key in merged:
            order = ("critical", "unknown", "high", "medium", "low")
            f = f | {"severity": min(f["severity"], merged[key]["severity"], key=order.index),
                     "aliases": sorted(set(f["aliases"]) | set(merged[key]["aliases"])),
                     "found_by": "scanner" if "scanner" in (f["found_by"], merged[key]["found_by"]) else "other-check"}
        merged[key] = f
    scan = run and {
        "artifact_sha256": artifact["sha256"], "sbom_sha256": run["sbom_sha256"], "scanner": run["scanner"],
        "database": run["database"], "finished_at": run["finished_at"],
        "outcome": "completed" if run["exit_code"] == 0 else "failed",
        # Without the scanner's own list, only what it matched is known to be identified.
        "components_identified": len(identified if identified is not None
                                     else {(normal_name(f["name"]), f["version"]) for f in report["findings"]}),
        "findings": [merged[k] for k in sorted(merged)]}
    coverage = {"artifact": artifact["name"], "architecture": artifact["architecture"], "sha256": artifact["sha256"],
                "scanned": run is not None, "scanner_listed_its_components": identified is not None,
                "components": lines, "covered": sum(line["covered"] for line in lines), "total": len(lines),
                "complete": bool(run) and all(line["covered"] for line in lines)}
    return artifact | {"components": components}, scan, coverage


def private(node, path="") -> str | None:
    """Where a document has something that must not be published: a local path or a credential."""
    if isinstance(node, dict):
        return next((found for k, v in node.items() if (found := private(v, f"{path}/{k}"))), None)
    if isinstance(node, list):
        return next((found for i, v in enumerate(node) if (found := private(v, f"{path}/{i}"))), None)
    if isinstance(node, str) and re.search(r"(?:^|[\s\"'=(])(?:/|~/|[A-Za-z]:\\)\w|file://|://[^/\s]*@|\\\\\w", node):
        return path
    return None


def collect(directory: Path) -> dict[str, dict]:
    collection = check(COLLECTION, load_collection(directory), "collection.json")
    inventory = load(directory, collection["inventory"])
    if errors := policy.structure_errors("inventory", inventory):
        raise CollectError(errors[0])
    advisories = []
    for a in collection["advisories"]:
        document = check(ADVISORIES, load(directory, a["file"]), a["file"]["path"])
        advisories.append((a["evidence"], document))
    artifacts = {a["sha256"]: a for a in inventory["artifacts"]}
    runs = {}
    for run in collection["runs"]:
        artifact = artifacts.get(run["artifact_sha256"])
        if artifact is None:
            raise CollectError(f"{run['report']['path']}: of an artifact that is not in the inventory")
        if run["artifact_sha256"] in runs:
            raise CollectError(f"{artifact['name']}: more than one report")
        if artifact["architecture"] != run["architecture"]:
            raise CollectError(f"{artifact['name']}: the report is of {run['architecture']}, not {artifact['architecture']}")
        if artifact["sbom"] is None or artifact["sbom"]["sha256"] != run["sbom_sha256"]:
            raise CollectError(f"{artifact['name']}: the report is of another SBOM")
        runs[run["artifact_sha256"]] = run, read_report(run, load(directory, run["report"]))
    collected = [collect_artifact(a, *runs.get(digest, (None, None)), advisories) for digest, a in artifacts.items()]
    kev = read_kev(collection["kev"], load(directory, collection["kev"]["file"]))
    documents = {
        "inventory": inventory | {"artifacts": [a for a, _, _ in collected]},
        "scans": {"contract_version": policy.VERSION, "scans": [s for _, s, _ in collected if s]},
        "kev": kev,
        "coverage": {
            "contract_version": policy.VERSION, "artifacts": [c for _, _, c in collected],
            "complete": all(c["complete"] for _, _, c in collected),
            "kev": {"catalog_version": kev["catalog_version"], "sha256": kev["sha256"], "entries": len(kev["vulnerabilities"]),
                    "compared_by": "identifier and aliases of the findings; says nothing about components not covered"},
            "advisories": [{"evidence": a["evidence"], "sha256": a["file"]["sha256"], "source": d["source"],
                            "version": d["version"], "retrieved_at": d["retrieved_at"]}
                           for a, (_, d) in zip(collection["advisories"], advisories)]}}
    for name in ("inventory", "scans", "kev"):
        if errors := policy.structure_errors(name, documents[name]):
            raise CollectError(errors[0])
    if found := private(documents):
        raise CollectError(f"{found}: a local path or a credential: sanitize the input")
    return documents


def load_collection(directory: Path):
    try:
        return json.loads((directory / "collection.json").read_text())
    except (OSError, ValueError) as exc:
        raise CollectError("collection.json: missing or unreadable") from exc


def main() -> int:
    ap = argparse.ArgumentParser(description="Security contract: normalize reports into its documents.")
    ap.add_argument("input", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    names = ("inventory", "scans", "kev", "coverage")
    if args.input.resolve() == args.output.resolve():
        ap.error("the output directory must not be the input directory")
    for name in names:              # an earlier result must not outlive a failed collection
        (args.output / f"{name}.json").unlink(missing_ok=True)
    try:
        documents = collect(args.input)
    except CollectError as exc:
        print(f"not collected: {exc}", file=sys.stderr)
        return 2
    args.output.mkdir(parents=True, exist_ok=True)
    for name in names:
        (args.output / f"{name}.json").write_bytes(policy.encode(documents[name]))
    for a in documents["coverage"]["artifacts"]:
        print(f"{a['artifact']} ({a['architecture']}): {a['covered']} of {a['total']} components covered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
