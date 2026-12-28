"""Inferno conformance suites against the project's APIs (item 10.3, a spike: a report, not a gate).

For each kit in kits.json (pinned to a commit): clone, build its image, and run one suite headless
(`inferno execute --preset-file`, JSON output) against the running gateways, in a container on
the host network so that the URLs the servers advertise (localhost) resolve as for any client.
Inferno's resource validator runs beside it (pinned image).

Before the runs, Inferno is registered as a client of the authorization server: a backend client
with the kit's public keys (its JWKS), as a provider of one attribution list, and the inputs each
suite needs (a group, a member, a member's access token) are taken from gold and the APIs.

Each test's result is classified apart, never merged into one figure:

  passed, failed, skipped, not applicable (Inferno's omit), inconclusive (error, wait, cancel),
  failed for missing TLS (a failure of a test about TLS: the project serves plain HTTP).

A kit written for another version of its guide than the project implements is reported in its own
table: its failures may come from the version, not from a defect.

Usage (after make fhir-publish):
    python spikes/inferno/run.py [--kits bulk-data,carin-bb] [--keep-images]
Writes data/inferno/<kit>.json (Inferno's results), data/inferno/summary.json and report.md.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "fhir"))
sys.path.insert(0, str(ROOT / "ingestion"))
import lakehouse  # noqa: E402
from provider_api_check import member_bundle  # noqa: E402
from smart_client import authorize_params, exchange_code, login, pkce, token_request  # noqa: E402

OUT = ROOT / "data" / "inferno"
WORK = ROOT / "data" / "inferno" / "work"
CLIENTS = ROOT / "data" / "fhir_auth" / "clients.json"
VALIDATOR_IMAGE = ("infernocommunity/inferno-resource-validator@"
                   "sha256:39500ba610bafa2d1289d128c4a3724074d6d0b4f589446d6d32b90691f5d102")
VALIDATOR = "pdr-inferno-validator"
PROVIDER_SCOPES = "system/Patient.rs system/Coverage.rs system/ExplanationOfBenefit.rs system/Group.rs " \
                  "system/Organization.rs"
TLS_TEST = re.compile(r"tls", re.IGNORECASE)
JWT = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*")
# Any credential by its field, also inside JSON kept as a string (escaped quotes): a token Inferno
# obtained itself (a refreshed one) is not among the values the spike knows.
SECRET_FIELD = re.compile(r'("(?:access_token|refresh_token|id_token|client_assertion|client_secret)\\?"\s*:\s*\\?")'
                          r'[^"\\]+')


def sh(*args, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), check=kw.pop("check", True), text=True, **kw)


def subjects() -> dict:
    """The provider, its attribution list and a member with claims, from gold."""
    con = lakehouse.connect(read_only=True)
    try:
        provider = con.execute(
            "SELECT provider_id FROM gold.provider_attribution a WHERE NOT is_opted_out AND EXISTS (SELECT 1 FROM "
            "gold.fhir_explanation_of_benefit e WHERE e.resource->>'$.patient.reference' = 'Patient/' || a.member_id) "
            "GROUP BY provider_id ORDER BY count(*), md5('42:' || provider_id) LIMIT 1").fetchall()[0][0]
        member = con.execute(
            "SELECT a.member_id FROM gold.provider_attribution a WHERE a.provider_id = ? AND NOT a.is_opted_out "
            "AND EXISTS (SELECT 1 FROM gold.fhir_explanation_of_benefit e "
            "            WHERE e.resource->>'$.patient.reference' = 'Patient/' || a.member_id) "
            "ORDER BY md5('42:' || a.member_id) LIMIT 1", [provider]).fetchall()[0][0]
        birth = json.loads(con.execute("SELECT resource FROM gold.fhir_patient WHERE id = ?",
                                       [member]).fetchall()[0][0])["birthDate"]
        claims = [r for (r,) in con.execute(
            "SELECT id FROM gold.fhir_explanation_of_benefit WHERE resource->>'$.patient.reference' = ? "
            "ORDER BY id LIMIT 3", [f"Patient/{member}"]).fetchall()]
        coverage = con.execute("SELECT id FROM gold.fhir_coverage WHERE resource->>'$.beneficiary.reference' = ? "
                               "LIMIT 1", [f"Patient/{member}"]).fetchall()[0][0]
        organization = con.execute("SELECT id FROM gold.fhir_organization ORDER BY id LIMIT 1").fetchall()[0][0]
        # A former member no other member shares demographics with, for $member-match (as the
        # Payer-to-Payer check picks them).
        former = con.execute(
            "WITH m AS (SELECT *, count(*) OVER (PARTITION BY first_name, last_name, birth_date, gender) AS same "
            "FROM gold.dim_member) SELECT member_id, first_name, last_name, strftime(birth_date, '%Y-%m-%d'), "
            "gender FROM m WHERE same = 1 AND NOT is_currently_covered AND birth_date IS NOT NULL "
            "AND gender IN ('male', 'female') AND first_name IS NOT NULL AND last_name IS NOT NULL "
            "ORDER BY md5('42:' || member_id) LIMIT 1").fetchall()[0]
    finally:
        con.close()
    mid, first, last, born, gender = former

    def match_request(n, first_name, member_id):
        return json.dumps({"resourceType": "Parameters",
                           "parameter": member_bundle(n, first_name, last, born, gender, member_id)["part"]})
    payer = token_request("payer-new-payer", "system/Group.cruds system/Patient.rs system/Coverage.r "
                                             "system/ExplanationOfBenefit.r system/Organization.r")[1]
    verifier, challenge = pkce()
    _, redirect = login(authorize_params("openid fhirUser launch/patient offline_access patient/Patient.rs "
                                         "patient/Coverage.rs patient/ExplanationOfBenefit.rs "
                                         "patient/Organization.rs", challenge,
                                         "inferno"), member, birth)
    tokens = exchange_code(redirect.get("code", ""), verifier)[1]
    return {"provider_id": provider, "group_id": f"attribution-{provider}", "patient_id": member,
            "claim_ids": ",".join(claims), "coverage_id": coverage, "organization_id": organization,
            "patient_token": tokens.get("access_token", ""), "patient_refresh": tokens.get("refresh_token", ""),
            "issue_time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
            "payer_token": payer.get("access_token", ""),
            "provider_token": token_request(f"provider-{provider}", PROVIDER_SCOPES + " system/Questionnaire.r "
                                                                     "system/Claim.cr system/Subscription.crd")[1]
            .get("access_token", ""),
            "member_match": match_request(1, first, mid), "no_member_match": match_request(2, "Nobody", "X0000000"),
            "patient_base": "http://localhost:8090/fhir", "provider_base": "http://localhost:8092/fhir",
            "auth_url": "http://localhost:8093", "provider_scopes": PROVIDER_SCOPES}


def register(kits: list[dict]) -> None:
    """Inferno as a backend client (one per kit with a JWKS), a provider of the chosen list."""
    registration = json.loads(CLIENTS.read_text())
    clients = [c for c in registration["clients"] if not c["client_id"].startswith("inferno-")]
    for kit in kits:
        if not kit.get("jwks"):
            continue
        keys = json.loads((WORK / kit["kit"] / kit["jwks"]).read_text())["keys"]
        public = [k for k in keys if "d" not in k]
        clients.append({"client_id": f"inferno-{kit['id']}", "type": "backend", "api": "provider-access",
                        "role": "provider", "scopes": PROVIDER_SCOPES.split(),
                        "fhirUser": f"Organization/{SUBJECTS['provider_id']}", "jwks": {"keys": public}})
    CLIENTS.write_text(json.dumps({**registration, "clients": clients}, indent=1))
    time.sleep(6)  # the authorization server imports the file when it changes, and reads clients every 5 s


def fill(value, subj: dict):
    if isinstance(value, str):
        return re.sub(r"\{\{(\w+)\}\}", lambda m: str(subj[m.group(1)]), value)
    if isinstance(value, dict):
        return {k: fill(v, subj) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, subj) for v in value]
    return value


def classify(result: dict) -> str:
    r = result.get("result")
    if r == "pass":
        return "passed"
    if r == "fail":
        return "failed for missing TLS" if TLS_TEST.search(result.get("test_id", "")) else "failed"
    if r == "skip":
        return "skipped"
    if r == "omit":
        return "not applicable"
    return "inconclusive"


def run_kit(kit: dict, subj: dict) -> dict:
    repo = WORK / kit["kit"]
    if not repo.exists():
        sh("git", "init", "-q", str(repo))
        sh("git", "-C", str(repo), "fetch", "-q", "--depth", "1", f"https://github.com/inferno-framework/{kit['kit']}.git",
           kit["ref"])
        sh("git", "-C", str(repo), "checkout", "-q", "FETCH_HEAD")
    image = f"pdr-inferno-{kit['id']}:{kit['ref'][:12]}"
    sh("docker", "build", "-q", "-t", image, str(repo), capture_output=True)
    data = WORK / f"{kit['id']}-data"
    data.mkdir(parents=True, exist_ok=True)
    # Every input the suite asks for: the kit's own values, the rest from the suite's template.
    # Attestations (an implementer's statements no test can check) are left unanswered and their
    # tests reported apart; any other input without a value gets a placeholder, so that the run
    # goes on and the tests needing it fail visibly rather than the suite refusing to start.
    template = sh("docker", "run", "--rm", "-v", f"{data}:/opt/inferno/data", "-e", "ASYNC_JOBS=false", image, "sh",
                  "-c", "bundle exec inferno migrate >/dev/null 2>&1; bundle exec inferno suite input_template "
                  f"{kit['suite']} 2>/dev/null", capture_output=True).stdout
    inputs, attestations = [], []
    for item in json.loads(template).get("inputs", []):
        name = item["name"]
        if name in kit["inputs"]:
            spec = kit["inputs"][name]
            inputs.append({"name": name, "type": spec.get("type", item.get("_type") or "text"),
                           "value": fill(spec["value"], subj)})
        elif name.endswith("_options") or name.endswith("_note"):
            attestations.append(name.rsplit("_", 1)[0])
            inputs.append({"name": name, "type": item.get("_type") or "text",
                           "value": item.get("value") if name.endswith("_options") else "Not evaluated: an attestation "
                                                                                         "(item 10.3 spike)"})
        else:
            kind = item.get("_type") or "text"
            placeholder = {} if kind == "auth_info" else "not-provided"  # an auth_info is a JSON object
            inputs.append({"name": name, "type": kind,
                           "value": item.get("value") if item.get("value") is not None else placeholder})
    preset = {"title": kit["id"], "id": None, "test_suite_id": kit["suite"], "inputs": inputs}
    (data / "preset.json").write_text(json.dumps(preset, indent=1))
    started = time.time()
    proc = sh("docker", "run", "--rm", "--network", "host", "-v", f"{data}:/opt/inferno/data",
              "-e", "ASYNC_JOBS=false", "-e", "FHIR_RESOURCE_VALIDATOR_URL=http://localhost:3500",
              "-e", "INFERNO_HOST=http://localhost:4567", image, "sh", "-c",
              "bundle exec inferno migrate >/dev/null 2>&1; bundle exec inferno execute --suite "
              f"{kit['suite']} --preset-file /opt/inferno/data/preset.json --outputter json"
              + (f" --groups {' '.join(kit['groups'])}" if kit.get("groups") else ""),
              check=False, capture_output=True, timeout=kit.get("timeout_minutes", 30) * 60)
    seconds = round(time.time() - started, 1)
    try:  # Inferno's log lines ("W, [time] ...") and Ruby's warnings can share stdout with the JSON
        start = re.search(r"^\[\s*$", proc.stdout, re.MULTILINE)
        results = json.loads(proc.stdout[start.start():proc.stdout.rfind("]") + 1] if start else "")
    except json.JSONDecodeError:
        results = []
    if not isinstance(results, list):  # Inferno answers with a message when the suite cannot start
        results = []
    # Inferno keeps its requests and inputs, tokens included: masked before the file is kept.
    kept = SECRET_FIELD.sub(r"\1[token]", JWT.sub("[token]", json.dumps(results, indent=1)))
    for key, secret in subj.items():  # the opaque refresh token, and any token by its value
        if ("token" in key or "refresh" in key) and secret:
            kept = kept.replace(secret, "[token]")
    (OUT / f"{kit['id']}.json").write_text(kept)
    tests = [r for r in results if r.get("test_id")]
    prefixes = sorted({a.removesuffix("_attestation") for a in attestations})

    def category(r):
        if any(p in r["test_id"] for p in prefixes) or "attestation" in r["test_id"]:
            return "attestation (not evaluated)"
        if r.get("result") == "fail" and any(d["test"] in r["test_id"] and d["message"] in (r.get("result_message") or "")
                                             for d in kit.get("by_design", [])):
            return "differs by design"
        return classify(r)
    counts = Counter(category(r) for r in tests)
    return {"id": kit["id"], "kit": kit["kit"], "ref": kit["ref"], "suite": kit["suite"], "guide": kit["guide"],
            "kit_versions": kit["kit_versions"], "project_version": kit["project_version"],
            "comparable": kit["project_version"] in kit["kit_versions"], "seconds": seconds,
            "by_design": kit.get("by_design", []), "exit": proc.returncode, "error": None if results else (proc.stdout + proc.stderr)[-800:],
            "tests": len(tests), "counts": dict(counts),
            "failed": [{"test": r["test_id"], "message": (r.get("result_message") or "")[:300]}
                       for r in tests if category(r) in ("failed", "inconclusive")][:60]}


SUBJECTS: dict = {}


def report(summaries: list[dict]) -> str:
    cats = ["passed", "failed", "failed for missing TLS", "differs by design", "skipped", "not applicable",
            "inconclusive", "attestation (not evaluated)"]
    head = "| Kit | Suite | Guide | Kit's versions | Project's | Tests | " + " | ".join(c.capitalize() for c in cats) + \
        " | Time |\n|---|---|---|---|---|---:|" + "---:|" * len(cats) + "---:|"

    def rows(items):
        return "\n".join(
            f"| {s['kit']} (`{s['ref'][:8]}`) | `{s['suite']}` | {s['guide']} | {', '.join(s['kit_versions'])} | "
            f"{s['project_version']} | {s['tests']} | " + " | ".join(str(s["counts"].get(c, 0)) for c in cats) +
            f" | {s['seconds']} s |" + (f" not run: {s['error'][:120]!r}" if s["error"] else "") for s in items)
    comparable = [s for s in summaries if s["comparable"]]
    other = [s for s in summaries if not s["comparable"]]
    out = ["# Inferno conformance suites (item 10.3)", "",
           "A spike: a report, not a gate. Results by category, never merged; plain HTTP, so tests about TLS fail.",
           "", "## Kits for the guide version the project implements", "", head, rows(comparable), "",
           "## Kits for another version of the guide (inconclusive by version)", "",
           "A failure here may come from the version difference, not from a defect.", "", head, rows(other), ""]
    for s in summaries:
        for d in s.get("by_design", []):
            out += [f"- {s['id']}, differs by design (`{d['test']}`): {d['reason']}"]
    out += ["", "Resource validator (restarted before each kit), its state before and after each kit:", ""]
    out += [f"- {s['id']}: before `{s.get('validator_before', '?')}`, after `{s.get('validator_after', '?')}`"
            for s in summaries]
    out.append("")
    for s in summaries:
        if s["failed"]:
            out += [f"### {s['id']}: failed and inconclusive tests", ""]
            out += [f"- `{f['test']}`: {f['message']}" for f in s["failed"][:25]]
            out.append("")
    return "\n".join(out)


def prepare(kits: list[dict]) -> None:
    """The subjects, each kit's clone, Inferno's registration and the validator (ready)."""
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    SUBJECTS.update(subjects())
    for kit in kits:  # clone first: the registration needs each kit's JWKS
        repo = WORK / kit["kit"]
        if not repo.exists():
            sh("git", "init", "-q", str(repo))
            sh("git", "-C", str(repo), "fetch", "-q", "--depth", "1",
               f"https://github.com/inferno-framework/{kit['kit']}.git", kit["ref"])
            sh("git", "-C", str(repo), "checkout", "-q", "FETCH_HEAD")
    register(kits)
    sh("docker", "rm", "-f", VALIDATOR, check=False, capture_output=True)
    # The kits ask the validator for their guides by a local path (igs/<file>.tgz, shipped in each
    # kit's lib/*/igs): their own compose mounts them at /app/igs, and so does this (item 11.3).
    igs = WORK / "validator-igs"
    igs.mkdir(parents=True, exist_ok=True)
    for kit in kits:
        for tgz in (WORK / kit["kit"] / "lib").glob("*/igs/*.tgz"):
            shutil.copyfile(tgz, igs / tgz.name)
    sh("docker", "run", "-d", "--name", VALIDATOR, "-p", "3500:3500", "-e", "SESSION_CACHE_DURATION=-1",
       "-v", f"{igs}:/app/igs:ro", VALIDATOR_IMAGE, capture_output=True)
    validator_ready()
    # Each guide loaded once before the kits run: the first request for a guide installs its
    # dependencies (up to a minute).
    for ig in sorted(f"igs/{t.name}" for t in igs.glob("*.tgz")):
        body = json.dumps({"cliContext": {"sv": "4.0.1", "igs": [ig], "locale": "en"}, "sessionId": None,
                           "filesToValidate": [{"fileName": "p.json", "fileType": "json",
                                                "fileContent": '{"resourceType": "Patient", "id": "p"}'}]})
        started = time.time()
        loaded = sh("curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-m", "600", "-X", "POST",
                    "-H", "Content-Type: application/json", "-d", body, "http://localhost:3500/validate",
                    check=False, capture_output=True).stdout
        print(f"validator: {ig} loaded, HTTP {loaded}, {time.time() - started:.0f} s", flush=True)


def validator_ready() -> None:
    for _ in range(90):  # the validator loads the core packages first (about a minute)
        probe = sh("curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "http://localhost:3500/validator/version",
                   check=False, capture_output=True).stdout
        if probe.startswith("2"):
            break
        time.sleep(5)
    print(f"validator: HTTP {probe}", flush=True)


def validator_state() -> str:
    """The validator container's state: status, whether the kernel killed it for memory, exit code."""
    return sh("docker", "inspect", "-f", "{{.State.Status}} oom_killed={{.State.OOMKilled}} exit={{.State.ExitCode}}",
              VALIDATOR, check=False, capture_output=True).stdout.strip() or "absent"


