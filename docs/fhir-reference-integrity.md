# FHIR pre-publication reference integrity

The Phase 12 contract covers resources sent by the gold publisher to Patient Access and Provider
Access, including its static SearchParameters. It binds each model to a resource type, allowed
`meta.profile` declarations, and expected reference paths. The full and Basis claim profiles are
tracked separately. Base R4 Consent covers payer-to-payer revocations, and base R4 SearchParameter
covers the JSON files the publisher reads. The profile check records the package, profile version,
snapshot hash, applicable Reference elements and their allowed target profiles. The existing HL7
validator still checks broader FHIR conformance.

The SQL discovers literal references recursively and checks the mapped identifier-only Consent
actor. Array positions are normalized for matching and preserved in diagnostic examples.
Required repeated fields are checked across the emitted entries, and the two ATR Group extensions
are distinguished by canonical URL. Each local target resolves on the selected destination by
`(resourceType, id)`. Missing targets, incompatible types, unmodeled literal paths and duplicate
identities fail the gate. A contained reference resolves only in its owning resource. External HTTPS
or HTTP origins require an explicit allowlist supplied to the evaluator. The production contract
currently publishes relative literals and grants no external-origin exemption. The fixtures use a
synthetic allowed origin and verify that an unapproved origin fails. Logical identifiers have
separate reporting and are checked for a system and value.

## Reading the evidence

Each destination report includes the inventory and these distinct dimensions.

| Dimension | How to read the report |
|---|---|
| Resource types | Compare the expected resource type of each model to the observed `resource` rows. Models with zero rows remain listed in the inventory. |
| Reference paths | Compare each model's declared paths to the observed `reference` paths. `missing_path` records required paths or repeated positions without a reference. An unexercised optional path is not evidence of its behavior. |
| Resource instances | Sum the `instances` of the resource rows per model and status to see what was checked. Every scanned resource participates in identity, type and profile checks. |
| Reference instances | Read the per-model, per-path counts by disposition. Every observed applicable literal or mapped logical identifier contributes. External and logical identifiers are classified without checking availability in a remote system. |

Reports describe the two intended publication datasets, including changes to their membership after
a dbt refresh. Independent evidence of what was actually persisted in HAPI is item 12.2.
The preflight uses set-based DuckDB traversal and joins and makes no HAPI requests. Scale memory
and elapsed time at 10× and 30× remain to be measured.

## Reproduction

- Run `make fhir-reference-test` with the pinned Python dependencies. It exercises the shared SQL
  against versioned synthetic fixtures and mocks only the publication side effects in gate tests.
- After the HL7 validator has populated the pinned package cache, run
  `make fhir-reference-profiles`. The report is `data/fhir_reference_profiles.json`.
- On an isolated synthetic stack, run `make seed pbm synthea ingest dbt`, then
  `make fhir-publish`. The reports are `data/fhir_reference_integrity_<destination>.json`.
  For incremental evidence, apply a seeded synthetic change batch, sync CDC, rebuild dbt and run
  `make fhir-publish-check`; its preflight reports are grouped by incremental and no-op run.
- CI uploads the reports with its other evidence. Match a report to its SQL using `contract_sha256`.
  Keep the dataset seed, reference date, dependency pins and code-system input fingerprints with
  any comparative run.

## Local Compose isolation

`docker context ls`, `wsl.exe --list --verbose` and `docker ps -a` distinguish an unavailable
Desktop Linux engine from sandbox access restrictions on `/var/run/docker.sock`. If previous
projects already own the fixed container names, use a separate working copy and Compose project.
In a local override for each needed service, use `container_name: !reset null` so Compose generates
names from the project. Retain the service DNS names. Let the project scope the named volumes and
network. Bind test ports to loopback using `ports: !override`; if a port is occupied, use another
port and align the publisher DSNs, public gateway URLs and SMART issuer and audience. Keep the
generated lakehouse and SMART files under the isolated copy's `data/`. The persistence check
restarts the two HAPI containers, so its container-name mapping must point to the isolated HAPI
services when running it with generated names.

