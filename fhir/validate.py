"""Validate a sample of the legacy-derived FHIR resources with the official HL7 validator.

Takes a reproducible sample of the gold FHIR models and runs the HL7 FHIR
validator on it. The sample is the first N resources ordered by md5 of a seed
and the resource ID, so it does not depend on the physical row order, which
changes each time dbt rebuilds a table (a reservoir sample did). By default,
terminology is not checked (-tx n/a): the validator checks structure,
cardinality, data types, invariants and value sets it can expand locally, but
not whether codes such as CPT, ICD-10-CM or NDC exist in their code systems.
With --tx <url> (make fhir-validate-carin uses https://tx.fhir.org), a
terminology server checks the codes too. Codes of code systems the server does
not have (NUBC revenue codes, the NCPDP stub, the Source of Payment Typology)
are counted as unverified. The lakehouse checks every code, not a sample, in
gold.terminology_code_check. Warnings the data cannot remove (see
KNOWN_WARNINGS: CARIN's claim identifier type, tx.fhir.org's outdated NDC, and
three PDex/ATR binding conflicts) are counted apart as known warnings, with the
reason in the summary. One error in HRex itself, which the IG's own examples
also fail (KNOWN_ERRORS), is counted apart the same way.

Two modes:

  default          base FHIR R4 (4.0.1): one file per resource, with meta.profile
                   removed from the exported copy so that only the base
                   specification applies (the CARIN package is loaded only for
                   the definitions of its code systems). Writes
                   data/fhir_validation/.
  --ig carin-bb    the CARIN Blue Button IG (STU 2.1.0, the version CMS
                   recommends for the Patient Access API), against the profile
                   each resource declares. Each ExplanationOfBenefit profile, and
                   the PBM claims, are sampled on their own. Every sampled resource is written as a
                   collection Bundle together with the resources it references
                   (Patient, Coverage, Organization), so the validator resolves
                   the references and checks the referenced resources against
                   the target profiles too. Writes data/fhir_validation_carin-bb/.
  --ig pdex        the Da Vinci PDex IG (STU 2.1.0), against the Prior
                   Authorization profile: one sample per decision (approved,
                   denied, pending), in Bundles as above, so the Coverage is
                   checked against Da Vinci HRex and the references against
                   US Core. Writes data/fhir_validation_pdex/.
  --ig provider-access
                   the data of the Provider Access and Payer-to-Payer APIs: the
                   claims without financial data against the CARIN Blue Button
                   2.1.0 Basis profiles (one sample per profile, and the PBM
                   claims), the attribution lists against the PDex Provider Group
                   profile and the opt-outs against the PDex Provider Access
                   Consent profile (in force and ended), in Bundles as above.
                   Writes data/fhir_validation_provider-access/.
  --ig payer-to-payer
                   the $bulk-member-match request and response that make
                   fhir-provider-api-check saved (data/fhir_provider_api/messages/),
                   against the PDex multi-member-match Parameters profiles, so the
                   HRex demographics, coverages and consents of the request and
                   the match groups of the response are checked too. Writes
                   data/fhir_validation_payer-to-payer/.
  --ig prior-auth  the prior authorization exchange that make fhir-prior-auth-check
                   saved (data/fhir_prior_auth/messages/): the CRD order with its
                   coverage information, the DTR questionnaire package and answers,
                   the PAS request, responses (approved and pended), inquiry and
                   inquiry response, the PAS Subscription and a notification, against
                   Da Vinci CRD, DTR and PAS 2.1.0 (the questionnaires the answers
                   follow are loaded from data/fhir_prior_auth/definitions/). Writes
                   data/fhir_validation_prior-auth/.

Usage (from the repository root, Java 17+ required):
    python fhir/validate.py                 # base FHIR R4
    python fhir/validate.py --sample 50
    python fhir/validate.py --ig carin-bb   # CARIN Blue Button 2.1.0
    python fhir/validate.py --ig carin-bb --tx https://tx.fhir.org   # with terminology
    python fhir/validate.py --ig pdex --tx https://tx.fhir.org        # PDex prior authorizations
    python fhir/validate.py --ig carin-bb pdex provider-access payer-to-payer prior-auth --tx https://tx.fhir.org
                                            # all five in one validator run (make fhir-validate-all)

Exits with status 1 if any sample has an error, if a sample is empty, or (with
--ig) if a sampled resource references a resource that is not exported.
Warnings do not fail the run.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / d) for d in ("ingestion", "scripts")]
import lakehouse  # noqa: E402
import tx_proxy  # noqa: E402

VALIDATOR_VERSION = "6.10.4"
VALIDATOR_URL = ("https://github.com/hapifhir/org.hl7.fhir.core/releases/download/"
                 f"{VALIDATOR_VERSION}/validator_cli.jar")
VALIDATOR_JAR = Path(f"tools/validator_cli-{VALIDATOR_VERSION}.jar")
# As GitHub states it for the release's file.
VALIDATOR_SHA256 = "1106b9d58f9e363e47bea7c4fc065841e5fc91fe9d062775c3bfdd212bd653cc"
# The system of the container it runs in without network: Java comes from outside it.
VALIDATOR_SYSTEM = "python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"
OUT_DIR = Path("data/fhir_validation")
MODELS = {
    "Patient": "gold.fhir_patient",
    "Coverage": "gold.fhir_coverage",
    "ExplanationOfBenefit": "gold.fhir_explanation_of_benefit",
    "Organization": "gold.fhir_organization",
    "PriorAuthorization": "gold.fhir_prior_authorization",   # ExplanationOfBenefit, use = preauthorization
    # Provider Access and Payer-to-Payer APIs.
    "Basis": "gold.fhir_explanation_of_benefit_basis",       # ExplanationOfBenefit without financial data
    "ProviderGroup": "gold.fhir_provider_group",              # Group (attribution list)
    "ProviderConsent": "gold.fhir_provider_consent",          # Consent (opt-out)
}
# Base-mode samples (kept as they were before Organization existed).
BASE_SAMPLES = {t: None for t in ("Patient", "Coverage", "ExplanationOfBenefit")}

CARIN_PACKAGE = "hl7.fhir.us.carin-bb#2.1.0"
CARIN = "http://hl7.org/fhir/us/carin-bb/StructureDefinition/"


def declares(profile: str) -> str:
    return f"resource->>'$.meta.profile[0]' = '{CARIN}{profile}|2.1.0'"


# label -> SQL condition on the gold table that selects the sample's population
# (None: every resource of the type). PBM claims (IDs starting with PBM) are a
# sample of their own, so the legacy pharmacy sample stays the same.
CARIN_SAMPLES = {
    "Patient": None,
    "Coverage": None,
    "Organization": None,
    "ExplanationOfBenefit.professional": declares("C4BB-ExplanationOfBenefit-Professional-NonClinician"),
    "ExplanationOfBenefit.inpatient": declares("C4BB-ExplanationOfBenefit-Inpatient-Institutional"),
    "ExplanationOfBenefit.outpatient": declares("C4BB-ExplanationOfBenefit-Outpatient-Institutional"),
    "ExplanationOfBenefit.pharmacy": declares("C4BB-ExplanationOfBenefit-Pharmacy") + " AND id NOT LIKE 'PBM%'",
    "ExplanationOfBenefit.pbm": "id LIKE 'PBM%'",
}
PDEX_PACKAGE = "hl7.fhir.us.davinci-pdex#2.1.0"
REVIEW_ACTION = ("json_extract_string(resource, "
                 "'$.item[0].adjudication[0].extension[0].extension[0].valueCodeableConcept.coding[0].code')")
# One sample per decision (A1 approved, A3 denied, A4 pending: X12 306 review action codes).
PDEX_SAMPLES = {
    "PriorAuthorization.approved": f"{REVIEW_ACTION} = 'A1'",
    "PriorAuthorization.denied": f"{REVIEW_ACTION} = 'A3'",
    "PriorAuthorization.pending": f"{REVIEW_ACTION} = 'A4'",
}

def declares_basis(profile: str) -> str:
    return declares(f"{profile}-Basis")


# The data of the Provider Access (and Payer-to-Payer) API: the claims without
# financial data against the CARIN Basis profiles, one sample per profile and the
# PBM claims apart, and the attribution lists and opt-outs against PDex. Both
# packages are loaded.
PROVIDER_ACCESS_SAMPLES = {
    "Basis.professional": declares_basis("C4BB-ExplanationOfBenefit-Professional-NonClinician"),
    "Basis.inpatient": declares_basis("C4BB-ExplanationOfBenefit-Inpatient-Institutional"),
    "Basis.outpatient": declares_basis("C4BB-ExplanationOfBenefit-Outpatient-Institutional"),
    "Basis.pharmacy": declares_basis("C4BB-ExplanationOfBenefit-Pharmacy") + " AND id NOT LIKE 'PBM%'",
    "Basis.pbm": "id LIKE 'PBM%'",
    "ProviderGroup": None,
    "ProviderConsent.active": "end_date IS NULL",
    "ProviderConsent.ended": "end_date IS NOT NULL",
}
# The Payer-to-Payer messages are not in gold: make fhir-provider-api-check writes
# the $bulk-member-match request it sends (as a new payer would) and the response
# of the gateway. Label -> file in that directory.
MESSAGES_DIR = Path("data/fhir_provider_api/messages")
PAYER_TO_PAYER_FILES = {
    "MatchRequest": "bulk-member-match-in.json",
    "MatchResponse": "bulk-member-match-out.json",
    # Item 9.2: a match group with one member revoked by the new payer, and a member's
    # revocation received by this payer (Consent, base R4).
    "MatchGroupMemberRevoked": "match-group-member-revoked.json",
    "MemberRevocation": "p2p-revocation-consent.json",
}
# The prior authorization exchange (Da Vinci CRD, DTR, PAS 2.1.0), as make
# fhir-prior-auth-check saved it; the questionnaires come from the payer's DTR
# package and are loaded as definitions.
PRIOR_AUTH_DIR = Path("data/fhir_prior_auth")
PRIOR_AUTH_FILES = {
    "CrdOrder": "crd-order.json",
    "DtrPackage": "dtr-questionnaire-package-out.json",
    "DtrResponse": "dtr-questionnaire-response.json",
    "PasRequest": "pas-submit-in.json",
    "PasApproved": "pas-submit-out-approved.json",
    "PasPended": "pas-submit-out-pended.json",
    "PasInquiry": "pas-inquire-in.json",
    "PasInquiryResponse": "pas-inquire-out.json",
    "PasSubscription": "pas-subscription.json",
    "PasNotification": "pas-notification.json",
}
PAS_PACKAGES = ["hl7.fhir.us.davinci-pas#2.1.0", "hl7.fhir.us.davinci-crd#2.1.0", "hl7.fhir.us.davinci-dtr#2.1.0",
                str(PRIOR_AUTH_DIR / "definitions")]
IGS = {"carin-bb": ([CARIN_PACKAGE], CARIN_SAMPLES), "pdex": ([PDEX_PACKAGE], PDEX_SAMPLES),
       "provider-access": ([CARIN_PACKAGE, PDEX_PACKAGE], PROVIDER_ACCESS_SAMPLES),
       "payer-to-payer": ([PDEX_PACKAGE], PAYER_TO_PAYER_FILES),
       "prior-auth": (PAS_PACKAGES, PRIOR_AUTH_FILES)}
MESSAGE_DIRS = {"payer-to-payer": (MESSAGES_DIR, "make fhir-provider-api-check"),
                "prior-auth": (PRIOR_AUTH_DIR / "messages", "make fhir-prior-auth-check")}
BUNDLE_BASE = "https://payer-data-readiness.example/fhir/"
SAMPLE_SEED = 42
# Code systems whose content is not distributed (the terminology package has
# only a stub, and tx.fhir.org does not have it either: NUBC is licensed, and
# the Source of Payment Typology of Coverage.type is published by NAHDO with
# content not-present).
# Without a terminology server (-tx n/a) the validator reports their codes as
# errors although nothing is wrong with them; with tx.fhir.org the same codes
# get a warning ("could not be found, so the code cannot be validated"). Both
# are counted as terminology_unverified instead.
UNDISTRIBUTED_CODE_SYSTEMS = {
    "http://terminology.hl7.org/CodeSystem/NCPDPDispensedAsWrittenOrProductSelectionCode",
    "https://www.nubc.org/CodeSystem/RevenueCodes",
    "https://nahdo.org/sopt",
    # X12 306, the review action code of the PDex prior authorizations: X12 code
    # lists are licensed and no package or terminology server here has them. The
    # others are the X12 codes Da Vinci PAS requires: entity identifier (98),
    # service type (1365), request type (1525), certification type (1322) and
    # individual relationship (1069).
    "https://codesystem.x12.org/005010/306",
    "https://codesystem.x12.org/005010/98",
    "https://codesystem.x12.org/005010/1365",
    "https://codesystem.x12.org/005010/1525",
    "https://codesystem.x12.org/005010/1322",
    "https://codesystem.x12.org/005010/1069",
}
# Value sets in the same situation (the validator reports them as not found).
UNDISTRIBUTED_VALUE_SET_PREFIXES = ("https://valueset.x12.org/",)
# Since 2026-12 tx.fhir.org answers some of these code systems differently: it
# names a version (NUBC 1.0.0), reports each code as unknown in it, and adds an
# information issue that the code system "could not be resolved"; the required
# binding then fails on the same codes. Those two errors count as unverified only
# when the same outcome has that information issue for the code system, and the
# binding error only when every code it lists is from such a code system.
UNRESOLVED_CODE_SYSTEM = re.compile(r"A usable code system with URL (\S+?)(?:\|\S*)? could not be resolved")
UNKNOWN_CODE = re.compile(r"Unknown code '[^']*' in the CodeSystem '([^']+)'")
BINDING_CODES = re.compile(r"None of the codings provided are in the value set .*\(codes = ([^)]*)\)$")


def unresolved_code_systems(oo: dict) -> set[str]:
    """The undistributed code systems the terminology server said it could not resolve."""
    found = set()
    for issue in oo.get("issue", []):
        text = issue.get("details", {}).get("text") or issue.get("diagnostics", "")
        found.update(m.group(1) for m in UNRESOLVED_CODE_SYSTEM.finditer(text))
    return found & UNDISTRIBUTED_CODE_SYSTEMS


def is_undistributed(text: str, unresolved: set[str]) -> bool:
    """Whether an issue only says that a code of an undistributed code system could not be checked."""
    if any(f"CodeSystem '{cs}'" in text and "could not be found" in text for cs in UNDISTRIBUTED_CODE_SYSTEMS):
        return True
    if any(f"ValueSet '{vs}" in text and "not found" in text for vs in UNDISTRIBUTED_VALUE_SET_PREFIXES):
        return True
    if (m := UNKNOWN_CODE.search(text)) and m.group(1) in unresolved:
        return True
    if m := BINDING_CODES.search(text):
        systems = {c.strip().rpartition("#")[0] for c in m.group(1).split(",")}
        return bool(systems) and systems <= unresolved
    return False
# Warnings that the data cannot remove, each with the reason. They are counted
# apart (known_warnings), listed in the summary, and never cover an error.
KNOWN_WARNINGS = {
    # CARIN requires these identifier types: uc (unique claim ID) on an EOB, MB
    # (member number) on a Patient's member ID. The base FHIR IdentifierType value
    # set (extensible) has no code for either, so the validator warns where the
    # base binding applies, as it does on CARIN's own examples.
    "ig_required_identifier_type": (
        lambda text, where: "value set 'IdentifierType'" in text
                            and ("C4BBIdentifierType#uc" in text or "v2-0203#MB)" in text),
        "CARIN requires the identifier types uc (claim) and MB (member), and the HRex member match uses MB too; the "
        "base IdentifierType value set has no code for a claim or member number"),
    # tx.fhir.org serves the NDC as of 2021-11-01 and marks every code in it inactive,
    # including products still marketed; gold.terminology_code_check checks the
    # NDCs against the FDA's current NDC Directory instead.
    "tx_ndc_snapshot": (
        lambda text, where: "has a status of inactive" in text and "productOrService" in where
                            and re.search(r"concept '\d{11}'", text) is not None,
        "tx.fhir.org's NDC is a 2021-11-01 snapshot that marks every code inactive; the lakehouse "
        "checks NDCs against the current FDA NDC Directory"),
    # Da Vinci PDex (Provider Access Consent) and HRex (Consent) fix the role of the
    # disclosing actor to provenance-participant-type#performer; the base Consent
    # binds the role (extensible) to SecurityRoleType, which has no such code.
    "pdex_consent_actor_role": (
        lambda text, where: "value set 'SecurityRoleType'" in text and "provenance-participant-type#performer" in text,
        "PDex and HRex fix the Consent source actor role to provenance-participant-type#performer; the base "
        "SecurityRoleType value set has no such code"),
    # Da Vinci PDex fixes the characteristic code of its Provider Group to
    # PdexMemberAttributionCS#pdexprovidergroup; the ATR Group it derives from binds
    # it (extensible) to the DaVinci Group Characteristic value set, which lacks it.
    "pdex_group_characteristic": (
        lambda text, where: "value set 'DaVinci Group Characteristic'" in text and "characteristic" in where,
        "PDex fixes the Provider Group characteristic to pdexprovidergroup; the ATR value set it derives from "
        "has no such code"),
    # The ATR coverage reference extension allows a US Core 7.0.0 Coverage or an ATR
    # Coverage; the Coverage conforms to both, and the validator notes that it
    # cannot tell which one was meant.
    "atr_coverage_reference_profiles": (
        lambda text, where: "Found multiple matching profiles for Coverage/" in text
                            and "atr-coverage" in text and "us-core-coverage" in text,
        "the Coverage conforms to both profiles the ATR coverage reference allows (US Core 7.0.0 and ATR), "
        "and the validator notes the ambiguity"),
    # The Subscriptions R4 Backport binds the notification type of its status
    # Parameters to the R5 value set subscription-notification-type, which no R4
    # package has (tx.fhir.org neither); the codes are the backport's own.
    "backport_notification_type": (
        lambda text, where: "ValueSet 'http://hl7.org/fhir/ValueSet/subscription-notification-type' not found" in text,
        "the Subscriptions R4 Backport binds the notification type to an R5 value set that no R4 package or "
        "tx.fhir.org has"),
}


# Errors in the IGs themselves, which no conforming resource can avoid: the IG's
# own examples fail the same way. Matched as narrowly as the warnings above,
# counted apart (known_errors) with the reason, and they do not fail the run;
# any other error does.
KNOWN_ERRORS = {
    # HRex 1.1.0 binds Consent.policy.uri (required) to a value set whose only two
    # codes are HTML page anchors (...hrex-consent.html#regular and #sensitive);
    # the validator looks URLs under hl7.org/fhir up as definitions and finds none.
    # The PDex 2.1.0 and HRex examples fail with the same error.
    "hrex_consent_policy_uri": (
        lambda text, where: where.endswith(".policy[0].uri") and "No definition could be found for URL value" in text
                            and re.search(r"'http://hl7\.org/fhir/us/davinci-hrex/StructureDefinition-hrex-consent"
                                          r"\.html#(regular|sensitive)'", text) is not None,
        "HRex 1.1.0 requires Consent.policy.uri to be one of two HTML page anchors (#regular, #sensitive), which the "
        "validator cannot resolve as definitions; the IG's own examples fail the same way"),
}


def verify_validator(jar: Path = VALIDATOR_JAR) -> None:
    with jar.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != VALIDATOR_SHA256:
            raise SystemExit(f"{jar} is not the validator {VALIDATOR_VERSION}: another digest. Remove it to download it again")


def download_validator() -> None:
    if VALIDATOR_JAR.exists():
        verify_validator()
        return
    VALIDATOR_JAR.parent.mkdir(parents=True, exist_ok=True)
    partial = VALIDATOR_JAR.with_suffix(".tmp")
    print(f"Downloading HL7 FHIR validator {VALIDATOR_VERSION} ...")
    with urllib.request.urlopen(VALIDATOR_URL) as resp, partial.open("wb") as f:
        shutil.copyfileobj(resp, f)
    verify_validator(partial)
    partial.rename(VALIDATOR_JAR)


def references(node) -> list[str]:
    """Relative references ('Type/id') anywhere in a resource."""
    if isinstance(node, dict):
        found = [node["reference"]] if isinstance(node.get("reference"), str) else []
        return found + [r for v in node.values() for r in references(v)]
    if isinstance(node, list):
        return [r for v in node for r in references(v)]
    return []


def bundle_with_references(con, focal: dict) -> tuple[dict, list[str]]:
    """A collection Bundle (the focal resource first, then everything it references,
    transitively) and the references that point to no exported resource. The
    validator does not report those as errors, so they are counted separately."""
    entries, seen, queue, unresolved = [], set(), [focal], []
    while queue:
        doc = queue.pop(0)
        key = f"{doc['resourceType']}/{doc['id']}"
        if key in seen:
            continue
        seen.add(key)
        entries.append({"fullUrl": BUNDLE_BASE + key, "resource": doc})
        for ref in references(doc):
            rtype, _, rid = ref.partition("/")
            if ref in seen:
                continue
            row = (con.execute(f"SELECT resource FROM {MODELS[rtype]} WHERE id = ?", [rid]).fetchall()
                   if rtype in MODELS else None)
            if row:
                queue.append(json.loads(row[0][0]))
            else:
                unresolved.append(f"{key} -> {ref}")
    bundle = {"resourceType": "Bundle", "id": re.sub(r"[^A-Za-z0-9.-]", "-", focal["id"]),
              "type": "collection", "entry": entries}
    return bundle, unresolved


def export_sample(sample: int, samples: dict, bundles: bool, input_dir: Path) -> tuple[dict, dict]:
    """Write each sample as one file per resource, named <label>-<id>.json.

    The label is a resource type, or ExplanationOfBenefit.<sample> for a sample
    restricted by a condition (a declared profile, or the PBM claims). With bundles, each file is a Bundle
    holding the resource and what it references; without, meta.profile is removed.
    """
    shutil.rmtree(input_dir, ignore_errors=True)
    input_dir.mkdir(parents=True)
    con = lakehouse.connect(read_only=True)
    counts, unresolved = {}, {}
    try:
        for label, condition in samples.items():
            source = MODELS[label.partition(".")[0]]
            if condition:
                source = f"(SELECT * FROM {source} WHERE {condition})"
            rows = con.execute(
                f"SELECT id, resource FROM {source} ORDER BY md5('{SAMPLE_SEED}:' || id) LIMIT {sample}"
            ).fetchall()
            for rid, resource in rows:
                doc = json.loads(resource)
                if bundles:
                    doc, missing = bundle_with_references(con, doc)
                    unresolved.setdefault(label, []).extend(missing)
                else:
                    doc.get("meta", {}).pop("profile", None)
                (input_dir / f"{label}-{rid}.json").write_text(json.dumps(doc))
            counts[label] = len(rows)
    finally:
        con.close()
    return counts, unresolved


def copy_messages(files: dict, input_dir: Path, mode: str) -> tuple[dict, dict]:
    """Messages a check saved, as they are (they declare their profiles)."""
    source, producer = MESSAGE_DIRS[mode]
    shutil.rmtree(input_dir, ignore_errors=True)
    input_dir.mkdir(parents=True)
    missing = [name for name in files.values() if not (source / name).exists()]
    if missing:
        raise SystemExit(f"Missing {missing} in {source}: run {producer} first")
    for label, name in files.items():
        shutil.copy(source / name, input_dir / f"{label}-{name}")
    return {label: 1 for label in files}, {}


def isolation(work_dir: Path, tx: str) -> list[str]:
    """Java in a container without network: it sees its JAR, data/ and the FHIR packages already in ~/.fhir/packages, and
    can write only in WORK_DIR and in the packages' own indexes. For the CI (FHIR_VALIDATOR_ISOLATED=1). The image only
    gives a system: Java is the one of JAVA_HOME. With tx.fhir.org, it reaches the socket of scripts/tx_proxy.py
    (FHIR_TX_PROXY, its directory), which takes questions about codes and nothing else."""
    proxy = os.environ.get("FHIR_TX_PROXY")
    if tx != "n/a" and (tx != tx_proxy.SERVER or not proxy):
        raise SystemExit(f"Without network there is no terminology server but {tx_proxy.SERVER}, through FHIR_TX_PROXY: or use --tx n/a (FHIR_TX=n/a)")
    java, root, home = Path(os.environ["JAVA_HOME"]).resolve(), Path.cwd(), Path.home() / ".fhir"
    # The validator's own switch too: a missing package is then an error that says so, not a failed download. The switch
    # covers the container's own address as well, so for the questions about codes it is that one address that is allowed.
    settings = {"prohibitNetworkAccess": True} if tx == "n/a" else {"ignoreDefaultPackageServers": True, "servers": [
        {"url": tx_proxy.LOCAL, "type": "fhir", "authenticationType": "none", "allowHttp": True, "allowPrivateNetwork": True}]}
    (home / "fhir-settings.json").write_text(json.dumps(settings) + "\n")
    mounts = [f"type=bind,src={java},dst=/java,readonly", f"type=bind,src={root / 'tools'},dst=/work/tools,readonly",
              f"type=bind,src={root / 'data'},dst=/work/data,readonly", f"type=bind,src={(root / work_dir).resolve()},dst=/work/{work_dir}",
              f"type=bind,src={home},dst=/home/validator/.fhir"]
    # Loading the packages is one thread that reads all of what is loaded, again and again: large pages make that faster.
    program = ["/java/bin/java"]
    if tx != "n/a":
        mounts += [f"type=bind,src={Path(proxy).resolve() / 'tx.sock'},dst=/tx/tx.sock", f"type=bind,src={Path(tx_proxy.__file__).resolve()},dst=/tx/tx_proxy.py,readonly"]
        program = ["python", "-I", "/tx/tx_proxy.py", "relay", "/tx/tx.sock", *program]
    return ["docker", "run", "--rm", "--init", "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}", "--cpus", "4", "--memory", "7g",
            "--memory-swap", "7g", "--pids-limit", "512", "--tmpfs", "/tmp:size=1g", *(a for m in mounts for a in ("--mount", m)),
            "--env", "HOME=/home/validator", "--workdir", "/work", "--entrypoint", program[0], VALIDATOR_SYSTEM,
            *program[1:], "-Xmx5g", "-XX:+UseParallelGC", "-XX:+UseTransparentHugePages", "-Duser.home=/home/validator"]


# The validator opens a session with the terminology server before it reads anything. If the server does not answer then, the whole run
# is made again, after these seconds: twice at the most. Any other failure is not repeated.
SESSION_WAITS = (20, 60)
SLOW = 10_000   # milliseconds. The validator gives up before the proxy does: an answer that took longer may have come too late.


def session_not_opened(log: str, asked: list[dict]) -> bool:
    """Whether a run that left no result stopped at the server's description of itself, for want of an answer, and before any
    question about a code. ASKED is what the proxy wrote down of it: both have to say so."""
    return "getCapabilitiesStatement" in log and all(
        r["outcome"] == "unavailable" and not r.get("codes") or r["outcome"] == "answered" and not r.get("systems") and r["ms"] > SLOW for r in asked)


def run_validator(sources: list[Path], work_dir: Path, extra_args: list[str] = (), tx: str = "n/a", log: Path | None = None) -> tuple[dict, list[dict]]:
    """The validator's results, and what it asked the terminology server in the run that gave them (LOG is the proxy's)."""
    # -clear-tx-cache: the validator caches terminology answers between runs, so
    # without it an offline run would reuse codes checked by an earlier online one,
    # and an online run answers from what the server said last time.
    output = work_dir / "results.json"
    output.unlink(missing_ok=True)
    isolated = os.environ.get("FHIR_VALIDATOR_ISOLATED") == "1"
    cmd = [*(isolation(work_dir, tx) if isolated else ["java"]), "-jar", str(VALIDATOR_JAR), *map(str, sources),
           "-version", "4.0.1", "-tx", tx_proxy.LOCAL if isolated and tx != "n/a" else tx, "-clear-tx-cache", *extra_args, "-output", str(output)]
    print("Running:", " ".join(cmd))
    for wait in (*SESSION_WAITS, None):
        before, began = len(tx_proxy.lines(log)) if log else 0, time.time()
        proc = subprocess.run(cmd, capture_output=True, text=True)
        said = proc.stdout + proc.stderr
        (work_dir / "validator.log").write_text(said)
        # The proxy may still write down a question of the run before.
        asked = [r for r in tx_proxy.lines(log)[before:] if r.get("asked", began) >= began - 0.01] if log else []
        if output.exists():
            return json.loads(output.read_text()), asked
        outside = log is not None and session_not_opened(said, asked)
        if wait is None or not outside:
            why = f"; the terminology server did not answer: {tx_proxy.coverage(asked)['why']}" if outside else ""
            raise SystemExit(f"Validator produced no output (exit {proc.returncode}); see {work_dir / 'validator.log'}{why}")
        print(f"The terminology server did not open the session: nothing was validated. All of it again in {wait} s")
        time.sleep(wait)


def outcomes_of(results: dict) -> list[dict]:
    """One OperationOutcome per file (a Bundle of them when several files were validated)."""
    if results.get("resourceType") == "Bundle":
        return [e["resource"] for e in results.get("entry", [])]
    return [results]


def source_file(oo: dict) -> Path:
    return Path(next((ext.get("valueString", "") for ext in oo.get("extension", [])
                      if ext.get("url", "").endswith("operationoutcome-file")), ""))


def summarize(outcomes: list[dict], counts: dict, unresolved: dict, out_dir: Path, ig: str | None = None,
              top: int = 15, tx: str = "n/a", packages_loaded: list[str] = (), coverage: dict | None = None) -> dict:
    per_type = {t: Counter() for t in counts}
    messages = Counter()
    known_counts = Counter()
    for oo in outcomes:
        rtype = source_file(oo).name.split("-", 1)[0]
        files_with_errors = False
        unresolved_cs = unresolved_code_systems(oo)
        for issue in oo.get("issue", []):
            severity = issue.get("severity")
            text = issue.get("details", {}).get("text") or issue.get("diagnostics", "")
            undistributed = is_undistributed(text, unresolved_cs)
            if severity in ("error", "warning") and undistributed:
                per_type.setdefault(rtype, Counter())["terminology_unverified"] += 1
                continue
            where_raw = (issue.get("expression") or issue.get("location") or [""])[0]
            known_error = next((k for k, (match, _) in KNOWN_ERRORS.items()
                                if severity == "error" and match(text, re.sub(r"/\*[^*]*\*/", "", where_raw))), None)
            if known_error:
                per_type.setdefault(rtype, Counter())["known_errors"] += 1
                known_counts[known_error] += 1
                continue
            known = next((k for k, (match, _) in KNOWN_WARNINGS.items()
                          if severity == "warning" and match(text, where_raw)), None)
            if known:
                per_type.setdefault(rtype, Counter())["known_warnings"] += 1
                known_counts[known] += 1
                continue
            if severity in ("fatal", "error"):
                files_with_errors = True
            if severity in ("fatal", "error", "warning"):
                per_type.setdefault(rtype, Counter())[severity if severity != "fatal" else "error"] += 1
                where = re.sub(r"\[\d+\]", "[n]", re.sub(r"/\*[^*]*\*/", "", (issue.get("expression") or [""])[0]))
                messages[(rtype, severity, f"{where}: {text}"[:260] if where else text[:200])] += 1
        per_type.setdefault(rtype, Counter())["resources_with_errors"] += files_with_errors

    summary = {
        "validator": VALIDATOR_VERSION,
        "fhir_version": "4.0.1",
        "implementation_guide": ig,
        "packages_loaded": list(packages_loaded),
        # Of the whole validator run. An answer that did not come is not a code that was checked.
        "terminology_checked": tx != "n/a" and (coverage is None or coverage["complete"]),
        "terminology_server": None if tx == "n/a" else tx,
        "terminology_coverage": coverage,
        "by_resource": {t: {"validated": counts.get(t, 0),
                            "resources_with_errors": per_type[t]["resources_with_errors"],
                            "errors": per_type[t]["error"],
                            "warnings": per_type[t]["warning"],
                            "terminology_unverified": per_type[t]["terminology_unverified"],
                            "known_warnings": per_type[t]["known_warnings"],
                            "known_errors": per_type[t]["known_errors"],
                            "unresolved_references": len(unresolved.get(t, []))} for t in counts},
        "unresolved_references": {t: refs[:20] for t, refs in unresolved.items() if refs},
        "undistributed_code_systems": sorted(UNDISTRIBUTED_CODE_SYSTEMS),
        "known_warnings": {k: {"count": known_counts[k], "reason": reason}
                           for k, (_, reason) in KNOWN_WARNINGS.items()},
        "known_errors": {k: {"count": known_counts[k], "reason": reason}
                         for k, (_, reason) in KNOWN_ERRORS.items()},
        "top_messages": [{"resource": r, "severity": s, "message": m, "count": n}
                         for (r, s, m), n in messages.most_common(top)],
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def report(summary: dict, out_dir: Path) -> list[str]:
    """Print a summary; return why it fails (empty if it passes)."""
    width = max(map(len, summary["by_resource"])) + 1
    print(f"\n{'Resource':{width}} {'Validated':>9} {'With errors':>11} {'Errors':>7} {'Warnings':>8} "
          f"{'Tx unverified':>13} {'Known':>6} {'Known err':>9}")
    for t, s in summary["by_resource"].items():
        print(f"{t:{width}} {s['validated']:>9} {s['resources_with_errors']:>11} {s['errors']:>7} {s['warnings']:>8} "
              f"{s['terminology_unverified']:>13} {s['known_warnings']:>6} {s['known_errors']:>9}")
    for k, v in summary["known_warnings"].items():
        print(f"  known warning {k}: {v['count']} ({v['reason']})")
    for k, v in summary["known_errors"].items():
        print(f"  known IG error {k}: {v['count']} ({v['reason']})")
    for m in summary["top_messages"]:
        print(f"  [{m['severity']}] {m['resource']} x{m['count']}: {m['message']}")
    print(f"\nSummary written to {out_dir / 'summary.json'}")
    if coverage := summary["terminology_coverage"]:
        print(f"Terminology: {coverage['requests']} requests, {coverage['answered']} answered, {coverage['unavailable']} without an answer, "
              f"{coverage['refused']} refused, {coverage['server_errors']} errors of the server")
        for system, n in coverage["codes_by_system"].items():
            print(f"  {system}: {', '.join(f'{v} {k}' for k, v in n.items())}")
        if not coverage["complete"]:
            print(f"  Not complete: {coverage['why']}")

    empty = [t for t, s in summary["by_resource"].items() if s["validated"] == 0]
    failing = [t for t, s in summary["by_resource"].items() if s["resources_with_errors"]]
    dangling = [t for t, s in summary["by_resource"].items() if s["unresolved_references"]]
    problems = [f"no resources for {empty or '-'}; errors in {failing or '-'}; unresolved references in {dangling or '-'}"] if empty or failing or dangling else []
    if coverage and not coverage["complete"]:
        problems.append("the codes were not all checked by the terminology server")
    return problems


def selftest() -> None:
    """The terminology classification above, on the messages tx.fhir.org gives (no validator run)."""
    nubc = "https://www.nubc.org/CodeSystem/RevenueCodes"
    info = {"severity": "information",
            "details": {"text": f"[x]: A usable code system with URL {nubc}|1.0.0 could not be resolved.; X-Request-Id: y"}}
    unknown = f"Unknown code '0450' in the CodeSystem '{nubc}' version '1.0.0'"
    binding = ("None of the codings provided are in the value set 'NUBC Revenue Codes Value Set' "
               "(http://hl7.org/fhir/us/carin-bb/ValueSet/AHANUBCRevenueCodes|2.1.0), and a coding from this "
               "value set is required) (codes = {})")
    unresolved = unresolved_code_systems({"issue": [info]})
    checks = {
        "the server's information issue names the code system": unresolved == {nubc},
        "an unresolved code system's unknown code is unverified": is_undistributed(unknown, unresolved),
        "its required binding failing on its codes is unverified": is_undistributed(binding.format(f"{nubc}#0450"), unresolved),
        "the older message (could not be found) is unverified": is_undistributed(
            f"A definition for CodeSystem '{nubc}' could not be found, so the code cannot be validated", set()),
        "an unknown code without the information issue is an error": not is_undistributed(unknown, set()),
        "an unknown code of another code system is an error": not is_undistributed(
            "Unknown code 'Z99.999' in the CodeSystem 'http://hl7.org/fhir/sid/icd-10-cm' version '2024'", unresolved),
        "a binding failing on a code of another code system too is an error": not is_undistributed(
            binding.format(f"{nubc}#0450, http://loinc.org#1-8"), unresolved),
        "a distributed code system the server cannot resolve is not trusted": unresolved_code_systems(
            {"issue": [{"details": {"text": "A usable code system with URL http://loinc.org|2.7 could not be resolved."}}]}) == set(),
    }
    for name, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    failed = [n for n, ok in checks.items() if not ok]
    print(f"{len(checks) - len(failed)} of {len(checks)} checks passed")
    raise SystemExit(1 if failed else 0)


def main() -> None:
    if sys.argv[1:] == ["selftest"]:
        selftest()
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", type=int, help="resources per sample (default 200, 20 for provider-access)")
    ap.add_argument("--ig", nargs="+", choices=sorted(IGS),
                    help=f"validate against an IG ({CARIN_PACKAGE}, {PDEX_PACKAGE}, or both for provider-access); "
                         "several modes are validated in one validator run, with every package they need loaded")
    ap.add_argument("--top", type=int, default=15, help="most frequent messages to report")
    ap.add_argument("--tx", default="n/a", help="terminology server (default n/a: codes not checked)")
    ap.add_argument("--verify-jar", action="store_true", help="only check the validator already in tools/, if there is one")
    args = ap.parse_args()
    if args.verify_jar:
        if VALIDATOR_JAR.exists():
            verify_validator()
        return
    download_validator()
    modes = args.ig or [None]
    out_dirs = {m: Path(f"data/fhir_validation_{m}") if m else OUT_DIR for m in modes}
    # One mode: its input in <out>/input, as before. Several: each mode's input in
    # data/fhir_validation_combined/input/<mode>/, one validator run over all of
    # them (loading the packages, not validating, takes most of a run), and the
    # results split back by input directory, one summary per mode.
    combined = len(modes) > 1
    work_dir = Path("data/fhir_validation_combined") if combined else out_dirs[modes[0]]
    inputs, counts, unresolved, packages = {}, {}, {}, []
    for m in modes:
        input_dir = work_dir / "input" / m if combined else work_dir / "input"
        inputs[m] = input_dir
        mode_packages, samples = IGS[m] if m else ([CARIN_PACKAGE], BASE_SAMPLES)
        packages += [p for p in mode_packages if p not in packages]
        if m in MESSAGE_DIRS:
            counts[m], unresolved[m] = copy_messages(samples, input_dir, m)
        else:
            sample = args.sample or (20 if m == "provider-access" else 200)
            counts[m], unresolved[m] = export_sample(sample, samples, bundles=bool(m), input_dir=input_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    # The base mode loads the CARIN package too, but only as definitions (its code
    # systems): the exported copies carry no meta.profile, so no profile applies.
    extra = [arg for package in packages for arg in ("-ig", package)]
    log = Path(os.environ["FHIR_TX_PROXY"]) / "requests.jsonl" if args.tx != "n/a" and os.environ.get("FHIR_VALIDATOR_ISOLATED") == "1" and os.environ.get("FHIR_TX_PROXY") else None
    results, asked = run_validator(list(inputs.values()), work_dir, extra, args.tx, log)
    outcomes, coverage = outcomes_of(results), tx_proxy.coverage(asked) if log else None

    failures = []
    for m in modes:
        out_dir = out_dirs[m]
        out_dir.mkdir(parents=True, exist_ok=True)
        mine = [oo for oo in outcomes if source_file(oo).parent.name == inputs[m].name] if combined else outcomes
        if combined:
            # The validator's log covers every mode; each mode's directory gets a copy.
            shutil.copy(work_dir / "validator.log", out_dir / "validator.log")
        if m:
            print(f"\n=== {m} ===")
        summary = summarize(mine, counts[m], unresolved[m], out_dir, ", ".join(IGS[m][0]) if m else None,
                            args.top, args.tx, packages, coverage)
        failures += [f"{m or 'base'}: {f}" for f in report(summary, out_dir)]
    if failures:
        raise SystemExit("Validation failed: " + " | ".join(failures))


if __name__ == "__main__":
    main()
