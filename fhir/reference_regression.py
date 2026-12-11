"""Run item 12.3 on a disposable, already published 1x synthetic Compose stack."""

import argparse
import copy
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import publish
from publish_check import strip_meta
from reference_audit import BASES, FHIR_ID, NoRedirect
from smart_client import BackendClient

PROJECT = "pdr-phase12-123"
PORTS = {
    "legacy-db": 5433,
    "lakehouse-catalog": 5434,
    "fhir-db": 5435,
    "fhir-gateway-patient": 8090,
    "fhir-gateway": 8092,
    "fhir-auth": 8093,
}
CONNECTION_OVERRIDES = (
    "DOCKER_HOST", "DOCKER_CONTEXT", "LEGACY_PG_DSN", "LAKEHOUSE_CATALOG", "LAKEHOUSE_DATA_PATH",
    "FHIR_PUBLISH_DSN", "FHIR_BASE_URL", "FHIR_GATEWAY_URL", "FHIR_AUTH_URL",
)
BATCH = ("--events", "200", "--duration", "0", "--seed", "42", "--as-of", "2026-09-28")
ABSENT = (404, 410)


def require(condition, error):
    if not condition:
        raise RuntimeError(error)


def running_project():
    require(not any(key in os.environ for key in CONNECTION_OVERRIDES), "Use the isolated default endpoints")
    result = subprocess.run(
        ["docker", "compose", "-p", PROJECT, "--profile", "api", "ps", "--format", "json"],
        check=True, text=True, capture_output=True,
    )
    line_data = result.stdout.strip()
    running = json.loads(line_data) if line_data.startswith("[") else [
        json.loads(line) for line in line_data.splitlines()
    ]
    services = {row["Service"]: row for row in running if row["Project"] == PROJECT and row["State"] == "running"}
    for service, port in PORTS.items():
        row = services.get(service, {})
        require(
            any(item["URL"] == "127.0.0.1" and item["PublishedPort"] == port and item["Protocol"] == "tcp"
                for item in (row.get("Publishers") or [])),
            f"The isolated project must own the loopback port {port} ({service})",
        )
    for service in ("fhir-server", "fhir-server-provider"):
        require(service in services and not any(item["PublishedPort"] for item in
                                                (services[service].get("Publishers") or [])),
                f"Expected internal HAPI service {service}")
    # Confirm the databases are backed by the named volumes of this project
    # and that credentials and gold files come from this Compose working copy.
    names = [services[s]["Name"] for s in ("legacy-db", "lakehouse-catalog", "fhir-db", "fhir-auth")]
    containers = json.loads(subprocess.run(["docker", "inspect", *names], check=True, text=True,
                                           capture_output=True).stdout)
    for container, volume in zip(containers, ("legacy_data", "lakehouse_catalog", "fhir_db_data", None)):
        labels = container["Config"]["Labels"]
        require(labels["com.docker.compose.project"] == PROJECT
                and Path(labels["com.docker.compose.project.working_dir"]).resolve() == Path.cwd(),
                "The Compose services must belong to this disposable working copy")
        if volume:
            require(any(mount.get("Name") == f"{PROJECT}_{volume}" for mount in container["Mounts"]),
                    f"Expected a project-owned {volume} volume")


def command(output, name, args, *, allowed=(0,)):
    output.mkdir(parents=True, exist_ok=True)
    with (output / f"{name}.log").open("w") as log:
        print(f"Running {name}", flush=True)
        process = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT)
    require(process.returncode in allowed, f"{name} exited {process.returncode}; see {output / (name + '.log')}")
    return process.returncode


def audit(output, label, server="all", *, diagnostic=False):
    location = output / label
    code = command(output, label, [sys.executable, "fhir/reference_audit.py", "--server", server,
                                   "--output-dir", str(location)], allowed=(0, 1) if diagnostic else (0,))
    servers = BASES if server == "all" else [server]
    reports = {name: json.loads((location / f"fhir_reference_audit_{name}.json").read_text()) for name in servers}
    return code, reports


def load_publication(output, label):
    reports = {}
    for server, (_, _, path, _) in publish.SERVERS.items():
        payload = path.read_text()
        (output / f"{label}_{server}.json").write_text(payload)
        reports[server] = json.loads(payload)
    return reports


