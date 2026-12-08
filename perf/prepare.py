"""The input of the FHIR API benchmark (item 9.3, perf/k6/api.js): who calls what.

Chooses, reproducibly from gold, the members whose apps read the Patient Access
API (each logs in through the SMART App Launch), the providers that read their
attribution lists and export them (SMART Backend Services), a member the new payer
matches ($member-match), and one CRD order and DTR request of a provider; issues
their access tokens (they last 300 seconds, so the benchmark runs right after,
for less than that) and writes data/perf/input.json, which holds the tokens and
is not kept as evidence.

Usage (from the repository root, after make fhir-publish):
    python perf/prepare.py [--members 20] [--providers 3]
"""

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fhir"))
import prior_auth_check as pa  # noqa: E402
import provider_api_check as pac  # noqa: E402
import provider_ehr as ehr  # noqa: E402
from smart_client import BackendClient, patient_login  # noqa: E402

OUT = ROOT / "data" / "perf" / "input.json"
PATIENT_SCOPE = "launch/patient patient/Patient.rs patient/Coverage.rs patient/ExplanationOfBenefit.rs"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--members", type=int, default=20)
    ap.add_argument("--providers", type=int, default=3)
    args = ap.parse_args()
    gold = pa.Gold()
    try:
        members = gold.con.execute("""
            SELECT id, json_extract_string(resource, '$.birthDate') FROM gold.fhir_patient
            WHERE json_extract_string(resource, '$.birthDate') IS NOT NULL
            ORDER BY md5('perf:' || id) LIMIT ?""", [args.members]).fetchall()
        groups = [g for (g,) in gold.con.execute(
            "SELECT id FROM gold.fhir_provider_group ORDER BY md5('perf:' || id) LIMIT ?", [args.providers]).fetchall()]
        request, expected = pac.build_request(pac.Gold(gold.con))
        n = next(n for n, (k, _) in sorted(expected.items()) if k == "match")
        bundle = next(b for b in request["parameter"] if int(b["part"][0]["resource"]["id"]) == n)
        chosen = pa.pick(gold, date.today())
        prov = pa.Provider(gold, chosen["providers"]["X"])
        mid, _, cov_id = chosen["members"][0]
        patient, coverage = prov.member(gold, mid, cov_id)
    finally:
        gold.close()

    patients = [{"id": mid, "token": patient_login(mid, birth, PATIENT_SCOPE)["access_token"]}
                for mid, birth in members]
    providers = []
    for gid in groups:
        client = pac.provider_client(gid)
        token = client.headers()["Authorization"].removeprefix("Bearer ")
        listed = [m["entity"]["reference"] for m in pac.call("GET", f"{pac.DEFAULT_BASE}/Group/{gid}",
                                                             client=client)[2].get("member", [])
                  if not m.get("inactive")][:50]
        providers.append({"group": gid, "token": token, "members": listed})
    when = (date.today() + timedelta(days=7)).isoformat()
    order = ehr.order("perf-imaging", patient, coverage, prov.id, "71046", "J18.9", 1, when)
    pa_token = prov.client.headers()["Authorization"].removeprefix("Bearer ")
    payer_token = pac.NEW_PAYER.headers()["Authorization"].removeprefix("Bearer ")
    root = pac.DEFAULT_BASE.rstrip("/").removesuffix("/fhir")
    data = {
        "patient_base": pa.PATIENT_ACCESS.rstrip("/"), "provider_base": pac.DEFAULT_BASE.rstrip("/"), "root": root,
        "patients": patients, "providers": providers,
        "payer": {"token": payer_token, "identifier": f"{pac.NEW_PAYER_ID['system']}|{pac.NEW_PAYER_ID['value']}",
                  "member_match": {"resourceType": "Parameters", "parameter": bundle["part"]}},
        "prior_auth": {"token": pa_token, "crd": ehr.cds_request("order-select", patient, coverage, [order], prov.id),
                       "dtr": {"resourceType": "Parameters", "parameter": [
                           {"name": "coverage", "resource": coverage}, {"name": "order", "resource": order}]}},
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data))
    print(f"Benchmark input: {len(patients)} members, {len(providers)} providers; written to {OUT}")


if __name__ == "__main__":
    main()
