"""Publish the gold FHIR resources to the FHIR servers (make fhir-publish).

Two servers, each with the data of its APIs:

  patient-access    (fhir-server, through fhir-gateway-patient, port 8090) the Patient Access API: the claims
                    with financial data (CARIN Blue Button), the prior
                    authorizations (PDex), Patient, Coverage, Organization.
  provider-access   (fhir-server-provider, through fhir-gateway, port 8092) the
                    Provider Access and Payer-to-Payer APIs: the claims without
                    financial data (CARIN Basis profiles, same IDs), the prior
                    authorizations, Patient, Coverage, Organization, the
                    attribution lists (PDex Provider Group) and the opt-outs (PDex
                    Provider Access Consent).

The HAPI servers have no port on the host: the resources go through the
gateways, with an access token of the payer's administration client of each
API (admin-patient-access, admin-provider-access: SMART Backend Services, keys
from make fhir-clients).

Loads, in this order, so every reference points to a resource already on the
server:

  1. the search parameters CARIN Blue Button and Da Vinci PDex require that base
     FHIR R4 lacks (fhir/server/search_parameters/: ExplanationOfBenefit type,
     service-date, service-start-date, billable-period-start and use), before any
     data, so the server indexes the resources with them;
  2. Organization, Patient, Coverage, ExplanationOfBenefit (claims, legacy and
     PBM) and ExplanationOfBenefit (prior authorizations), from the gold models,
     then, on the provider-access server, Consent and Group.

Each batch is a FHIR transaction of PUTs (update by id), so a run either loads a
batch completely or not at all, and publishing again replaces the resources
instead of duplicating them. Both servers are loaded in parallel, one thread
each.

Incremental (item 11.2). The servers keep their data on PostgreSQL (fhir-db), so
a publish sends only what changed. The publish's state, in the database
fhir_publish of fhir-db (so it lives and dies with the servers' data), holds the
SHA-256 of each resource last accepted by each server. A resource whose hash
differs, or that is new, is sent; one the state holds and gold no longer has is
deleted (transactions of DELETEs, in the reverse order of the models, so nothing
still referenced is deleted first). A type whose count on the server is below
the state's (the server emptied, or resources deleted behind the publish's back)
has its state dropped and is sent again whole. Resources the APIs create (match
groups, prior authorization requests) are not in the state and are left alone.
The state is written after each transaction the server accepts, so a publish
that stops part way sends the rest next time. --full sends everything.

Writes data/fhir_publish.json (patient-access) and
data/fhir_publish_provider.json (provider-access): per model the resources sent
(new or changed), unchanged and deleted, and the time.

Usage (from the repository root, the servers running):
    python fhir/publish.py [--server all|patient-access|provider-access] [--batch 500] [--full]
"""

import argparse
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from smart_client import BackendClient
from reference_integrity import preflight

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingestion"))
import lakehouse  # noqa: E402

SEARCH_PARAMETERS = Path("fhir/server/search_parameters")
# (label, gold model), in dependency order.
MODELS = [
    ("Organization", "gold.fhir_organization"),
    ("Patient", "gold.fhir_patient"),
    ("Coverage", "gold.fhir_coverage"),
    ("ExplanationOfBenefit (claims)", "gold.fhir_explanation_of_benefit"),
    ("ExplanationOfBenefit (prior authorizations)", "gold.fhir_prior_authorization"),
]
PROVIDER_MODELS = [
    ("Organization", "gold.fhir_organization"),
    ("Patient", "gold.fhir_patient"),
    ("Coverage", "gold.fhir_coverage"),
    ("ExplanationOfBenefit (claims, without financial data)", "gold.fhir_explanation_of_benefit_basis"),
    ("ExplanationOfBenefit (prior authorizations)", "gold.fhir_prior_authorization"),
    ("Consent (Provider Access opt-outs)", "gold.fhir_provider_consent"),
    ("Consent (Payer-to-Payer revocations received by this payer)", "gold.fhir_p2p_consent_revocation"),
    ("Group (attribution lists)", "gold.fhir_provider_group"),
]
# server -> (gateway base URL, models, report, admin client)
SERVERS = {
    "patient-access": (os.environ.get("FHIR_BASE_URL", "http://localhost:8090/fhir"), MODELS,
                       Path("data/fhir_publish.json"), "admin-patient-access"),
    "provider-access": (os.environ.get("FHIR_GATEWAY_URL", "http://localhost:8092/fhir"), PROVIDER_MODELS,
                        Path("data/fhir_publish_provider.json"), "admin-provider-access"),
}
ADMIN_SCOPE = "system/*.cruds"
STATE_DSN = os.environ.get("FHIR_PUBLISH_DSN", "host=localhost port=5435 dbname=fhir_publish user=hapi password=hapi")
STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS published (
    server        text NOT NULL,
    resource_type text NOT NULL,
    id            text NOT NULL,
    sha256        text NOT NULL,
    published_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (server, resource_type, id))
