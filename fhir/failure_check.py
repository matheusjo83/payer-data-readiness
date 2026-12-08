"""Failure checks of the FHIR APIs (item 9.4): what the Provider Access gateway does
when something it relies on fails, each failure caused for real and undone.

  expired token     a payer client registered with 5-second tokens (failure-check):
                    its token accepted, refused once expired (401), a new one
                    accepted;
  concurrency       six exports kicked off at the same moment by one provider:
                    as many accepted as the cap allows (EXPORT_MAX_RUNNING, 2),
                    the others 429 with Retry-After, the accepted ones complete;
  duplicates        the same export kicked off twice: two jobs, the same
                    resources; a job cancelled twice: 202, then 404;
  database down     the legacy database (the export jobs, the prior authorization
                    tables) stopped while an export runs: the status, a new
                    export and a PAS read answer 503 with Retry-After; once it is
                    back, the export completes in the same run (no restart) and
                    a new one is accepted;
  FHIR server down  the Provider Access HAPI server out of the gateway's reach
                    (disconnected from the network: a restart would empty it): a
                    new export and a read answer 503 with Retry-After; once it is
                    back, an export completes.

The failures already checked elsewhere (the gateway restarted while exports run or
a review is notified, a revocation during an export, two reviewers at once, the
same PAS request twice, a notification endpoint that refuses) are in the failure
matrix of docs/architecture.md, with the check that covers each.

Writes data/fhir_failure.json and exits with status 1 if any check fails.

Usage (from the repository root, after make fhir-publish; it stops and starts the
legacy database, and disconnects and reconnects the Provider Access FHIR server,
with docker):
    python fhir/failure_check.py [--base http://localhost:8092/fhir]
"""

import argparse
import json
import subprocess
import threading
import time
import urllib.parse
from collections import defaultdict
from pathlib import Path

import psycopg

import provider_api_check as pac
from api_check import Checks
from smart_client import BackendClient

REPORT = Path("data/fhir_failure.json")
LEGACY_DB = "payer-legacy-db"
FHIR_SERVER = "payer-fhir-server-provider"
FAILURE_PAYER = {"system": "https://failure-check.example/payer-id", "value": "failure-check"}


def docker(*args: str) -> int:
    return subprocess.run(["docker", *args], capture_output=True, text=True).returncode


def until(condition, seconds: float, every: float = 2) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if condition():
                return True
        except Exception:  # noqa: BLE001 - not yet
            pass
        time.sleep(every)
    return False


def legacy_up() -> bool:
    with psycopg.connect(pac.LEGACY_PG_DSN, connect_timeout=3) as conn:
        return conn.execute("SELECT 1").fetchone() == (1,)


def status_of(poll: str, client: BackendClient) -> tuple[int, dict]:
    status, headers, _ = pac.call("GET", poll, headers={"Accept": "application/json"}, client=client)
    return status, headers


def check_expired_token(base: str, checks: Checks) -> None:
    group = "expired token"
    client = BackendClient("failure-check", pac.PAYER_SCOPE)
    query = f"{base}/Group?identifier=" + urllib.parse.quote(f"{FAILURE_PAYER['system']}|{FAILURE_PAYER['value']}")
    token = client.headers()
    first = pac.call("GET", query, headers=token)[0]
    time.sleep(7)  # the client's tokens last 5 seconds
    expired = pac.call("GET", query, headers=token)[0]
    renewed = pac.call("GET", query, client=client)[0]
    checks.add(group, "a 5-second token: accepted, refused once expired (401), a new one accepted",
               [200, 401, 200], [first, expired, renewed])


