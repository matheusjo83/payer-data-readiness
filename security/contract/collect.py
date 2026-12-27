"""Turns scanner reports and vulnerability data into the documents policy.py reads (ADR 0013).

Offline and reproducible: it reads files somebody else produced, runs no scanner and downloads
nothing, and the same files give the same bytes. It decides nothing about eligibility.

    python security/contract/collect.py INPUT OUTPUT

INPUT/collection.json says which files belong to which artifact and gives the digest of each. The
OUTPUT directory receives inventory.json, scans.json, kev.json and coverage.json.

A CVE number that is not in the KEV catalog says nothing about a library no scanner recognised. So
each component's coverage is worked out from the reports, not taken from the inventory, and these are
different things, each reported apart:

  identified   the scanner's list has this very component (see `Package`)
  queried      and the scanner has vulnerability data for that kind of package, or a source of
               advisories was asked about the library, and gave all it has
  evaluated    and the answer can be used: the scan did not fail, every version could be compared
  complete     of an artifact: its inventory is complete, and every component in it was evaluated

None of them is an approval. Any doubt stops the collection (CollectError) or stays in the result as
unknown or not covered."""

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import jsonschema

import policy
import versions

SEVERITIES = {"critical": "critical", "high": "high", "medium": "medium", "moderate": "medium", "low": "low",
              "negligible": "low"}
SHA256 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
# The kinds of package for which each scanner has vulnerability data by name and version. A scanner also
# lists packages it has no data for: being listed is not being checked. The packages of a Linux
# distribution count only if the package says which distribution and which source package it comes
# from: the data is by release and often by source, and without either a scanner finds nothing and
# does not fail (seen with Grype 0.124.0 and a real library, which then had dozens of findings).
SCANNER_DATA = {"grype": {"pypi", "maven", "npm", "golang", "deb", "rpm", "apk"},
                "trivy": {"pypi", "maven", "npm", "golang", "deb", "rpm", "apk"}}
DISTRIBUTION_PACKAGES = {"deb", "rpm", "apk"}
# What a component without a package URL is, when its type leaves no doubt.
ECOSYSTEM_OF_TYPE = {"python-package": "pypi", "jar": "maven"}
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
        report=FILE, sbom_sha256=SHA256,
        # The SBOM the scanner read. Needed when the report does not list the packages it looked at.
        sbom={"anyOf": [FILE, {"type": "null"}]}, exit_code={"type": "integer"}, finished_at=TIME,
        scanner=closed(name=TEXT, version=TEXT, configuration_sha256=SHA256),
        database=closed(version=TEXT, built_at=TIME, source=TEXT, sha256=SHA256, update_evidence=IDS))})