## Independent HAPI audit

Run `make fhir-reference-audit` after a successful publication, while the gold dataset and both
HAPI servers are quiescent. Use `python fhir/reference_audit.py --server provider-access` to audit
one destination or `--output-dir` to retain a run separately.

The audit reads full type-level search results from each existing authenticated gateway with SMART
scope `system/*.rs`. Patient Access Bulk Export is useful for API checks, but Provider Access
intentionally restricts generic `$export`, and the audit also needs the published SearchParameters.
The paginated search preserves those boundaries. It follows same-gateway search links, disables
redirects and verifies the number of distinct identities against accurate initial and final HAPI
counts. Incomplete retrieval, invalid results and duplicate identities fail the audit.

The reference contract and a read-only gold identity inventory define the scope by destination.
Gold supplies the expected model and `(resourceType, id)`. The search results supply every
resource payload used for reference checks. The audit reads no publisher ledger and no HAPI
database tables directly. It stages search pages in a temporary DuckDB database and reuses the
same SQL contract to evaluate actual payloads, including the retrieved SearchParameters.
A missing gold identity or unexplained extra identity fails. Provider Access member-match groups
with the gateway's known ID form and matching profile are counted separately. Resources of types
outside the publication inventory are outside this audit's scope.

Each `data/fhir_reference_audit_<destination>.json` report records per-type page totals, identity
reconciliation and reference coverage. The exit status is nonzero if either selected audit is
incomplete or fails integrity. The counts and identity comparison can expose retrieval drift, but
the REST searches are not a cross-type transactional snapshot. Reference resolution does not
establish that a different valid target is the one intended by the mapping. An independent audit
run also does not establish incremental correctness under concurrent writes. Item 12.3 covers the
incremental campaign and controlled server-side defects.

## Incremental regression and controlled defects

Run item 12.3 in a fresh, disposable Compose project named `pdr-phase12-123`. Use a worktree or
temporary copy with an isolated `data/`, the loopback override described above, and new
project-scoped volumes. Start the legacy database, catalog, both HAPI servers, SMART authorization
and both gateways. Populate it with `make seed pbm synthea ingest dbt fhir-publish` and keep it
quiescent. The runner verifies the project, working directory, published ports and database
volume names before it issues requests. The existing temporary Compose override in the 12.1
evidence can be reused with the new project name.

From that copy, run the following commands with the repository dependencies installed.

```sh
make fhir-reference-regression-test
python fhir/reference_regression.py --output-dir data/fhir_reference_regression
```

The campaign audits the initial publication, applies 200 legacy changes with seed 42 and an
as-of date of 2026-09-28, syncs CDC, rebuilds dbt and uses the normal incremental publisher.
A second audit verifies all expected identities and observed references after additions,
updates and deletions. The runner also reconciles the net identity delta with the publisher's
report and checks that a replay produces no writes.

The campaign then applies one controlled defect at a time through the existing SMART gateway.

| Case | Synthetic defect | Expected evidence | Restoration |
|---|---|---|---|
| Malformed update | Remove a required Coverage reference from one Patient Access EOB updated by the batch | The audit reports `missing_required_path` for that EOB while identities still match. A protective HAPI rejection is recorded as masked. | Restore the original body with its current version as the write precondition. |
| Skipped delete | Temporarily recreate the version-one body of one Provider Access EOB whose deletion was reported by the incremental publisher and confirmed by HAPI | The audit reports that exact unexpected identity. | Remove only the temporarily recreated test resource and confirm its pre-test absence. |

After both trials, a full audit must match the clean post-incremental result for both
destinations. Each run writes its audit and publisher reports, logs and `summary.json` into a
new evidence directory. Reproduce the campaign from a fresh synthetic baseline. The defect
trials change HAPI resource history in the disposable volume, even when current resources are
restored. Phase 12.5 will decide how to run and archive these checks in CI.
