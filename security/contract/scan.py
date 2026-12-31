"""Runs a scanner on the SBOMs of an inventory and writes what collect.py reads (ADR 0013).

    python security/contract/scan.py DIR --grype FILE --grype-sha256 DIGEST --database DIR
        --database-evidence ID --kev FILE --kev-source URL --kev-retrieved-at TIME

DIR has inventory.json and the SBOMs it names. The reports, the KEV catalog and collection.json are
written there. Nothing that is analysed runs or is even opened by the scanner: it reads the SBOM only.

  - The scanner has to have the digest given, and runs in a sandbox (bubblewrap): no network, no
    credentials, an empty home, everything read-only except its own report.
  - The database was downloaded before, by the scanner's own update command. It is not changed here.
  - First the canaries: old releases with published vulnerabilities, one for each way of matching. A
    scanner that finds nothing in one of them says nothing about the artifacts either, and it stops here.

A report without findings is a result like any other. Whether it covers a component is worked out by
collect.py, and what it means is decided by policy.py."""

import argparse
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import collect
import policy

CANARIES = policy.HERE / "fixtures/canaries.cdx.json"
SETTINGS = {"GRYPE_DB_AUTO_UPDATE": "false", "GRYPE_CHECK_FOR_APP_UPDATE": "false", "GRYPE_DB_CACHE_DIR": "/database",
            # Its age is judged by the policy, at the evaluation, with one rule for all sources.
            "GRYPE_DB_VALIDATE_AGE": "false"}
ARGUMENTS = ["-o", "json", "--file", "/out/report.json"]
TIMEOUT = 600


class ScanError(Exception):
    """The scan cannot be used. No collection is written."""


def file_sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sandbox(grype: Path, database: Path, out: Path, sbom: Path | None) -> list[str]:
    """The command that the scanner's arguments follow."""
    if not (bwrap := shutil.which("bwrap")):
        raise ScanError("bubblewrap (bwrap) is not installed: the scanner does not run without it")
    command = [bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--proc", "/proc", "--dev", "/dev",
               "--tmpfs", "/tmp", "--setenv", "HOME", "/tmp", "--ro-bind", str(grype), "/grype",
               "--ro-bind", str(database), "/database", "--bind", str(out), "/out"]
    for name, value in SETTINGS.items():
        command += ["--setenv", name, value]
    return command + (["--ro-bind", str(sbom), "/sbom.json"] if sbom else []) + ["/grype"]


