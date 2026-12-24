# ADR 0013: A security contract for the baseline, independent of the cloud

- **Status:** accepted as the initial design (2026-12-24); not in operation. No artifact has been evaluated with it, and it is not a CI gate yet
- **Date:** 2026-12-24
- **Decided by:** Matheus Julio de Oliveira (the policy and the scope); the design below was prepared by Claude Code
- **Implements:** item 13.3 of the [backlog](../backlog.md#phase-13--candidate-v3110-security-baseline), its first part
- **Code:** [`security/contract/`](../../security/contract/): `contract.schema.json`, `policy.py`, `fixtures/`, `test_policy.py`

## Context

The project pins its direct dependencies and checks what the pipeline computes. It does not say
what a release contains (transitive, embedded and downloaded components), which vulnerabilities
were looked for and with which database, or why a finding was judged not to matter. A package
scanner alone does not answer this: it lists packages, not the libraries compiled into them, and an
artifact in which it recognizes nothing looks the same as one with no findings.

The same baseline is used in more than one cloud, so the rules must not depend on one provider.

## Decision

A set of JSON documents, one schema and one program. The documents describe facts; the program
applies the rules. Clouds share the schema, the rules and the test cases, not workflow code.

| Document | Content |
|---|---|
| `inventory` | each artifact: digest, origin, version, architecture, role; its CycloneDX SBOM, tied to the digest; its components (direct, transitive, embedded, static; distributed, installed or downloaded automatically), how each was identified, with what confidence, and whether the scanner covers it; the gaps |
| `scans` | scanner, version and configuration; its database (version, date, source, digest, proof of the update); which SBOM it read; how many components it identified; the findings |
| `kev` | the snapshot of the catalog of known exploited vulnerabilities, with its digest |
| `provenance` | integrity, signature, attestation (and what it states: a build, a publication or a release), issuer, source revision and build process, each with its own state |
| `decisions` | one vulnerability, component, version and digest at a time: classification, evidence, author, expiry |
| `exceptions` | the same, limited to named executions, with owner, approver and expiry |
| `evidence` | what each statement rests on, its digest, and whether it was sanitized |
| `controls` | the negative controls executed with these rules, and their outcome |
| `result` | the consolidated result, for programs |
| `approval` | a person's approval of one result |

### Three separate steps

1. **Structure:** the documents follow the schema. Valid documents say nothing about security.
2. **Policy:** each artifact is found *eligible* or not, with the reasons.
3. **Approval:** a person approves one result. The program checks that the approval names that
   result's digest and only eligible artifacts. It never approves.

### Rules

| Case | Result |
|---|---|
| Known to be exploited, any severity | blocks. No exception. Released only by evidence that the affected code is absent, or that the version is not affected |
| Critical | blocks, unless an individual decision shows that the component is absent, the version is not affected or the vulnerability is not applicable |
| Unknown severity | blocks, with the same way out |
| High | blocks until reviewed: a decision, or an exception for a named execution |
| Medium, Low | recorded |
| "Reduced exposure", "accepted risk" | recorded; release nothing |
| Inventory incomplete, a component of unknown presence or version, or one nobody checked | blocks the artifact |
| Scan missing, failed, of another SBOM, or that identified nothing | blocks: it is not zero findings |
| Scan, database, KEV snapshot or controls older than 24 hours | blocks |
| Provenance absent, inconclusive or invalid | blocks |
| Expired, generic, or for another digest or version | the decision or exception does not count |
| Missing or unreadable document, or an unexpected error | not eligible, non-zero exit code |

- **Severity, known exploitation and applicability are three fields.** One never stands in for another.
- **"Not loaded in a run" and "the scanner reported nothing" are accepted as evidence only next to
  other evidence.** Alone they release nothing.
- **A digest shows integrity, not who built the file.** With only a digest, provenance is *absent*.
- **Distribution is not build.** A signature, or an attestation that a file was published or belongs
  to a release, shows who distributed it. Provenance is *verified* only with an attestation of the
  build, with its process and source revision; otherwise it is *inconclusive*, which blocks.
- **Roles.** A `required` artifact blocks the baseline. A `candidate` (the dashboard) blocks it too,
  unless there is evidence that it is isolated and left out. A `pending` one is registered, is never
  eligible, and keeps `solution_eligible` false: the baseline can be eligible without the whole
  solution being so.
- **The controls run with every evaluation.** Each changes a clean synthetic case in one way and has
  to be refused for the stated reason. If one is not refused, or if the clean case is refused, no
  artifact is eligible. A record of controls found in the input is replaced.
- **No rule names a product, version or vulnerability.** An earlier release is refused, if it is, by
  what its inventory and findings show.

### From reports to documents

`collect.py` turns Grype and Trivy reports, a KEV snapshot and advisories by library into
`inventory`, `scans` and `kev`, plus a coverage report. It is offline and reproducible, and decides
nothing.

- **Every file has a declared digest, and every report belongs to one artifact digest, architecture
  and SBOM.** A mismatch stops the collection. An architecture never uses the report of another.
- **Coverage is worked out, not declared.** The scanner has to list the component with its version;
  a scanner that lists only its matches leaves the coverage *inconclusive*. For a library that the
  scanner does not recognise, advisories that name it are compared with its version.
- **Comparing CVE numbers with the KEV catalog covers only what was found.** It says nothing about
  a library nobody identified, so that library blocks by itself.
- A version that cannot be ordered counts as affected. A severity that is not recognised is unknown.
- A local path or a credential in the documents stops the collection. So does a report with findings
  suppressed by the scanner's own settings: decisions are taken in the contract, with evidence.

### Tests of the tests

`mutation_check.py` plants the defects of `fixtures/mutations.json`, one at a time, in a copy and runs
the tests there. It reports the gross rate, and an adjusted one only for survivors whose
equivalence is explained in that file. A program that does not load is not a detection.

## Alternatives

- **The scanner's exit code as the gate.** Simple, and blind to what the scanner does not identify.
- **A policy engine (OPA/Rego) or VEX documents.** VEX covers the decisions but not coverage,
  freshness or provenance; an engine adds a tool to install and secure for rules that fit in one
  file. The decisions can be exported as VEX later.
- **Rules inside each cloud's workflow.** They would diverge, and could not be tested offline.

## Consequences

- An artifact with one unread embedded library is not eligible. That is intended, and it means that
  inventory work comes before scanning.
- Official packages without a signature or attestation are not eligible. Which proof is enough for
  binaries that others built stays a decision for the owner; no exception is built in.
- `jsonschema` is needed; it already comes with dbt.

## Limits of this first part

- **The program judges what the documents state.** It does not run the scanner or verify a signature
  itself: a false "verified" would pass. `collect.py` reads reports, but nothing yet runs the
  scanner, prepares the advisories or checks signatures and fills `provenance`.
- A component missing from both the inventory and the SBOM is not noticed.
- Evidence has a digest, but the file behind it is not opened.
- Who approved is a name, not an authenticated identity.
- The names of the fields were compared with the source of Grype 0.124.0 and Trivy 0.77.0, and tested on synthetic reports
  only. A real report still has to be read.
- The fixtures are synthetic. The controls with real tools and planted defects, and the first
  evaluation of a published release, belong to the next part.