ADVISORIES = closed(
    source=TEXT, version=TEXT, retrieved_at=TIME,
    # Every library that was looked up. One without advisories is listed too: that is what tells
    # "looked up, nothing found" from "never looked up".
    libraries={"type": "array", "minItems": 1, "items": closed(
        name=TEXT, ecosystem={"enum": ["pypi", "maven", "generic", "deb", "rpm"]},
        # How this source writes and orders the library's versions (versions.py); "other" if not known.
        scheme={"enum": [*versions.SCHEMES, "other"]},
        # All the source has about the library, or a part of it (a page, a filter, an error halfway)?
        complete={"type": "boolean"}, advisories={"type": "array", "items": closed(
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


def normal_name(name: str, ecosystem: str | None = "pypi") -> str:
    """Python's rule: case and runs of - _ . make no difference. It is Python's only: elsewhere two
    names that differ in this are two packages."""
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "pypi" else name


@dataclass(frozen=True)
class Package:
    """What tells one component from another. A name and a version are not enough: the same pair exists
    in several ecosystems and in several places of one artifact."""
    ecosystem: str | None       # the type in the package URL; None if nothing says it
    namespace: str
    name: str
    version: str | None
    location: str | None = None
    distribution: bool = False  # it says its Linux distribution and its source package
    cpe: bool = False
    ref: str | None = None      # the entry of the SBOM it was read from, if the report repeats it

    def same(self, other: "Package") -> bool:
        """The same package, as far as both say: what one of them leaves out does not separate them."""
        if self.version != other.version or (self.ecosystem and other.ecosystem and self.ecosystem != other.ecosystem):
            return False
        ecosystem = self.ecosystem or other.ecosystem
        if self.namespace and other.namespace and self.namespace != other.namespace:
            return False
        return normal_name(self.name, ecosystem) == normal_name(other.name, ecosystem)


def package(name: str, version: str | None, purl: str | None = None, location: str | None = None,
            cpe: bool = False, ecosystem: str | None = None, source: str | None = None, ref: str | None = None) -> Package:
    """From a package URL if there is one, otherwise from the name and the version. The URL's version
    wins: reports write that of a distribution's package in parts, or with its epoch."""
    location = location.lstrip("/") if location else None
    if not purl:
        return Package(ecosystem, "", name, version, location, False, cpe, ref)
    path, _, qualifiers = purl.split("#")[0].partition("?")
    kind, _, rest = path.removeprefix("pkg:").partition("/")
    rest, _, stated = rest.partition("@")
    *namespace, last = [unquote(part) for part in rest.strip("/").split("/")]
    if not purl.startswith("pkg:") or not last:
        raise CollectError(f"{name} {version}: not a package URL")
    stated_in = {key for key, _, value in (q.partition("=") for q in qualifiers.split("&")) if value}
    return Package(kind.lower(), "/".join(namespace), last, unquote(stated) if stated else version, location,
                   "distro" in stated_in and bool(source or "upstream" in stated_in), cpe, ref)


def component_package(c: dict) -> Package:
    found = package(c["name"], c["version"], c.get("purl"), c.get("location"), ecosystem=ECOSYSTEM_OF_TYPE.get(c["type"]))
    if found.version != c["version"]:
        raise CollectError(f"{c['id']}: the package URL is of another version")
    return found


def candidates(wanted: Package, components: list[tuple[str, Package]]) -> list[str]:
    """The ids of the components a package of a report can be. Between equals, the entry of the SBOM
    decides, if its reference is a component's id, and then the place. If several remain, all of them:
    choosing one would hide the finding from the others."""
    same = [(i, p) for i, p in components if p.same(wanted)]
    exact = [(i, p) for i, p in same if i == wanted.ref] or \
        [(i, p) for i, p in same if wanted.location and p.location == wanted.location]
    return [i for i, _ in exact or same]


def severity(value) -> str:
    """The scanner's word in the contract's terms. A word that is not in the list is unknown."""
    return SEVERITIES.get(str(value).strip().lower(), "unknown")


# --- Reports ------------------------------------------------------------------------------

def read_grype(report: dict) -> dict:
    """Grype lists only the packages with a match, so what it identified stays unknown (None), unless the
    SBOM it read is given."""
    descriptor = report["descriptor"]
    status = descriptor["db"]["status"]
    return {"suppressed": len(report.get("ignoredMatches") or []),
            "database_usable": status.get("valid", True) is True and not status.get("error"),
            "scanner": descriptor["name"], "version": descriptor["version"], "database_built": status["built"], "identified": None,
            "findings": [{"package": package(m["artifact"]["name"], m["artifact"]["version"], m["artifact"].get("purl"),
                                             next((p["path"] for p in m["artifact"].get("locations") or []), None),
                                             ref=m["artifact"].get("id")),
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
            "identified": [package(p["Name"], p.get("Version") or None, (p.get("Identifier") or {}).get("PURL"),
                                   p.get("FilePath"), source=p.get("SrcName")) for r in results for p in r["Packages"]] if listed else None,
            "findings": [{"package": package(v["PkgName"], v["InstalledVersion"],
                                             (v.get("PkgIdentifier") or {}).get("PURL"), v.get("PkgPath")),
                          "vulnerability": v["VulnerabilityID"],
                          "severity": v.get("Severity"), "aliases": v.get("VendorIDs") or []}
                         for r in results for v in r.get("Vulnerabilities") or []]}


READERS = {"grype": read_grype, "trivy": read_trivy}


def read_sbom(path: str, document: dict) -> list[Package]:
    """The packages of the CycloneDX file a scanner read."""
    try:
        if document["bomFormat"] != "CycloneDX":
            raise ValueError("bomFormat")
        return [package(c["name"], c.get("version"), c.get("purl"), cpe=bool(c.get("cpe"))) for c in document["components"]
                if c.get("type") != "file"]
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise CollectError(f"{path}: not a CycloneDX SBOM ({type(exc).__name__})") from exc


def read_report(run: dict, report: dict, sbom: dict | None = None) -> dict:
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
    if read["identified"] is None and sbom is not None:
        read["identified"] = read_sbom(run["sbom"]["path"], sbom)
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


# --- Correlation --------------------------------------------------------------------------

def scanner_coverage(component: Package, run: dict | None, identified: list[Package] | None) -> tuple[dict, str]:
    """How far the scanner got with a component, and what the contract calls that."""
    steps = {"identified": False, "queried": False, "evaluated": False}
    if run is None:
        return steps, "not-covered"
    if identified is None:
        return steps | {"identified": None}, "inconclusive"
    # Stricter than for a finding: what is not known to be this very package does not cover it.
    listed = [p for p in identified if component.version is not None and p.same(component)
              and (p.ecosystem, p.namespace) == (component.ecosystem, component.namespace)]
    if not listed:
        return steps, "not-covered"
    data = SCANNER_DATA[run["format"]]
    by_name = any(p.ecosystem in data and (p.distribution or p.ecosystem not in DISTRIBUTION_PACKAGES) for p in listed)
    # Without a package manager, Grype compares the CPE, if the SBOM has one.
    by_cpe = not by_name and run["format"] == "grype" and any(p.cpe and p.ecosystem not in data for p in listed)
    queried = by_name or by_cpe
    evaluated = queried and run["exit_code"] == 0
    coverage = "inconclusive" if queried and not evaluated else \
        "covered" if by_name else "cpe-only" if by_cpe else "not-covered"
    return {"identified": True, "queried": queried, "evaluated": evaluated}, coverage


def collect_artifact(artifact: dict, run: dict | None, report: dict | None, advisories: list[tuple[str, dict]]):
    """The artifact with its coverage worked out, its scan, and its lines in the coverage report."""
    present = [(c["id"], component_package(c)) for c in artifact["components"] if c["presence"] != "absent"]
    packages = dict(present)
    findings, lines, ambiguous = [], [], []

    def add(vulnerability, aliases, component, word, found_by):
        findings.append({"vulnerability": vulnerability, "aliases": sorted(set(aliases) - {vulnerability}),
                         "component": component, "severity": severity(word), "found_by": found_by})

    identified = report["identified"] if report else None
    for f in report["findings"] if report else []:
        # A package the inventory does not have keeps its name: the policy blocks it.
        p = f["package"]
        outside = "outside-inventory:" + re.sub(r"[^A-Za-z0-9._@+-]", "_", f"{p.name}@{p.version}")
        owners = candidates(p, present)
        if len(owners) > 1:
            ambiguous.append({"vulnerability": f["vulnerability"], "components": sorted(owners)})
        for owner in owners or [outside]:
            add(f["vulnerability"], f["aliases"], owner, f["severity"], "scanner")

    components = []
    for c in artifact["components"]:
        c = {k: v for k, v in c.items() if k != "other_check"}
        if c["presence"] == "absent":
            components.append(c | {"coverage": "not-covered"})
            continue
        own, checked, partial, undecided = packages[c["id"]], [], [], []
        for evidence, source in advisories:
            for library in source["libraries"]:
                ecosystem = library["ecosystem"]
                # "generic" is a library outside any package manager: also one whose kind nobody stated.
                if ecosystem != (own.ecosystem or "generic") or \
                        normal_name(library["name"], ecosystem) != normal_name(
                            f"{own.namespace}:{own.name}" if own.namespace else own.name, ecosystem):
                    continue
                (checked if library["complete"] else partial).append(evidence)
                for a in library["advisories"]:
                    affected = None if c["version"] is None else \
                        versions.is_affected(c["version"], a["affected"], library["scheme"], own.ecosystem)
                    if affected is None:
                        undecided.append(a["id"])
                    if affected is not False:       # not decided counts as affected
                        add(a["id"], a["aliases"], c["id"], a["severity"], "other-check")
        steps, coverage = scanner_coverage(own, run, identified)
        # Advisories decide where the scanner did not evaluate the component, never against it. They
        # count only if all of them could be compared: a doubt is a finding, and not coverage too.
        looked_up = bool(checked) and not partial and not undecided and c["version"] is not None
        if not steps["evaluated"] and (checked or partial):
            coverage = "not-covered" if looked_up else "inconclusive"
        other = {"other_check": sorted(set(checked))} if looked_up else {}
        components.append(c | {"coverage": coverage} | other)
        lines.append({"component": c["id"], "version": c["version"], "ecosystem": own.ecosystem, "scanner": steps,
                      "coverage": coverage, "advisories": sorted(set(checked)),
                      "advisories_incomplete": sorted(set(partial)), "versions_not_ordered": sorted(set(undecided)),
                      "evaluated": steps["evaluated"] or looked_up})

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
        # null: neither the report nor an SBOM says what the scanner looked at.
        "components_identified": None if identified is None else len(identified),
        "findings": [merged[k] for k in sorted(merged)]}
    # Reasons rather than one word: all() of nothing is true, and an empty list is not a full inventory.
    missing = [text for text, wrong in (
        ("no scan", run is None), ("the scan failed", run is not None and run["exit_code"] != 0),
        ("the scanner identified nothing", identified is not None and not identified),
        ("the inventory is not complete", artifact["completeness"] != "complete" or bool(artifact["gaps"])),
        ("no component present in the inventory", not lines),
        ("components not evaluated", any(not line["evaluated"] for line in lines))) if wrong]
    coverage = {"artifact": artifact["name"], "architecture": artifact["architecture"], "sha256": artifact["sha256"],
                "scanned": run is not None, "scanner_listed_its_components": identified is not None,
                "components": lines,
                "ambiguous_findings": sorted(ambiguous, key=lambda a: (a["vulnerability"], a["components"])),
                **{step: sum(line["scanner"][step] is True for line in lines) for step in ("identified", "queried")},
                "evaluated": sum(line["evaluated"] for line in lines), "total": len(lines),
                "complete": not missing, "missing": missing}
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
        if run["sbom"] and run["sbom"]["sha256"] != run["sbom_sha256"]:
            raise CollectError(f"{artifact['name']}: the file given is not the SBOM the scanner read")
        runs[run["artifact_sha256"]] = run, read_report(run, load(directory, run["report"]),
                                                        run["sbom"] and load(directory, run["sbom"]))
    collected = [collect_artifact(a, *runs.get(digest, (None, None)), advisories) for digest, a in artifacts.items()]
    kev = read_kev(collection["kev"], load(directory, collection["kev"]["file"]))
    documents = {
        "inventory": inventory | {"artifacts": [a for a, _, _ in collected]},
        "scans": {"contract_version": policy.VERSION, "scans": [s for _, s, _ in collected if s],
                  "advisory_sources": [{"evidence": a["evidence"], "source": d["source"], "sha256": a["file"]["sha256"],
                                        "retrieved_at": d["retrieved_at"]}
                                       for a, (_, d) in zip(collection["advisories"], advisories)]},
        "kev": kev,
        "coverage": {
            "contract_version": policy.VERSION, "artifacts": [c for _, _, c in collected],
            "complete": bool(collected) and all(c["complete"] for _, _, c in collected),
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
        state = "complete" if a["complete"] else "; ".join(a["missing"])
        print(f"{a['artifact']} ({a['architecture']}): of {a['total']} components, {a['identified']} identified and "
              f"{a['queried']} queried by the scanner, {a['evaluated']} evaluated; {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