def validator_restart() -> str:
    """Restarted before each kit (item 11.3, close-out): the validator keeps every session it opens,
    each with its guides loaded, and grows until the kernel stops it beside the APIs (the kits then
    found nothing listening: "Connection failed to validator"). The guides' packages, installed by
    the warm-up, stay on the container's disk. Returns the state found before the restart."""
    before = validator_state()
    sh("docker", "restart", VALIDATOR, check=False, capture_output=True)
    validator_ready()
    return before


def teardown() -> None:
    logs = sh("docker", "logs", VALIDATOR, check=False, capture_output=True)
    (OUT / "validator.log").write_text((logs.stdout or "") + (logs.stderr or ""))
    sh("docker", "rm", "-f", VALIDATOR, check=False, capture_output=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kits", default="", help="comma-separated kit ids from kits.json (default: all)")
    args = ap.parse_args()
    kits = json.loads((HERE / "kits.json").read_text())
    if args.kits:
        kits = [k for k in kits if k["id"] in args.kits.split(",")]
    prepare(kits)
    summaries = []
    try:
        for kit in kits:
            print(f"[{time.strftime('%H:%M:%S')}] {kit['id']}: {kit['suite']}", flush=True)
            before = validator_restart()
            print(f"validator before {kit['id']}: {before}", flush=True)
            try:
                summaries.append(run_kit(kit, SUBJECTS))
                summaries[-1]["validator_before"] = before
                summaries[-1]["validator_after"] = validator_state()
            except Exception as e:  # noqa: BLE001 - one kit's failure is a result
                summaries.append({"id": kit["id"], "kit": kit["kit"], "ref": kit["ref"], "suite": kit["suite"],
                                  "guide": kit["guide"], "kit_versions": kit["kit_versions"],
                                  "project_version": kit["project_version"],
                                  "comparable": kit["project_version"] in kit["kit_versions"], "seconds": 0,
                                  "exit": None, "error": f"{type(e).__name__}: {e}"[:800], "tests": 0, "counts": {},
                                  "failed": []})
            print(json.dumps({k: summaries[-1][k] for k in ("tests", "counts", "seconds", "error")}), flush=True)
    finally:
        teardown()
    (OUT / "summary.json").write_text(json.dumps({"subjects": {k: v for k, v in SUBJECTS.items()
                                                               if "token" not in k and "refresh" not in k},
                                                  "kits": summaries}, indent=1))
    (OUT / "report.md").write_text(report(summaries))
    print((OUT / "report.md").read_text())


if __name__ == "__main__":
    main()