def check_concurrency(base: str, checks: Checks, group_id: str) -> None:
    group = "concurrency"
    client = pac.provider_client(group_id)
    barrier, results = threading.Barrier(6, timeout=60), []

    def kick():
        barrier.wait()
        status, headers, _ = pac.call("POST", f"{base}/Group/{group_id}/$davinci-data-export",
                                      pac.parameters(_type="Patient"), {"Prefer": "respond-async"}, client)
        results.append((status, headers.get("Content-Location"), bool(headers.get("Retry-After"))))

    threads = [threading.Thread(target=kick) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    accepted = [poll for status, poll, _ in results if status == 202]
    refused = [retry for status, _, retry in results if status == 429]
    checks.add(group, "six exports at once by one provider: two accepted, four 429 with Retry-After",
               [2, [True] * 4], [len(accepted), refused])
    checks.add(group, "the accepted ones complete", [200] * len(accepted),
               [pac.wait(poll, client)[0] for poll in accepted])


def check_duplicates(base: str, checks: Checks, group_id: str) -> None:
    group = "duplicates"
    client = pac.provider_client(group_id)
    polls = [pac.kick_off(base, group_id, client, _type="Patient")[1] for _ in range(2)]
    manifests = [pac.wait(poll, client) for poll in polls]
    counts = [{o["type"]: o["count"] for o in m.get("output", [])} for _, m in manifests]
    checks.add(group, "the same export twice: two jobs, both complete, the same resources",
               [True, [200, 200], True], [polls[0] != polls[1], [s for s, _ in manifests], counts[0] == counts[1]])
    first = pac.call("DELETE", polls[0], client=client)[0]
    second = pac.call("DELETE", polls[0], client=client)[0]
    checks.add(group, "a job cancelled twice: 202, then 404", [202, 404], [first, second])


def check_database_down(base: str, checks: Checks, group_id: str) -> None:
    group = "database down"
    client = pac.provider_client(group_id)
    # The PAS read needs the provider's prior authorization scopes (its subscriptions).
    pas_client = BackendClient(f"provider-{group_id.removeprefix('attribution-')}", "system/Subscription.crd")
    pas_client.headers()  # its token now, while the authorization server's clients are readable
    status, poll = pac.kick_off(base, group_id, client, _type="Patient,Coverage,ExplanationOfBenefit")
    state_at_stop = pac.job_row(poll.rsplit("/", 1)[1])[0]
    stopped = docker("stop", LEGACY_DB)
    try:
        during, headers = status_of(poll, client)
        kick = pac.kick_off(base, group_id, client, _type="Patient")[0]
        pas = pac.call("GET", f"{base}/Subscription/failure-check-unknown", client=pas_client)[0]
        checks.add(group, "while down: the export's status, a new export and a PAS read -> 503 with Retry-After",
                   [202, 0, 503, True, 503, 503],
                   [status, stopped, during, bool(headers.get("Retry-After")), kick, pas])
    finally:
        started = docker("start", LEGACY_DB)
        back = until(legacy_up, 120)
    checks.add(group, "the database started again", [0, True], [started, back])
    done = None

    def finished():
        nonlocal done
        done = status_of(poll, client)[0]
        return done != 202 and done != 503

    until(finished, 180)
    job = pac.job_row(poll.rsplit("/", 1)[1])
    checks.add(group, "once it is back: the export completes in the same run (no restart)", [200, "complete", 1],
               [done, job[0], job[1]])
    status, poll2 = pac.kick_off(base, group_id, client, _type="Patient")
    checks.add(group, "once it is back: a new export accepted and completed", [202, 200],
               [status, pac.wait(poll2, client)[0] if poll2 else None])
    return {"job_state_when_stopped": state_at_stop}


def check_fhir_server_down(base: str, checks: Checks, group_id: str) -> None:
    group = "FHIR server down"
    client = pac.provider_client(group_id)
    # Out of the gateway's reach, not stopped: HAPI's embedded H2 does not keep the data
    # across a restart (the first version of this check found the server empty after it),
    # so a restart is a republish (the failure matrix says so).
    networks = json.loads(subprocess.run(["docker", "inspect", "--format", "{{json .NetworkSettings.Networks}}",
                                          FHIR_SERVER], capture_output=True, text=True).stdout or "{}")
    network = next(iter(networks), None)
    stopped = docker("network", "disconnect", network, FHIR_SERVER) if network else -1
    try:
        status, headers, _ = pac.call("POST", f"{base}/Group/{group_id}/$davinci-data-export",
                                      pac.parameters(_type="Patient"), {"Prefer": "respond-async"}, client)
        read = pac.call("GET", f"{base}/Group/{group_id}", client=client)[0]
        checks.add(group, "while down: a new export and a read -> 503 with Retry-After", [0, 503, True, 503],
                   [stopped, status, bool(headers.get("Retry-After")), read])
    finally:
        started = docker("network", "connect", "--alias", "fhir-server-provider", network, FHIR_SERVER) \
            if network else -1
        back = until(lambda: pac.call("GET", f"{base}/Group/{group_id}", client=client)[0] == 200, 120, 3)
    checks.add(group, "the FHIR server reachable again", [0, True], [started, back])
    status, poll = pac.kick_off(base, group_id, client, _type="Patient")
    checks.add(group, "once it is back: an export accepted and completed", [202, 200],
               [status, pac.wait(poll, client)[0] if poll else None])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=pac.DEFAULT_BASE)
    args = ap.parse_args()
    base = args.base.rstrip("/")
    pac.wait_up(base)
    status, _, bundle = pac.call("GET", f"{base}/Group?code=pdexprovidergroup&_count=1&_elements=id",
                                 client=pac.ADMIN)
    group_id = bundle["entry"][0]["resource"]["id"]
    checks, facts = Checks(), {}
    for check in (check_expired_token, check_concurrency, check_duplicates, check_database_down,
                  check_fhir_server_down):
        started = time.time()
        facts[check.__name__] = (check(base, checks) if check is check_expired_token
                                 else check(base, checks, group_id))
        print(f"{check.__name__}: {time.time() - started:.0f} s", flush=True)

    by_group = defaultdict(lambda: [0, 0])
    for r in checks.results:
        by_group[r["group"]][0] += r["passed"]
        by_group[r["group"]][1] += 1
    report = {"gateway": base, "group": group_id, "facts": facts, "passed": sum(r["passed"] for r in checks.results),
              "total": len(checks.results), "groups": {g: {"passed": p, "total": t} for g, (p, t) in by_group.items()},
              "failed": checks.failed, "checks": checks.results}
    REPORT.write_text(json.dumps(report, indent=2, default=str))
    for g, (p, t) in by_group.items():
        print(f"{g:20} {p}/{t}")
    print(f"{report['passed']} of {report['total']} checks passed; written to {REPORT}")
    for r in checks.failed:
        print(f"FAILED [{r['group']}] {r['check']}: expected {r['expected']}, got {r['actual']}")
    if checks.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
