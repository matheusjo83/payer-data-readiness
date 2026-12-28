# Proposal: official programs without proof of their build

**Status: proposed, not adopted.** The security contract ([ADR 0013](adr/0013-security-contract.md)) is unchanged, and blocks these programs until the user decides.

## The question

The contract accepts an artifact only with a signed attestation of its *build*. Of the 93 Python packages in the three lock files none has one, nor does the
HL7 validator, Synthea's JAR or DuckDB's extensions ([what was found](phase-13-plan.md#8-programs-of-others-without-proof-of-their-build)).
As it is, no baseline that uses them can be approved. The rule is right about what is shown; what is missing is a way to decide on what cannot be.

## Six questions, not one

| Question | Shown by | Not shown by |
|---|---|---|
| **Integrity:** is it the file that was reviewed? | its digest, checked where it is used | — |
| **Authenticity:** is it the file its authors give? | their signature, or the digest in a second official place | a digest that we computed |
| **Authenticated publication:** which identity published it? | a publication attestation of a trusted publisher (PyPI), or a signature | the name of the project's page |
| **Build provenance:** from which source, and how, was it made? | an attestation of the build; a rebuild with the same content; a file-by-file comparison with the source, if nothing is compiled | a publication attestation: it names the workflow that *uploaded* the file |
| **Contents:** which libraries are in it? | an SBOM checked against the file | the list of its declared dependencies |
| **Known defects:** does something in it have one that applies? | a scan that covers all the contents, and individual decisions | a scanner that does not recognise the file, or a library that was not loaded in a run |

One answer never stands in for another. What remains without an answer is the **residual risk**, and is written down.

## Proposed levels

The level describes what is shown. It does not approve anything.

| Level | What it needs | What remains |
|---|---|---|
| **P1, build shown** | the contract's rule today | the builder itself |
| **P2, source shown** | pure Python, scripts or data: every file of the package is equal to the one in the authors' source at a named revision, and what is generated is explained; or a rebuild of ours with equal content | the source itself |
| **P3, publisher shown** | an attestation or signature, verified in the evaluation, of an identity listed in `trust.json` | that the file was built from that source |
| **P4, only identified** | the digest, and one official place | who built it, and from what |

**P1 and P2** would satisfy the provenance rule. **P3** would do so only with *all* the conditions below. **P4 stays blocked**: it has to be replaced, rebuilt, or raised to
P2 or P3.

### Conditions for P3

For each artifact, by name, version, platform and digest. One record is one file, and there is no pattern, group or default.

1. The identity (issuer, repository, workflow or key) is in `trust.json`, by review, and is verified again in each evaluation.
2. The contents are inventoried, libraries compiled into it included. An unidentified one blocks, as now.
3. It runs without network, credentials or write access beyond its task, and the CI shows it on the runner.
4. Its results are compared with an independent reference: for an engine or a generator, table by table.
5. The record states why neither P1 nor P2 is possible, the residual risk, the person who accepts it and a date: 90 days, or the next version if earlier.

### What does not change

- A **critical** vulnerability that applies blocks. An **unknown** one that is inconclusive blocks. One **known to be exploited** (KEV) blocks at any severity, as today.
- No level of provenance releases a finding, and no finding is released because the code was not loaded in a run. This includes SBSCL in Synthea's JAR: what was
  observed there is complementary evidence, and does not by itself show that a defect does not apply.
- An expired, generic or mismatched record does not count.

## What it would mean here

Counts from the public records read on 2026-12-28, by distinct package, version and file. *Possible* is what the evidence could support; no evaluation has been made.

| Artifacts | Today | Possible level | Work |
|---|---|---|---|
| 37 pure Python packages with a publication attestation | blocked | P3; P2 with the comparison below | the 51 identities reviewed once; verification automated |
| 14 packages with native code and a publication attestation (DuckDB, NumPy, cryptography…) | blocked | P3 | the same, and the inventory of what is compiled in |
| 34 pure Python packages without attestation (dbt-core, splink, sqlglot…) | blocked | P2 | one program: compare each file with the source at the version's tag. Some tags will be missing or differ, and stay P4 |
| 8 packages with native code and no attestation: cffi, pandas, protobuf, psycopg-binary, pyarrow, pydantic-core, PyYAML, watchdog | blocked, P4 | the hard part | see below |
| DuckDB's extensions | blocked | P3: DuckDB verifies its own signature when it loads them | the key's identity in `trust.json`; their contents |
| HL7 validator, official Synthea JAR | blocked, P4 | validator: validates and is not in the solution. Synthea: only authorized, isolated experiments | a decision on the role of each; no approval as the definitive generator |
| `python`, `postgres` images | blocked | P1, if the build statement is signed by an identity that can be verified | verification |
| HAPI image | blocked | P3 or P4: no readable build statement was found | ask upstream; or an image of ours from its public release |

### The eight with native code

| Alternative | Effort | Upkeep | Reproducible | Security |
|---|---|---|---|---|
| A later version that has an attestation | low | low | by digest | raises it to P3; look for it at each update |
| Do without it | low for `watchdog` (the dashboard's reload) and PyYAML's C part; psycopg can use the system's `libpq` | low | yes | the best: less to trust |
| Build it from the authors' source, offline, twice | cffi, PyYAML, watchdog: hours. psycopg, pydantic-core, protobuf: a day or so each. pandas: more. pyarrow: days | again for each version | to be shown for each | P2; we become the ones who must follow its fixes |
| Take a distribution's build (Debian, conda-forge) | medium: other versions, other compatibility | medium | by its own records | another publisher, with its own evidence |
| Keep it blocked | none | none | — | no baseline with it |

The effort is an estimate, not a measurement. The local rebuild of Synthea is the one case that was measured: it differed from the official file, and it is not to be distributed.

## Recommendation

1. Adopt the levels, with P1 and P2 as enough and P3 under its conditions. A new version of the contract, with a negative control for each condition.
2. Write the file-by-file comparison for pure Python first: it covers 34 blocked packages and raises 37 others.
3. For the eight: look for a later attested version, remove what can be removed, and only then rebuild. `pyarrow` and `pandas` decide how long this takes.
4. The validator and the generator get a role that is not part of the solution, only if the user agrees; the policy is not relaxed to make them pass.

**Decision for the user:** adopt P1 to P4 as written, adopt them without P3, or keep the present rule.
