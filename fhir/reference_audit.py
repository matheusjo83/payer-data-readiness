"""Audit the resources read from each HAPI through its SMART gateway.

Use the current gold identities and SearchParameter files to define the intended
publication. No connection to the publisher ledger or the HAPI database is used.
Run after publishing and while the synthetic publication and HAPI are quiescent.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import pyarrow as pa

from reference_integrity import CONTRACT, CONTRACT_DIGEST, REPORT_DIR, ROOT, SEARCH_PARAMETERS, evaluate_relations
from smart_client import BackendClient

sys.path.insert(0, str(ROOT / "ingestion"))
import lakehouse  # noqa: E402

BASES = {
    "patient-access": os.environ.get("FHIR_BASE_URL", "http://localhost:8090/fhir"),
    "provider-access": os.environ.get("FHIR_GATEWAY_URL", "http://localhost:8092/fhir"),
}
READ_SCOPE = "system/*.rs"
FHIR_ID = re.compile(r"[A-Za-z0-9.-]{1,64}")
MATCH_GROUPS = (
    "http://hl7.org/fhir/us/davinci-pdex/StructureDefinition/pdex-member-match-group",
    "http://hl7.org/fhir/us/davinci-pdex/StructureDefinition/pdex-member-no-match-group",
)
MAX_PAGE_BYTES = 128 * 1024 * 1024


class AuditError(RuntimeError):
    """The audit could not establish a complete retrieval or baseline."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def gateway_reader(client):
    opener = urllib.request.build_opener(NoRedirect())

    def get(url):
        request = urllib.request.Request(url, headers={
            "Accept": "application/fhir+json", "Cache-Control": "no-cache", **client.headers(),
        })
        try:
            with opener.open(request, timeout=120) as response:
                body = response.read(MAX_PAGE_BYTES + 1)
                if len(body) > MAX_PAGE_BYTES:
                    raise AuditError("HAPI response exceeds the page size limit")
                return json.loads(body)
        except urllib.error.HTTPError as exc:
            raise AuditError(f"HAPI gateway returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise AuditError(f"Unable to fetch a JSON page ({type(exc).__name__})") from exc

    return get


def page_url(base, resource_type, current, next_link):
    """Keep a SMART bearer token on its configured gateway and search endpoint."""
    try:
        target = urllib.parse.urlsplit(urllib.parse.urljoin(current, next_link))
    except ValueError as exc:
        raise AuditError("Malformed pagination URL") from exc
    scope = urllib.parse.urlsplit(base)
    if (target.scheme, target.netloc) != (scope.scheme, scope.netloc) or target.fragment:
        raise AuditError("Pagination link leaves the configured gateway")
    if target.path not in (scope.path, scope.path + "/", f"{scope.path}/{resource_type}") or not target.query:
        raise AuditError("Pagination link leaves the configured search endpoint")
    return target.geturl()


def bundle_total(bundle):
    total = bundle.get("total")
    if type(total) is not int or total < 0:
        raise AuditError("Expected an accurate non-negative Bundle.total")
    return total


def search_pages(base, resource_type, page_size, get, store, evidence):
    start = f"{base}/{resource_type}"
    url = f"{start}?_count={page_size}&_total=accurate"
    seen_urls = set()
    while url:
        if url in seen_urls:
            raise AuditError("Repeated pagination link")
        seen_urls.add(url)
        bundle = get(url)
        if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle" or bundle.get("type") != "searchset":
            raise AuditError("Expected a FHIR searchset Bundle")
        if evidence["pages"] == 0:
            evidence["first_total"] = bundle_total(bundle)
        if "total" in bundle and bundle_total(bundle) != evidence["first_total"]:
            raise AuditError("Bundle.total changed during pagination")
        entries, links = bundle.get("entry", []), bundle.get("link", [])
        if not isinstance(entries, list) or not isinstance(links, list):
            raise AuditError("Malformed search entries or links")
        page = []
        for entry in entries:
            resource = entry.get("resource") if isinstance(entry, dict) else None
            search = entry.get("search", {}) if isinstance(entry, dict) else None
            if (not isinstance(resource, dict) or resource.get("resourceType") != resource_type
                    or not isinstance(resource.get("id"), str) or not FHIR_ID.fullmatch(resource["id"])
                    or not isinstance(search, dict) or search.get("mode", "match") != "match"):
                raise AuditError("Search returned a malformed, included or wrong-type resource")
            page.append(resource)
        if any(not isinstance(link, dict) for link in links):
            raise AuditError("Malformed pagination link")
        next_links = [link.get("url") for link in links if link.get("relation") == "next"]
        if next_links and (len(next_links) != 1 or not isinstance(next_links[0], str) or not next_links[0] or not page):
            raise AuditError("Ambiguous pagination or empty page with a next link")
        evidence["pages"] += 1
        evidence["rows"] += len(page)
        if evidence["rows"] > evidence["first_total"] or (next_links and evidence["rows"] == evidence["first_total"]):
            raise AuditError("Pagination returned more matches than reported")
        if page:
            store(resource_type, page)
        url = page_url(base, resource_type, url, next_links[0]) if next_links else None

    count = get(f"{start}?_summary=count&_total=accurate")
    if not isinstance(count, dict) or count.get("resourceType") != "Bundle" or count.get("type") != "searchset":
        raise AuditError("Expected a searchset Bundle for the final count")
    evidence["final_total"] = bundle_total(count)
    if evidence["rows"] != evidence["first_total"] or evidence["rows"] != evidence["final_total"]:
        raise AuditError("Retrieved row count differs from the initial or final HAPI total")


def expected_inventory(con, server):
    models = CONTRACT["servers"][server]
    expected = [
        f"select '{model}' model, '{resource_type}' resource_type, id from lakehouse.gold.{model}"
        for model, resource_type, _, _ in models
    ]
    con.execute("create table audit_store.expected as " + " union all ".join(expected))
    parameters = [json.loads(path.read_text())["id"] for path in sorted(SEARCH_PARAMETERS.glob("*.json"))]
    if not parameters:
        raise AuditError("SearchParameter inventory is empty")
    con.executemany("insert into audit_store.expected values ('search_parameters', 'SearchParameter', ?)",
                    [(rid,) for rid in parameters])
    if con.execute("""
        select count(*) from (
            select resource_type, id from audit_store.expected group by all having id is null or count(*) <> 1
        )
    """).fetchall()[0][0]:
        raise AuditError("Missing or duplicate identity in the expected publication inventory")


def stage_page(con, resource_type, page):
    batch = pa.table({
        "id": [resource["id"] for resource in page],
        "resource": [json.dumps(resource, separators=(",", ":")) for resource in page],
    })
    con.execute("insert into audit_store.observed select ?, id, resource::json from batch", [resource_type])


def comparisons(con, server):
    con.execute("""
        create view audit_store.observed_keys as
        select resource_type, id, count(*) instances from audit_store.observed group by all
    """)
    # Only these specifically identified Provider Access Groups are created by the
    # gateway in the audited types. Report every other unmatched identity as drift.
    con.execute("""
        create table audit_store.comparison as
        select coalesce(e.resource_type, o.resource_type) resource_type, coalesce(e.id, o.id) id,
            case when o.id is null then 'missing'
                 when e.id is null and runtime.id is not null then 'api_created'
                 when e.id is null then 'unexpected'
                 else 'matched' end status, o.instances
        from audit_store.expected e full join audit_store.observed_keys o using (resource_type, id)
        left join (
            select distinct id from audit_store.observed
            where resource_type = 'Group' and ? = 'provider-access'
                and case
                    when regexp_full_match(id, 'p2p-match-[0-9a-f]{16}')
                        then list_contains(resource->>'$.meta.profile[*]', ?)
                    when regexp_full_match(id, 'p2p-(nomatch|consentconstraint)-[0-9a-f]{16}')
                        then list_contains(resource->>'$.meta.profile[*]', ?)
                    else false
                end
        ) runtime on o.id = runtime.id and o.resource_type = 'Group'
    """, [server, *MATCH_GROUPS])
    return con.execute("""
        select resource_type,
            count(*) filter (where status in ('matched', 'missing')) expected,
            count(*) filter (where instances > 0) distinct_retrieved,
            count(*) filter (where status = 'matched') matched_count,
            count(*) filter (where status = 'api_created') api_created,
            count(*) filter (where status = 'missing') missing,
            min(id) filter (where status = 'missing') missing_example,
            count(*) filter (where status = 'unexpected') unexpected,
            min(id) filter (where status = 'unexpected') unexpected_example,
            count(*) filter (where instances > 1) duplicate_identities,
            min(id) filter (where instances > 1) duplicate_example
        from audit_store.comparison group by resource_type order by resource_type
    """).fetchall()


def stage_scoped_views(con, server):
    relations = {}
    for model in [row[0] for row in CONTRACT["servers"][server]] + ["search_parameters"]:
        con.execute(f"""
            create view audit_store.{model} as
            select o.id, o.resource
            from audit_store.observed o join audit_store.expected e using (resource_type, id)
            where e.model = '{model}'
        """)
        relations[model] = f"audit_store.{model}"
    return relations


def audit_destination(con, server, base, page_size, get, report):
    con.execute("create table audit_store.observed (resource_type varchar, id varchar, resource json)")
    expected_inventory(con, server)
    resource_types = sorted({"SearchParameter", *(row[1] for row in CONTRACT["servers"][server])})
    for resource_type in resource_types:
        evidence = {"pages": 0, "rows": 0, "complete": False}
        report["retrieval"][resource_type] = evidence
        try:
            search_pages(base, resource_type, page_size, get, lambda kind, page: stage_page(con, kind, page), evidence)
            evidence["complete"] = True
        except AuditError as exc:
            evidence["error"] = str(exc)

    results = comparisons(con, server)
    report["identities"] = [
        dict(zip(("type", "expected", "distinct_retrieved", "matched", "api_created", "missing", "missing_example",
                  "unexpected", "unexpected_example", "duplicate_identities", "duplicate_example"), row))
        for row in results
    ]
    for resource_type in resource_types:
        evidence = report["retrieval"][resource_type]
        evidence["distinct"] = next(
            (row["distinct_retrieved"] for row in report["identities"] if row["type"] == resource_type), 0
        )
        evidence["complete"] = evidence["complete"] and evidence["distinct"] == evidence["rows"]
    if not all(result["complete"] for result in report["retrieval"].values()):
        report["status"] = "incomplete_retrieval"
        return

    relations = stage_scoped_views(con, server)
    report["integrity"] = evaluate_relations(con, server, relations, relations["search_parameters"])
    identities_match = not any(row["missing"] or row["unexpected"] for row in report["identities"])
    report["status"] = "passed" if identities_match and report["integrity"]["valid"] else "integrity_failed"


def audit(server, base, page_size):
    """The report on one destination. What goes wrong is in it: the other's audit goes on."""
    started = time.monotonic()
    report = {
        "server": server, "status": "audit_error", "contract_sha256": CONTRACT_DIGEST,
        "page_size": page_size, "retrieval": {},
    }
    try:
        with tempfile.TemporaryDirectory(prefix="fhir-audit-") as directory, lakehouse.connect(read_only=True) as con:
            path = str(Path(directory) / "observed.duckdb").replace("'", "''")
            con.execute(f"attach '{path}' as audit_store")
            client = BackendClient(f"admin-{server}", READ_SCOPE)
            audit_destination(con, server, base.rstrip("/"), page_size, gateway_reader(client), report)
    except (AuditError, OSError, SystemExit, duckdb.Error) as exc:
        # HTTP errors are summarized at their source, without headers or bodies.
        report["error"] = str(exc) if isinstance(exc, AuditError) else type(exc).__name__
    report["seconds"] = round(time.monotonic() - started, 2)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", choices=["all", *BASES], default="all")
    parser.add_argument("--page-size", type=int, default=500)
    parser.add_argument("--output-dir", type=Path, default=REPORT_DIR)
    args = parser.parse_args()
    if not 1 <= args.page_size <= 500:
        parser.error("--page-size must be between 1 and 500")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    servers = {s: base for s, base in BASES.items() if args.server in ("all", s)}
    # Two servers, two gateways, a connection and a file each: they are read at the same time.
    with ThreadPoolExecutor(len(servers)) as pool:
        reports = list(pool.map(lambda s: audit(s, servers[s], args.page_size), servers))
    for server, report in zip(servers, reports, strict=True):
        path = args.output_dir / f"fhir_reference_audit_{server}.json"
        path.write_text(json.dumps(report, indent=2) + "\n")
        print(f"{server}: {report['status']} ({report['seconds']} s). {path}")
    return 0 if all(r["status"] == "passed" for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
