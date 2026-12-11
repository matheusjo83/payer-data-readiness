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

## Scale campaign

Item 12.4 uses the existing scale pipeline, synthetic source volumes and deterministic change
batch (one percent of generated members, claims and prior authorizations). It holds Synthea
and terminology constant, uses the original name scenario, and follows the scale benchmark's
settings for identity review. This is a capacity measurement against the Phase 12 contract.
The older item 9.0 results used a different publish method and remain historical evidence.

Run each factor in a separate disposable working copy. Keep its `data/` on a disk-backed
filesystem, stage the same cached `data/synthea/` and `data/terminology/` in each copy, and
keep the loopback ports free. Give the runner the filesystem that actually backs Docker
storage. In this WSL environment, the Docker VHDX is on the Windows C drive, so the path is
`/mnt/c`; the Linux root filesystem can report more logical free space than the host can supply.

```sh
python scripts/fhir_scale.py 1 --host-storage /mnt/c
```

Repeat with factors 10 and 30 in fresh copies, one factor at a time on the same runner.
The default profile uses seed 42, four DuckDB threads, a DuckDB buffer limit of 35% of
system RAM and a 2 GiB maximum heap for each HAPI JVM. The total process RSS can exceed
the DuckDB buffer limit. The runner retains its containers, volumes and dataset, stops
its own services on exit, and refuses to reuse a project of the same scale. It reserves
12 GiB of available disk space throughout the run, checks additional space at startup
using estimated payloads of 2, 12 and 32 GiB for the respective factors, and bounds each
timed step to 180 minutes. The host resource watchdog records an incomplete run if it
must stop a step.

At each factor the pipeline times initial publication, the independent audit, the
proportional CDC batch and rebuild, incremental publication, the second audit and the
no-op replay. The normal publisher sends serial batches to the two existing SMART
gateways and maintains its durable ledger throughout. The audit compares the published
identities and references with the contract. The report includes per-step RSS and
container memory samples, audited instances and paths, and database sizes including
the publisher ledger. HAPI is paused during the change batch and gold rebuild to give dbt
headroom. No experimental defects are injected in the timed campaign.

Reports are in `data/scale/<factor>x/fhir/`. The existing scale evidence package contains
the FHIR reports after completion. Incomplete runs keep their phase, error and available
reports. A partial result provides no acceptance evidence for unexecuted stages.

### Local results for item 12.4

Each row is one completed WSL run. The synthetic Synthea and terminology fingerprints,
legacy, PBM and change-batch seeds, reference date, name scenario and event rate matched
across factors. The legacy and PBM data volumes scaled with the factor.

| Factor | Initial publication | Initial audit | Incremental publication | Final audit | Replay | Resources after increment | References after increment |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1× | 237.0 s | 93.7 s | 16.3 s | 87.9 s | 9.4 s | 85,633 | 328,202 |
| 10× | 1,951.0 s | 753.8 s | 113.9 s | 775.0 s | 61.0 s | 854,823 | 3,289,405 |
| 30× | 6,695.6 s | 2,575.8 s | 293.6 s | 2,624.0 s | 166.5 s | 2,529,257 | 9,723,321 |

All twelve destination audits passed across the three factors.
All three replays sent and deleted zero resources. Peak final-audit process RSS was
1,609, 5,553 and 7,221 MiB respectively. The PostgreSQL HAPI databases and publisher ledger
occupied 0.78, 7.69 and 22.96 GB after the incremental publication. The evidence records
container peaks separately from process RSS.

The first 30× attempt ran out of DuckDB buffer memory during dbt. In a fresh working copy,
the successful retry used `--attempt 2 --dbt-memory-limit 0.50 --dbt-workers 1`. Its dbt
timings use a different execution profile. The publication and audit settings remained the
same across factors. The existing identity quality gate results are recorded separately
from the mandatory reference checks. At 10× the linkage gate failed, and at 30× the linkage
and deduplication gates failed under the existing scale methodology.

Verified local packages are under `data/phase12-12.4-evidence/` in folders `1x`, `10x`,
`30x` and `30x-attempt1`. Use `python scripts/evidence.py verify <factor-package>`
to check each package's manifest and checksums.

## CI gates and quality history (item 12.5)

CI runs the independent HAPI audit twice, and each run blocks the build:

| Step | When | Reports |
|---|---|---|
| `FHIR reference audit, initial publish` | right after `make fhir-publish`, before any API check writes to HAPI | `data/fhir_reference_audit/initial/` |
| `FHIR reference audit, after the incremental publish and HAPI restart` | after `make fhir-publish-check` (change batch, incremental publish, no-op replay, HAPI restart) | `data/fhir_reference_audit/incremental/` |

Each step has a five-minute timeout. Locally at 1× each destination took 40 to 51 seconds.
Use `make fhir-reference-audit FHIR_AUDIT_DIR=<dir>` to reproduce a step. Any status other than
`passed` fails the step, including `incomplete_retrieval` and `audit_error`. The reports
artifact keeps both directories even when a step fails. The API checks between the two audits
create only Provider Access match groups, which the auditor reports as `api_created`, and
Consent resources that they delete themselves.

`make dq-snapshot` records these metrics, with the dimension `<destination>:<stage>`:

| Area | Metric | Meaning |
|---|---|---|
| fhir | `reference_audit_passed`, `reference_audit_complete` | 1 or 0 |
| fhir | `reference_audit_resources_matched`, `_missing`, `_unexpected`, `duplicate_identities` | identity comparison with gold |
| fhir | `reference_audit_references`, `reference_audit_violations` | reference instances checked, and rejected references or invalid resources |
| performance | `reference_audit_seconds` | duration per destination |
| fhir | `reference_preflight_passed`, `reference_preflight_references` | the pre-publication check, per destination |

An absent report adds no metric. An incomplete retrieval records `passed` and `complete` as
0 and no counts, so it never shows as zero violations. Runs from before item 12.5 have no values
for these series. `make dq-check` recomputes the pass result and the reference count from each
report. The dashboard's FHIR conformance tab charts violations and references checked,
and the Performance tab charts the audit durations. `make fhir-reference-history-test`
tests the metrics offline. The 10× and 30× campaigns remain local evidence packages (item 12.4)
and are not part of CI.