def scan(grype: Path, database: Path, sbom: Path) -> tuple[int, bytes, str]:
    """(exit code, report, when it ended). A scanner that leaves no report is an error."""
    with tempfile.TemporaryDirectory() as temp:
        try:
            done = subprocess.run([*sandbox(grype, database, Path(temp), sbom), "sbom:/sbom.json", *ARGUMENTS],
                                  capture_output=True, text=True, timeout=TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ScanError(f"{sbom.name}: {type(exc).__name__}") from exc
        report = Path(temp) / "report.json"
        if not report.is_file() or not report.stat().st_size:
            raise ScanError(f"{sbom.name}: no report (exit {done.returncode})")
        return done.returncode, report.read_bytes(), policy.format_time(datetime.now(timezone.utc))


def known_products(database: Path, sbom: Path) -> list[str]:
    """Of the products that an SBOM names by CPE, those the database has a record of. For the others a scan finds nothing, whatever they have."""
    named = {collect.product(c.get("cpe")) for c in json.loads(sbom.read_text()).get("components", [])} - {""}
    db = sqlite3.connect(f"file:{database}?mode=ro&immutable=1", uri=True)
    try:
        return sorted(n for n in named if db.execute("SELECT 1 FROM cpes JOIN affected_cpe_handles a ON a.cpe_id = cpes.id WHERE vendor = ? AND product = ? LIMIT 1",
                                                     n.split(":", 1)).fetchone())
    except sqlite3.Error as exc:
        raise ScanError(f"the database's products were not read ({exc})") from exc
    finally:
        db.close()


def check_canaries(report: dict) -> int:
    """Every canary has to be found. Returns how many there are."""
    expected = {c["name"] for c in json.loads(CANARIES.read_text())["components"]}
    found = {m["artifact"]["name"] for m in report["matches"]}
    if not expected or expected - found:
        raise ScanError(f"nothing found in {', '.join(sorted(expected - found))}: the scanner or its database does not work")
    return len(expected)


def run(directory: Path, grype: Path, grype_sha256: str, database: Path, database_evidence: str, kev: Path,
        kev_source: str, kev_retrieved_at: str, advisories: list[tuple[str, str]] = ()) -> dict:
    if file_sha256(grype) != grype_sha256:
        raise ScanError("the scanner does not have the digest given")
    inventory = json.loads((directory / "inventory.json").read_text())
    if errors := policy.structure_errors("inventory", inventory):
        raise ScanError(errors[0])
    files = sorted(database.rglob("vulnerability.db"))
    if len(files) != 1:
        raise ScanError(f"{len(files)} databases found, one expected")
    code, data, _ = scan(grype, database, CANARIES)
    try:
        report = json.loads(data)
        count = check_canaries(report)
        name, version, status = (report["descriptor"][k] for k in ("name", "version", "db"))
        built, schema = status["status"]["built"], status["status"]["schemaVersion"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ScanError(f"the canaries' report was not understood ({type(exc).__name__})") from exc
    if code:
        raise ScanError(f"the scan of the canaries failed (exit {code})")
    print(f"{count} canaries found by {name} {version}, database of {built}")
    declared = {
        "scanner": {"name": name, "version": version,
                    "configuration_sha256": policy.sha256(policy.encode({"settings": SETTINGS, "arguments": ARGUMENTS}))},
        "database": {"version": schema, "built_at": built[:19] + "Z", "source": "https://grype.anchore.io/databases",
                     "sha256": file_sha256(files[0]), "update_evidence": [database_evidence]}}
    runs = []
    for a in inventory["artifacts"]:
        if a["sbom"] is None:
            continue
        sbom = directory / a["sbom"]["path"]
        if not sbom.is_file() or file_sha256(sbom) != a["sbom"]["sha256"]:
            raise ScanError(f"{a['name']}: the SBOM is missing or does not have the declared digest")
        code, data, finished = scan(grype, database, sbom)
        path = f"report-{a['sha256'][:16]}.grype.json"
        (directory / path).write_bytes(data)
        products = f"products-{a['sha256'][:16]}.json"
        (directory / products).write_bytes(policy.encode({"database_sha256": declared["database"]["sha256"], "sbom_sha256": a["sbom"]["sha256"],
                                                          "known": known_products(files[0], sbom)}))
        runs.append({"artifact_sha256": a["sha256"], "architecture": a["architecture"], "format": "grype",
                     "report": {"path": path, "sha256": policy.sha256(data)}, "sbom_sha256": a["sbom"]["sha256"],
                     "sbom": {"path": sbom.name, "sha256": a["sbom"]["sha256"]}, "products": {"path": products, "sha256": file_sha256(directory / products)},
                     "exit_code": code, "finished_at": finished,
                     **declared})
        print(f"{a['name']} ({a['architecture']}): scanned, exit {code}")
    if kev.resolve() != (directory / "kev-catalog.json").resolve():
        shutil.copyfile(kev, directory / "kev-catalog.json")

    def file(path: str) -> dict:
        return {"path": path, "sha256": file_sha256(directory / path)}
    collection = {"contract_version": policy.VERSION, "inventory": file("inventory.json"),
                  "kev": {"file": file("kev-catalog.json"), "source": kev_source, "retrieved_at": kev_retrieved_at},
                  "advisories": [{"file": file(path), "evidence": evidence} for evidence, path in advisories], "runs": runs}
    return collection


def main() -> int:
    ap = argparse.ArgumentParser(description="Security contract: scan the SBOMs of an inventory, offline.")
    ap.add_argument("directory", type=Path)
    ap.add_argument("--grype", type=Path, required=True)
    ap.add_argument("--grype-sha256", required=True, help="of the program, from a verified release")
    ap.add_argument("--database", type=Path, required=True, help="the scanner's cache directory, already updated")
    ap.add_argument("--database-evidence", required=True, help="id of the evidence of the update")
    ap.add_argument("--kev", type=Path, required=True)
    ap.add_argument("--kev-source", required=True)
    ap.add_argument("--kev-retrieved-at", required=True)
    ap.add_argument("--advisories", nargs=2, action="append", default=[], metavar=("EVIDENCE", "FILE"))
    args = ap.parse_args()
    output = args.directory / "collection.json"
    output.unlink(missing_ok=True)      # an earlier one must not outlive a failed scan
    try:
        collection = run(args.directory, args.grype.resolve(), args.grype_sha256, args.database.resolve(),
                         args.database_evidence, args.kev, args.kev_source, args.kev_retrieved_at, args.advisories)
    except ScanError as exc:
        print(f"not scanned: {exc}", file=sys.stderr)
        return 2
    output.write_bytes(policy.encode(collection))
    return 0


if __name__ == "__main__":
    sys.exit(main())