def require_initial_publication(reports):
    for server, report in reports.items():
        loads = [*report["loads"], report["search_parameters_load"]]
        require(not report["deletions"] and any(load["count"] for load in loads)
                and all(load["new"] == load["sent"] == load["count"] for load in loads),
                f"{server} requires a fresh initial publication to begin the regression")


def changes(reports):
    return {
        name: {"new": sum(load["new"] for load in report["loads"]),
               "updated": sum(load["changed"] for load in report["loads"]),
               "sent": sum(load["sent"] for load in report["loads"]),
               "deleted": sum(item["count"] for item in report["deletions"]),
               "search_parameters_sent": report["search_parameters_load"]["sent"]}
        for name, report in reports.items()
    }


def match_counts(report):
    return sum(row["matched"] for row in report["identities"])


def resource_request(server):
    opener = urllib.request.build_opener(NoRedirect())
    client = BackendClient(f"admin-{server}", publish.ADMIN_SCOPE)

    def request(method, resource, body=None, *, version=None):
        headers = {"Accept": "application/fhir+json", "Cache-Control": "no-cache", **client.headers()}
        if body is not None:
            headers["Content-Type"] = "application/fhir+json"
        if version is not None:
            require(FHIR_ID.fullmatch(version), "Invalid version in HAPI response")
            headers["If-Match"] = f'W/"{version}"'
        req = urllib.request.Request(f"{BASES[server]}/{resource}", method=method, headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with opener.open(req, timeout=60) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, {}

    return request


def expect_update_finding(report, model, rid):
    findings = [row for row in report.get("integrity", {}).get("coverage", [])
                if row["kind"] == "missing_path" and row["model"] == model
                and row["item"] == "$.insurance[*].coverage.reference"
                and row["status"] == "missing_required_path"
                and row["instances"] == 1 and row["example_id"] == rid]
    require(report["status"] == "integrity_failed" and len(findings) == 1
            and not any(row["unexpected"] or row["missing"] for row in report["identities"]),
            "The auditor did not isolate the malformed update at the expected path")
    return findings[0]


def expect_delete_finding(report, rid):
    findings = [row for row in report.get("identities", []) if row["type"] == "ExplanationOfBenefit"
                and row["unexpected"] == 1 and row["unexpected_example"] == rid]
    require(report["status"] == "integrity_failed" and len(findings) == 1
            and report["integrity"]["valid"], "The auditor did not isolate the stale deleted EOB")
    return findings[0]


def malformed_update(output, incremental, evidence):
    server = "patient-access"
    load = next(item for item in incremental[server]["loads"] if item["model"] == "gold.fhir_explanation_of_benefit")
    require(bool(load["changed_ids"]), "The batch must update an existing claims EOB")
    rid = min(load["changed_ids"])
    require(FHIR_ID.fullmatch(rid), "Invalid candidate EOB id")
    url = f"ExplanationOfBenefit/{rid}"
    request = resource_request(server)
    status, original = request("GET", url)
    require(status == 200 and original.get("id") == rid, "Cannot read the updated claims EOB")
    altered = copy.deepcopy(strip_meta(original))
    del altered["insurance"][0]["coverage"]
    evidence.update(server=server, resource=url, expected="missing_required_path", restored=False)
    try:
        update_status, _ = request("PUT", url, altered, version=original["meta"]["versionId"])
        evidence["injection_http"] = update_status
        if update_status in (400, 409, 422):
            status, current = request("GET", url)
            require(status == 200 and strip_meta(current) == strip_meta(original),
                    "The refused update changed the resource")
            evidence["outcome"] = "masked_by_hapi"
        else:
            require(update_status == 200, f"Unexpected update response: HTTP {update_status}")
            _, reports = audit(output, "negative-update", server, diagnostic=True)
            evidence["finding"] = expect_update_finding(reports[server], load["model"].split(".")[-1], rid)
            evidence["outcome"] = "detected"
    finally:
        status, current = request("GET", url)
        require(status == 200, "Cannot inspect the source before restoration")
        if strip_meta(current) != strip_meta(original):
            require(strip_meta(current) == altered, "Resource changed unexpectedly; stop before overwriting it")
            restore_status, _ = request("PUT", url, strip_meta(original), version=current["meta"]["versionId"])
            require(restore_status == 200, f"Update restoration failed: HTTP {restore_status}")
        status, current = request("GET", url)
        require(status == 200 and strip_meta(current) == strip_meta(original), "Original EOB was not restored")
        evidence["restored"] = True


def skipped_delete(output, incremental, evidence):
    server = "provider-access"
    deletion = next(item for item in incremental[server]["deletions"] if item["type"] == "ExplanationOfBenefit")
    rid = min(deletion["ids"])
    require(FHIR_ID.fullmatch(rid), "Invalid candidate EOB id")
    url = f"ExplanationOfBenefit/{rid}"
    request = resource_request(server)
    initial_status, _ = request("GET", url)
    require(initial_status in ABSENT, "The published deletion did not remove the candidate")
    # Version one is the original publication in the new, previously empty project.
    status, original = request("GET", f"{url}/_history/1")
    require(status == 200 and original.get("id") == rid, "Cannot read version one of the deleted resource")
    evidence.update(server=server, resource=url, initial_http=initial_status, expected="unexpected_identity", restored=False)
    try:
        result, _ = request("PUT", url, strip_meta(original))
        evidence["injection_http"] = result
        require(result in (200, 201), f"Failed to recreate the stale resource: HTTP {result}")
        _, reports = audit(output, "negative-delete", server, diagnostic=True)
        evidence["finding"] = expect_delete_finding(reports[server], rid)
        evidence["outcome"] = "detected"
    finally:
        status, current = request("GET", url)
        if status == 200:
            require(strip_meta(current) == strip_meta(original), "Stale EOB changed unexpectedly; stop before removal")
            remove_status, _ = request("DELETE", url, version=current["meta"]["versionId"])
            require(remove_status in (200, 204), f"Failed to restore the previous deletion: HTTP {remove_status}")
        status, _ = request("GET", url)
        require(status in ABSENT, "The temporarily recreated EOB is still present")
        evidence["restored"] = True
        evidence["final_http"] = status


def run(output, summary):
    running_project()
    require_initial_publication(load_publication(output, "initial-publish"))
    _, baseline = audit(output, "baseline")
    command(output, "change-batch", [sys.executable, "legacy_db/seed/simulate_changes.py", *BATCH])
    command(output, "cdc-sync", [sys.executable, "ingestion/cdc_legacy.py", "sync"])
    command(output, "dbt", ["make", "dbt"])
    command(output, "incremental-publish", [sys.executable, "fhir/publish.py"])
    incremental = load_publication(output, "incremental-publish")
    summary["incremental"] = changes(incremental)
    _, clean = audit(output, "after-incremental")
    for server, change in summary["incremental"].items():
        require(all(change[key] > 0 for key in ("new", "updated", "deleted")),
                f"{server} did not exercise all three incremental operations")
        require(match_counts(clean[server]) == match_counts(baseline[server]) + change["new"] - change["deleted"],
                f"{server} audit identity delta disagrees with the publisher report")
    command(output, "replay-publish", [sys.executable, "fhir/publish.py"])
    summary["replay"] = changes(load_publication(output, "replay-publish"))
    require(not any(count for change in summary["replay"].values() for count in change.values()),
            "Incremental replay wrote resources")
    for name, trial in (("malformed_update", malformed_update), ("skipped_delete", skipped_delete)):
        evidence = {"outcome": "inconclusive"}
        summary["cases"][name] = evidence
        trial(output, incremental, evidence)
    _, recovered = audit(output, "after-restoration")
    for server in recovered:
        require(clean[server]["identities"] == recovered[server]["identities"]
                and clean[server]["integrity"] == recovered[server]["integrity"],
                f"{server} reference coverage did not return to the clean result")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("data/fhir_reference_regression"))
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=False)
    summary = {"project": PROJECT, "batch_arguments": list(BATCH), "cases": {}, "status": "inconclusive"}
    try:
        run(args.output_dir, summary)
        summary["status"] = "passed"
    except (RuntimeError, OSError, subprocess.SubprocessError, StopIteration, KeyError, IndexError, ValueError) as exc:
        summary["error"] = str(exc)
        print(f"Regression incomplete: {exc}", file=sys.stderr)
    finally:
        (args.output_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return 0 if summary["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
