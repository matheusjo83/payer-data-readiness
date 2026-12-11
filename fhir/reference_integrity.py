"""Check the resources and references of a destination using the dbt contract."""

import hashlib
import json
from pathlib import Path

from jinja2.nativetypes import NativeEnvironment
from jinja2 import FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_FILE = ROOT / "dbt/macros/fhir_reference_contract.sql"
SEARCH_PARAMETERS = ROOT / "fhir/server/search_parameters"
REPORT_DIR = ROOT / "data"
ACCEPTED = {"resolved", "contained", "external", "logical_identifier"}

environment = NativeEnvironment(
    loader=FileSystemLoader(CONTRACT_FILE.parent),
    extensions=["jinja2.ext.do"],
    undefined=StrictUndefined,
)
contract_macros = environment.get_template(CONTRACT_FILE.name).make_module({"return": lambda value: value})
CONTRACT = contract_macros.fhir_reference_contract()
CONTRACT_DIGEST = hashlib.sha256(CONTRACT_FILE.read_bytes()).hexdigest()


def mappings(server):
    return [f"gold.{model}" for model, *_ in CONTRACT["servers"][server]]


def evaluate(con, server, relations, parameters, external_origins=(), *, models=None):
    con.execute("create or replace temp table reference_search_parameters (id varchar, resource json)")
    if parameters:
        con.executemany(
            "insert into reference_search_parameters values (?, ?)",
            [(resource["id"], json.dumps(resource)) for resource in parameters],
        )
    return evaluate_relations(con, server, relations, "reference_search_parameters", external_origins, models=models)


def evaluate_relations(con, server, relations, search_parameter_relation, external_origins=(), *, models=None):
    if models is None:
        models = CONTRACT["servers"][server]
    sql = contract_macros.fhir_reference_integrity(
        server, models, relations, search_parameter_relation, external_origins
    )
    rows = con.execute(str(sql) + """
        select 'resource' as kind, model, resource_type as item, coalesce(status, 'valid') as status,
            count(*) as instances, min(id) filter (where status is not null) as example,
            null::varchar as example_path
        from invalid_resources group by all
        union all
        select 'reference', model, path, status, count(*), min(id)
            filter (where status not in ('resolved', 'contained', 'external', 'logical_identifier')),
            arg_min(fullkey, (id, fullkey))
            filter (where status not in ('resolved', 'contained', 'external', 'logical_identifier'))
        from classified group by all
        union all
        select 'missing_path', model, path, 'missing_required_path', count(*), min(id), null::varchar
        from missing_paths group by all
        order by kind, model, item, status
    """).fetchall()
    evidence = [
        dict(zip(("kind", "model", "item", "status", "instances", "example_id", "example_path"), row))
        for row in rows
    ]
    valid = all(
        row["status"] in ACCEPTED if row["kind"] == "reference" else row["status"] == "valid"
        for row in evidence
    )
    return {
        "server": server,
        "valid": valid,
        "contract_version": CONTRACT["version"],
        "contract_sha256": CONTRACT_DIGEST,
        "packages": CONTRACT["packages"],
        "expected_models": [
            {"model": model, "resource_type": kind, "profiles": profiles, "paths": paths}
            for model, kind, profiles, paths in models
        ] + [{"model": "search_parameters", "resource_type": "SearchParameter", "profiles": [], "paths": []}],
        "external_origins": list(external_origins),
        "search_parameters": [row[0] for row in con.execute(
            f"select id from {search_parameter_relation} order by id"
        ).fetchall()],
        "coverage": evidence,
    }


def preflight(con, server, models, parameters, report_dir=REPORT_DIR):
    actual = [relation for _, relation in models]
    if actual != mappings(server):
        raise RuntimeError(f"{server}: publisher model order differs from the reference contract: {actual}")
    report = evaluate(con, server, {name.split(".")[-1]: name for name in actual}, parameters)
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / f"fhir_reference_integrity_{server}.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    if not report["valid"]:
        raise RuntimeError(f"{server}: pre-publication FHIR reference integrity failed. See {path}.")
    return report