"""


def digest(resource: dict) -> str:
    return hashlib.sha256(json.dumps(resource, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class State:
    """What each server last accepted: (type, id) -> SHA-256, in fhir-db's fhir_publish."""

    def __init__(self, server: str):
        import psycopg  # only the publish needs it; scale_api imports this module too
        self.server = server
        self.con = psycopg.connect(STATE_DSN, autocommit=True)
        # Both servers' publishes start at once: CREATE TABLE IF NOT EXISTS is not safe against a
        # concurrent one (pg_type's unique index), so the creation is serialized.
        with self.con.transaction():
            self.con.execute("SELECT pg_advisory_xact_lock(110200)")
            self.con.execute(STATE_SCHEMA)

    def of_type(self, rtype: str) -> dict[str, str]:
        return dict(self.con.execute("SELECT id, sha256 FROM published WHERE server = %s AND resource_type = %s",
                                     (self.server, rtype)).fetchall())

    def drop_type(self, rtype: str) -> None:
        self.con.execute("DELETE FROM published WHERE server = %s AND resource_type = %s", (self.server, rtype))

    def accepted(self, rows: list[tuple[str, str, str]]) -> None:
        with self.con.cursor() as cur:
            cur.executemany("INSERT INTO published (server, resource_type, id, sha256) VALUES (%s, %s, %s, %s) "
                            "ON CONFLICT (server, resource_type, id) DO UPDATE SET sha256 = excluded.sha256, "
                            "published_at = now()", [(self.server, *r) for r in rows])

    def deleted(self, rtype: str, ids: list[str]) -> None:
        self.con.execute("DELETE FROM published WHERE server = %s AND resource_type = %s AND id = ANY(%s)",
                         (self.server, rtype, ids))

    def close(self) -> None:
        self.con.close()


def request(method: str, url: str, body: dict | None = None, timeout: int = 300,
            client: BackendClient | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/fhir+json", "Accept": "application/fhir+json",
        # HAPI reuses a search's results for 60 s: a count must be the server's now (item 11.2).
        "Cache-Control": "no-cache", **(client.headers() if client else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read()[:2000].decode(errors="replace")
        raise SystemExit(f"{method} {url} failed with HTTP {e.code}: {detail}") from e


def wait_for_server(base: str, timeout: int = 300) -> None:
    deadline = time.time() + timeout
    while True:
        try:
            with urllib.request.urlopen(f"{base}/metadata", timeout=10) as resp:
                if resp.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass
        if time.time() > deadline:
            raise SystemExit(f"The FHIR server at {base} did not answer within {timeout} s (make fhir-up)")
        time.sleep(5)


def transaction(resources: list[dict]) -> dict:
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"resource": r, "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}}
        for r in resources]}


def put_all(base: str, resources: list[dict], batch: int, client: BackendClient, state: State | None = None) -> None:
    for start in range(0, len(resources), batch):
        chunk = resources[start:start + batch]
        _, response = request("POST", base, transaction(chunk), client=client)
        failed = [e for e in response.get("entry", [])
                  if not e.get("response", {}).get("status", "").startswith(("200", "201"))]
        if failed:
            raise SystemExit(f"Transaction rejected entries: {failed[:3]}")
        if state:
            state.accepted([(r["resourceType"], r["id"], digest(r)) for r in chunk])


def delete_all(base: str, rtype: str, ids: list[str], batch: int, client: BackendClient, state: State) -> None:
    for start in range(0, len(ids), batch):
        chunk = ids[start:start + batch]
        bundle = {"resourceType": "Bundle", "type": "transaction",
                  "entry": [{"request": {"method": "DELETE", "url": f"{rtype}/{i}"}} for i in chunk]}
        _, response = request("POST", base, bundle, client=client)
        failed = [e for e in response.get("entry", [])
                  if not e.get("response", {}).get("status", "").startswith(("200", "204"))]
        if failed:
            raise SystemExit(f"Transaction rejected deletions: {failed[:3]}")
        state.deleted(rtype, chunk)


def server_count(base: str, rtype: str, client: BackendClient) -> int:
    return request("GET", f"{base}/{rtype}?_summary=count", client=client)[1].get("total", 0)


@contextmanager
def checked_publications(chosen, report_dir):
    """Validate every selected destination before starting writes, on pinned snapshots."""
    params = [json.loads(p.read_text()) for p in sorted(SEARCH_PARAMETERS.glob("*.json"))]
    if not params:
        raise RuntimeError(f"No FHIR search parameters found in {SEARCH_PARAMETERS}")
    with ExitStack() as stack:
        connections = {}
        for name, _, models, *_ in chosen:
            con = stack.enter_context(lakehouse.connect(read_only=True))
            con.execute("BEGIN TRANSACTION")
            connections[name] = con
            preflight(con, name, models, params, report_dir)
        yield connections, params


def publish(name: str, base: str, models: list, report_path: Path, client_id: str, batch: int,
            full: bool = False) -> dict:
    chosen = [(name, base, models, report_path, client_id)]
    return publish_selected(chosen, batch, full, report_path.parent)[name]


