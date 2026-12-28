"""Check the incremental publish and the servers' persistence (item 11.2, make fhir-publish-check).

Run after the change batch and a dbt build (CI: after make cdc-check and make dbt), so gold differs
from what the servers hold:

  incremental    a publish sends only the new and changed resources and deletes the ones gold no
                 longer has; every resource counted once (sent or unchanged); a sample of the
                 changed resources on the server equal to gold; the deleted ones gone (404 or 410)
  again          a second publish sends and deletes nothing
  restart        both HAPI servers restarted: their totals as before (PostgreSQL keeps the data;
                 the embedded H2 did not, failure matrix)
  totals         Organization, Patient and Coverage on each server equal to gold (types the APIs
                 do not write)

Writes data/fhir_publish_check.json and exits with status 1 if any check fails.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish  # noqa: E402
from api_check import Checks  # noqa: E402
from smart_client import BackendClient  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestion"))
import lakehouse  # noqa: E402

REPORT = Path("data/fhir_publish_check.json")
CONTAINERS = {"patient-access": "payer-fhir-server", "provider-access": "payer-fhir-server-provider"}
STABLE = {"Organization": "gold.fhir_organization", "Patient": "gold.fhir_patient", "Coverage": "gold.fhir_coverage"}


def strip_meta(resource: dict) -> dict:
    """The server's own fields removed: what the publish sent is what remains."""
    out = {k: v for k, v in resource.items()}
    meta = {k: v for k, v in out.get("meta", {}).items() if k not in ("versionId", "lastUpdated", "source")}
    if meta:
        out["meta"] = meta
    else:
        out.pop("meta", None)
    return out


def run_publish(label: str) -> dict:
    """Both servers, one after the other; the reports apart from make fhir-publish's."""
    chosen = [
        (name, base, models, Path(f"data/fhir_publish_check_{name}_{label}.json"), client_id)
        for name, (base, models, _, client_id) in publish.SERVERS.items()
    ]
    return publish.publish_selected(chosen, 500, False, REPORT.parent / "fhir_reference_integrity" / label)


def totals(base: str, client: BackendClient) -> dict:
    return {t: publish.server_count(base, t, client) for t in STABLE}


def main() -> None:
    checks = Checks()
    clients = {name: BackendClient(spec[3], publish.ADMIN_SCOPE) for name, spec in publish.SERVERS.items()}
    bases = {name: spec[0].rstrip("/") for name, spec in publish.SERVERS.items()}
    con = lakehouse.connect(read_only=True)
    try:
        gold = {t: con.execute(f"SELECT count(*) FROM {m}").fetchall()[0][0] for t, m in STABLE.items()}

        def gold_resource(model: str, rid: str) -> dict:
            return json.loads(con.execute(f"SELECT resource FROM {model} WHERE id = ?", [rid]).fetchall()[0][0])

        started = time.time()
        first = run_publish("incremental")
        incremental_seconds = round(time.time() - started, 1)
        sent = sum(load["sent"] for r in first.values() for load in r["loads"] + [r["search_parameters_load"]])
        deleted = sum(d["count"] for r in first.values() for d in r["deletions"])
        total = sum(load["count"] for r in first.values() for load in r["loads"])
        checks.add("incremental", "the changes since the last publish sent or deleted, not everything",
                   [True, True], [sent + deleted > 0, sent < total])
        checks.add("incremental", "every resource counted once: sent or unchanged", True,
                   all(load["sent"] + load["unchanged"] == load["count"] for r in first.values()
                       for load in r["loads"]))
        for name, report in first.items():
            base, client = bases[name], clients[name]
            sample, equal = 0, 0
            for load in report["loads"]:
                if not load["model"].startswith("gold."):
                    continue
                for rid in load["changed_ids"][:5]:
                    want = gold_resource(load["model"], rid)
                    status, got = publish.request("GET", f"{base}/{want['resourceType']}/{rid}", client=client)
                    sample += 1
                    equal += status == 200 and strip_meta(got) == strip_meta(want)
            checks.add("incremental", f"{name}: changed resources on the server equal to gold ({sample} read)",
                       sample, equal)
            gone = [(d["type"], i) for d in report["deletions"] for i in d["ids"][:5]]
            statuses = []
            for rtype, rid in gone:
                try:
                    statuses.append(publish.request("GET", f"{base}/{rtype}/{rid}", client=client)[0])
                except SystemExit as e:  # request() raises on an HTTP error: 404 or 410 is the answer wanted
                    statuses.append(410 if "HTTP 410" in str(e) else 404 if "HTTP 404" in str(e) else 0)
            checks.add("incremental", f"{name}: deleted resources gone (404 or 410; {len(gone)} read)", True,
                       all(s in (404, 410) for s in statuses))

        again = run_publish("again")
        checks.add("again", "a second publish sends and deletes nothing", [0, 0],
                   [sum(load["sent"] for r in again.values() for load in r["loads"] + [r["search_parameters_load"]]),
                    sum(d["count"] for r in again.values() for d in r["deletions"])])
        again_seconds = sum(r["seconds"] for r in again.values())

        before = {name: totals(bases[name], clients[name]) for name in publish.SERVERS}
        for name in publish.SERVERS:
            checks.add("totals", f"{name}: Organization, Patient and Coverage equal to gold", gold, before[name])
        started = time.time()
        subprocess.run(["docker", "restart", *CONTAINERS.values()], check=True, capture_output=True)
        for name in publish.SERVERS:
            publish.wait_for_server(bases[name], timeout=600)
        restart_seconds = round(time.time() - started, 1)
        for name in publish.SERVERS:
            checks.add("restart", f"{name}: the same totals after HAPI restarted", before[name],
                       totals(bases[name], clients[name]))
    finally:
        con.close()

    report = {"passed": sum(r["passed"] for r in checks.results), "total": len(checks.results),
              "incremental_seconds": incremental_seconds, "again_seconds": again_seconds,
              "restart_seconds": restart_seconds,
              "incremental": {name: {"sent": sum(load["sent"] for load in r["loads"]),
                                     "new": sum(load["new"] for load in r["loads"]),
                                     "deleted": sum(d["count"] for d in r["deletions"]),
                                     "resources": sum(load["count"] for load in r["loads"]),
                                     "seconds": r["seconds"]} for name, r in first.items()},
              "failed": checks.failed, "checks": checks.results}
    REPORT.write_text(json.dumps(report, indent=2))
    for r in checks.results:
        print(f"{'ok ' if r['passed'] else 'FAILED'} {r['group']} {r['check']}"
              + ("" if r["passed"] else f": expected {r['expected']}, got {r['actual']}"))
    print(json.dumps({k: report[k] for k in ("passed", "total", "incremental_seconds", "again_seconds",
                                             "restart_seconds", "incremental")}, indent=1))
    sys.exit(0 if not checks.failed else 1)


if __name__ == "__main__":
    main()