def publish_selected(chosen, batch, full, report_dir, *, parallel=False):
    """Publish only after the entire selected set passes preflight."""
    with checked_publications(chosen, report_dir) as (connections, params):
        if not parallel:
            return {spec[0]: _publish(*spec, batch, full, connections[spec[0]], params) for spec in chosen}
        # Each worker uses the same connection and snapshot it validated.
        with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
            futures = {
                spec[0]: pool.submit(_publish, *spec, batch, full, connections[spec[0]], params)
                for spec in chosen
            }
        return {name: future.result() for name, future in futures.items()}


def _publish(name: str, base: str, models: list, report_path: Path, client_id: str, batch: int,
             full: bool, con, params) -> dict:
    base = base.rstrip("/")
    wait_for_server(base)
    client = BackendClient(client_id, ADMIN_SCOPE)
    state = State(name)
    report = {"server": base, "apis": name, "full": full, "loads": [], "deletions": [], "state_dropped": []}
    started_all = time.time()
    try:
        types = ["SearchParameter"] + list(dict.fromkeys(
            con.execute(f"SELECT resource->>'$.resourceType' FROM {model} LIMIT 1").fetchall()[0][0]
            for _, model in models if con.execute(f"SELECT count(*) FROM {model}").fetchall()[0][0]))
        # Also the types the state still holds (a model now empty: its resources are deleted).
        types += [t for (t,) in state.con.execute("SELECT DISTINCT resource_type FROM published WHERE server = %s "
                                                  "ORDER BY 1", (name,)).fetchall() if t not in types]
        known: dict[str, dict[str, str]] = {}
        for rtype in types:
            if full:
                state.drop_type(rtype)
            known[rtype] = state.of_type(rtype)
            if known[rtype] and server_count(base, rtype, client) < len(known[rtype]):
                state.drop_type(rtype)  # the server lost resources the state says it has
                known[rtype] = {}
                report["state_dropped"].append(rtype)

        def load(label, model, resources):
            started = time.time()
            count = new = changed = 0
            pending, changed_ids = [], []
            for resource in resources:
                rtype, rid = resource["resourceType"], resource["id"]
                previous = known.setdefault(rtype, {}).pop(rid, None)
                count += 1
                if previous == digest(resource):
                    continue
                if previous is None:
                    new += 1
                else:
                    changed += 1
                    if len(changed_ids) < 50:
                        changed_ids.append(rid)
                pending.append(resource)
                if len(pending) == batch:
                    put_all(base, pending, batch, client, state)
                    pending.clear()
            put_all(base, pending, batch, client, state)
            seconds = round(time.time() - started, 1)
            print(f"[{name}] {label}: {count}, sent {new + changed} ({new} new) ({seconds} s)")
            return {"resources": label, "model": model, "count": count, "sent": new + changed,
                    "new": new, "changed": changed, "unchanged": count - new - changed,
                    "seconds": seconds, "changed_ids": changed_ids}

        def read_model(model):
            cursor = con.execute(f"SELECT resource FROM {model} ORDER BY id")
            while rows := cursor.fetchmany(batch):
                yield from (json.loads(resource) for (resource,) in rows)

        # Kept apart from the loads, as before item 11.2 (the quality history counts the loads).
        report["search_parameters"] = [p["url"] for p in params]
        report["search_parameters_load"] = load("Search parameters", "fhir/server/search_parameters", params)
        for label, model in models:
            report["loads"].append(load(label, model, read_model(model)))
        for rtype in reversed(types):  # what references comes before what it references
            gone = sorted(known[rtype])
            if gone:
                started = time.time()
                delete_all(base, rtype, gone, batch, client, state)
                report["deletions"].append({"type": rtype, "count": len(gone), "ids": gone[:50],
                                            "seconds": round(time.time() - started, 1)})
                print(f"[{name}] {rtype}: deleted {len(gone)}")
    finally:
        state.close()
    report["seconds"] = round(time.time() - started_all, 1)
    report_path.write_text(json.dumps(report, indent=2))
    print(f"[{name}] Written to {report_path}")
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", choices=["all", *SERVERS], default="all", help="which server to load")
    ap.add_argument("--batch", type=int, default=500, help="resources per transaction")
    ap.add_argument("--full", action="store_true", help="send every resource, whatever the state says")
    ap.add_argument("--serial", action="store_true", help="load the two destinations one at a time")
    ap.add_argument("--output-dir", type=Path, default=Path("data"), help="directory for publication and preflight reports")
    args = ap.parse_args()
    if args.batch < 1:
        ap.error("--batch must be positive")
    chosen = [(name, base, models, args.output_dir / report.name, client)
              for name, (base, models, report, client) in SERVERS.items() if args.server in ("all", name)]
    publish_selected(chosen, args.batch, args.full, args.output_dir, parallel=not args.serial)


if __name__ == "__main__":
    main()
