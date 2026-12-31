# Work log

## 2026-12-10 — Phase 12, first delivery

- Recovered the prior Claude session and release records. PRs #50 and #51 closed Phase 11.
  `main`, `origin/main` and `v3.9.0` agreed at `7920c4d`, and the worktree and stash were
  clean. The remote listed `main` and `quality-history`. The baseline archived CI run is
  48221228417. No Phase 12 changes or active GitHub Actions run were found.
- After approval, created local branch `phase-12`. Commit `92d497f` implements the shared
  contract, dbt and publication checks, profile verification, offline fixtures and CI wiring.
- Docker Desktop initially selected `desktop-linux`, but its named pipe was missing. WSL listed
  Ubuntu and docker-desktop running; its Unix socket then appeared. The sandbox could list
  contexts and could reach the daemon only with elevated execution. The two old fixed-name
  catalog and legacy containers were stopped. Used project `pdr-phase12`, generated container
  names, new project-scoped volumes, loopback ports and a separate working copy
  (`/tmp/pdr-phase12-0jqufutu`). The old containers and data were preserved.
- Ran the synthetic base dataset with legacy and PBM seed 42, reference date 2026-09-28 and
  cached Synthea and terminology inputs. Ran a synthetic incremental batch of 200 events with
  seed 42 and the same reference date. Exact commands and inputs are documented in
  [the technical guide](../fhir-reference-integrity.md) and the local evidence manifest.
- The offline fixture suite passed four test methods, including the controlled negative
  subcases and full, incremental, CLI and scale publisher preflight checks. The local HL7
  cache verified 21 destination/model/profile combinations. The existing validator accounting
  self-test passed 8/8.
- The initial and incremental dbt builds each returned 396 passes, six configured warnings and
  no errors. The final isolated reference test passed. Its own dbt timing was 2.68 seconds,
  with approximately 3.75 GiB peak resident memory for the measured dbt process. This is a
  local observation without a same-run baseline comparison.
- The initial HAPI load sent 42,525 Patient Access and 42,957 Provider Access resources including
  five SearchParameters per server. The Patient Access API check passed 143/143, including
  Bulk Export equality against gold. The initial publication report has the earlier contract
  query hash, before the bounded path projection. The final contract was exercised by the
  subsequent dbt checks and incremental publication.
- The existing incremental integration check passed 11/11. Patient Access sent 177 resources,
  Provider Access sent 282, and each deleted 10. The replay sent and deleted zero on both.
  The checks read 15 and 25 changed resources, read five deleted IDs per server, and confirmed
  stable resource counts after the two isolated HAPI services restarted.
- With the final contract, the incremental preflight observed these four coverage dimensions.
  Payer-to-payer revocation Consent had zero rows in this dataset. Its logical reference was
  exercised by the offline fixture.

  | Destination | Resource types | Observed model/path pairs | Resource instances | Reference instances |
  |---|---:|---:|---:|---:|
  | Patient Access | 5 | 10 | 42,601 | 139,080 |
  | Provider Access | 7 | 19 | 43,037 | 188,986 |

- Full local evidence is under `data/phase12-1x-evidence/`. Verify it from that directory with
  `sha256sum -c SHA256SUMS`. Its manifest records cached input hashes; the directory also
  contains the isolated override, rerun commands, profile snapshot report and publication reports.
  It contains no SMART keys or token material.
- GitHub Actions execution, the CI step-time comparison with main and validation at 10× and 30×
  remain pending. Local memory and time establish the 1× observation only. Independent HAPI
  referential validation is queued for item 12.2.
- Stopped only the isolated `pdr-phase12` services after verification. Its volumes, images and
  data were retained. Verified all 26 evidence files against their SHA-256 manifest.

## 2026-12-10 — Phase 12, item 12.2

- Authorized to proceed on the same local `phase-12` branch, with one PR still planned for the
  phase. Commit `f16f202` adds the standalone HAPI audit, its tests and offline CI wiring.
- Chose paginated administrative REST searches over Bulk Export because the existing Provider
  Access gateway intentionally restricts generic Bulk Export. Used the existing SMART clients
  with read/search scope and left gateway policy unchanged. Captured the gold identity inventory
  read-only and staged actual HAPI payloads on disk for the shared reference rules.
- `make fhir-reference-audit-test` passed 4 test methods. Cases covered incomplete and looping
  pagination, changing totals, wrong resource type, disallowed links and redirects, API-created
  groups, missing and duplicate identities, and a dangling reference in a server payload even
  though expected identities and counts matched. The Phase 12.1 fixture suite, verification of
  21 profile combinations and the existing validator accounting self-test (8/8) passed.
- Started the retained synthetic stack using the isolated `pdr-phase12` Compose project and
  audited the already published 1× snapshot from item 12.1. No new change batch or server-side
  defects were applied. Both destinations passed with zero missing, unexpected or duplicate
  identities and no reference failures.

  | Destination | Types | Pages | Matched resources | Model/path pairs | References | Time |
  |---|---:|---:|---:|---:|---:|---:|
  | Patient Access | 5 | 87 | 42,601 | 10 | 139,080 | 40.44 s |
  | Provider Access | 7 | 89 | 43,037 | 19 | 188,986 | 35.02 s |

- The process took 75.65 seconds wall time and peaked at 2,503,676 KiB RSS for both sequential
  audits. The reports, timing log and input provenance are in `data/phase12-12.2-evidence/`.
  All four evidence files passed `sha256sum -c SHA256SUMS`. The isolated services were stopped
  after verification, with volumes, images and data retained.
- The live audit requires quiescent data and verifies referential validity and identity coverage.
  It cannot establish that a changed reference still points to the intended target if the new
  target is also valid. CI remote execution and the incremental and scale campaigns remain
  pending.

## 2026-12-10 — Phase 12, item 12.3

- Authorized to continue on local branch `phase-12`, with a single PR still planned. Commit
  `6f0d0e3` adds the incremental and controlled-defect runner, offline tests and CI wiring.
- Created the dedicated Compose project `pdr-phase12-123` in `/tmp/pdr-phase12-12.3`. It used
  new project-owned database volumes, loopback-only host bindings, the cached Synthea and
  terminology inputs from item 12.1, and newly generated legacy and PBM data. The existing
  Compose project and its evidence were kept intact.
- Built and published a fresh 1× baseline, then ran the standalone auditor before and after a
  200-event legacy batch using seed 42 and as-of date 2026-09-28. The simulator committed
  ten void-claim purges and CDC applied 449 changes. Both dbt builds passed with 396 passes,
  six configured warnings and no errors.
- Ran `make fhir-reference-test fhir-reference-audit-test fhir-reference-regression-test
  fhir-reference-profiles fhir-validate-test`. The three offline suites passed 4, 4 and 5 test
  methods, 21 destination/model/profile combinations were verified, and validator accounting
  passed 8/8. The new fresh-publication guard was also checked against both real baseline reports
  after it was added. The live campaign began with the preceding file revision; the guard
  only rejects ineligible starting states.
- The first controlled trial removed the required Coverage reference from claims EOB
  `C000000000414` on Patient Access. The HAPI audit found exactly one
  `missing_required_path` at `$.insurance[*].coverage.reference`, while identities still
  matched.
- The second trial temporarily recreated `ExplanationOfBenefit/C000000003621` on Provider
  Access after the standard publisher deleted it. The audit found exactly one unexpected
  identity and still passed the reference rules for the intended publication. Neither live
  trial was masked by HAPI.

  | Destination | Baseline resources | New | Updated | Deleted | Post-incremental resources | Post-incremental references |
  |---|---:|---:|---:|---:|---:|---:|
  | Patient Access | 42,525 | 86 | 91 | 10 | 42,601 | 139,080 |
  | Provider Access | 42,957 | 90 | 192 | 10 | 43,037 | 188,986 |

- The audited identity deltas agreed with the publisher reports. The replay sent and
  deleted zero resources on both destinations.
- Both resources returned to their pre-trial current state. The stale EOB returned HTTP 410
  before injection and after removal. The final independent audit reproduced the clean
  post-incremental identity and integrity reports on both destinations. HAPI version history
  retains the synthetic trial mutations in the disposable stack.
- Evidence is in `data/phase12-12.3-evidence/`. All 45 input hashes matched the 12.1 manifest,
  and all 30 evidence files passed SHA-256 verification. The manifest records the runner
  revision and the separate check of the added fresh-publication guard.
- The next decision is the item 12.4 scale design. Hosted CI and the 10× and 30× runs have
  not been executed.
- Stopped only the disposable project services after the final audit. The project volumes
  and data were retained for evidence and troubleshooting.

## 2026-12-10 — Phase 12, item 12.4

- Authorized to run the local scale campaign. Commit `6f09368` reuses the legacy scale harness
  and adds PostgreSQL HAPI publication and independent auditing before and after its seeded
  change batch. The ordinary publication command now streams model rows and retains only
  pending batches and ledger entries. The offline tests cover sparse updates, deletion,
  audit reconciliation at scale, refusal to overwrite earlier evidence, pagination and
  controlled defects. The existing evidence self-test passed.
- Used default seed 42, the original name scenario, the scale benchmark's review settings,
  and the same cached synthetic Synthea and terminology input files. Fixed the event rate at
  one percent of configured members, claims and prior authorizations (330, 3,300 and 9,900
  events at 1×, 10× and 30×). Each factor gets its own disposable copy and Compose project.
- The runner has approximately 15.6 GiB RAM. Docker's data VHDX is on Windows C, which
  initially reported about 50 GiB available. Kept a 12 GiB free-space reserve on both the
  backing filesystem and working filesystem, and checked estimated payload space in
  addition before each run. The historical PostgreSQL 30× load used 21.89 GB in HAPI
  databases alone. Docker and DuckLake data from other experiments were preserved.
- Used four DuckDB threads, a 35% DuckDB buffer limit, 2 GiB maximum heap per HAPI, serial
  destination publication and a 180-minute ceiling per measured step. No hosted compute
  or remote repository writes were used.
- The 1× campaign passed both HAPI audits and the no-op replay. Initial publication reached
  85,402 resources. After the batch the audit matched 42,597 Patient Access and 43,036
  Provider Access resources, with 139,064 and 189,138 references respectively. The incremental
  publisher sent 282 and 441 resources and deleted 17 on each destination.
- At 1× the initial publication took 236.99 s (1,501.7 MiB process RSS), its audit 93.68 s
  (2,145.8 MiB), incremental publication 16.29 s (1,632.7 MiB), its audit 87.89 s
  (1,609.4 MiB), and the replay 9.43 s. This is one run on the local WSL machine. The
  PostgreSQL FHIR databases and ledger occupied 782,062,661 bytes after incremental load.
- The 1× evidence package verified under `data/phase12-12.4-evidence/1x/`. Its running
  launcher had SHA-256 `35a08829887ceb182dbad6e583000d980dc1e5f485427fb003b640a50bdc4f49`.
  The committed launcher added protection against overwriting earlier reports, source hashes
  and partial-run packaging after this run started. The measured phase sequence and limits
  were the same.
- The 10× campaign passed both audits, reconciled the incremental identity deltas and
  completed with a no-op replay. The initial audit matched 423,120 Patient Access and 427,621
  Provider Access resources. After the proportional batch it matched 425,121 and 429,702
  resources and checked 1,388,360 and 1,901,045 references respectively. The publisher sent
  4,393 and 5,908 new or changed resources and deleted 274 per destination.
- At 10× the initial publication took 1,951.03 s (3,392.5 MiB process RSS), its audit 753.76 s
  (4,688.8 MiB), incremental publication 113.92 s (3,583.8 MiB), its audit 774.97 s
  (5,553.2 MiB), and the replay 60.96 s. The FHIR databases and ledger occupied
  7,691,678,789 bytes after the incremental publication.
- The scale harness recorded the existing linkage gate `assert_identity_match_quality` at
  10× in both full dbt builds. The condition is measured by the previous scale methodology.
  The rule and threshold remain in place, and both referential audits passed. The 10×
  package verified under `data/phase12-12.4-evidence/10x/`.
- Started the dedicated 30× project only after the 10× process had stopped its services.
  The physical disk had sufficient space at the preflight. No retained volumes were removed.
- The first 30× attempt reached the full dbt build, then failed before HAPI startup. Four
  model/test failures reported the 5.2 GiB DuckDB buffer limit, with 9,049 MiB peak RSS.
  The incomplete package verified under `data/phase12-12.4-evidence/30x-attempt1/`.
- Started a fresh retry in `pdr-phase12-fhir-30x-r2` with the same inputs and gate policy,
  using `--attempt 2 --dbt-memory-limit 0.50 --dbt-workers 1`. Commit `47639c5` makes the
  dbt-only override independent of the HAPI publisher and auditor limits. The latter
  stay at the same 35% buffer limit and four DuckDB threads used at 1× and 10×. The
  different dbt settings must be reported wherever pipeline timings are compared.
- The 30× retry completed the initial dbt build at 7,489 MiB peak RSS. Only the two
  configured identity quality tests were reported by the scale harness. Both destination
  preflight reports passed, covering 2,523,866 gold resource instances and 9,691,398
  reference instances before the initial HAPI write. The preflight counts are separate
  from the subsequent HAPI audit.
- On the 30× retry, the initial HAPI publication took 6,695.61 s (4,637.5 MiB peak process
  RSS) and the initial independent audit took 2,575.79 s (6,749.2 MiB). Patient Access
  matched 1,255,179 resources and checked 4,084,592 references. Provider Access matched
  1,268,687 resources and checked 5,606,806 references. Both stages passed with at least
  3,693 MiB of available host RAM observed during the measurements. The HAPI databases
  and ledger occupied 22,562,763,845 bytes after the initial publication.
- The 30× retry rebuilt gold and reconciled CDC after the 9,900-event batch. Incremental
  publication passed in 293.63 s (5,342.2 MiB peak process RSS). It sent 8,560 resources
  and deleted 1,197 on Patient Access, and sent 12,895 resources and deleted 1,197 on
  Provider Access. No publisher state resets occurred. The two HAPI databases and ledger
  occupied 22,958,576,709 bytes afterward.
- The 30× final audit passed in 2,623.97 s at 7,221.3 MiB peak process RSS. It matched
  1,257,760 Patient Access and 1,271,497 Provider Access resources and checked 4,094,916
  and 5,628,405 references, respectively. The 30× replay took 166.48 s and sent or
  deleted zero on both destinations. All four packages verified, including the first
  incomplete 30× attempt. The runner stopped its own services and retained volumes.
- Compared the final manifests across all successful factors. Synthea and terminology
  inputs, all seeds, the reference date, original name scenario and event rate matched.
  Outputs and evidence remain local. The next design is item 12.5. No GitHub Actions
  campaign or remote branch publication was launched.

## 2026-12-10 — Phase 12, item 12.5 (restarted)

- At the user's request, stopped the first 12.5 attempt's running local CI job (`resume-125.sh`)
  and its isolated Compose project `pdr-phase12-125`, keeping its volumes. Kept that attempt
  on local branch `phase-12-codex-12.5-backup`, in the stash, and in
  `data/phase12-12.5-evidence-codex-backup/`. Reset `phase-12` to `0e24b9d` (end of 12.4).
- User decisions: two blocking CI audits (initial, and after the incremental publish and HAPI
  restart). Push and a single draft PR are approved. Merge and release need approval.
- `make fhir-reference-history-test`: 7 tests passed. The history metrics, run on the 12.4 1×
  audit reports, gave 42,597 and 43,036 matched resources and 139,064 and 189,138 references
  after the increment. These are the work log's figures. Workflow YAML and Python syntax checked.
- No local end-to-end CI run this time. The draft PR's hosted CI run is the integration test.
- With user approval, removed the containers, volumes and networks of the Compose projects
  `pdr-phase12`, `pdr-phase12-123`, `pdr-phase12-125`, `pdr-phase12-fhir-1x`, `-10x`, `-30x`
  and `-30x-r2`. Also removed those of the older experiments `pdr-eval84`, `pdr-identity-eval`,
  `pdr-dedupe`, `pdr-linkage` and `pdr-change-batch`, the 34 unused anonymous volumes and
  `data/phase12-scale-work/`. Docker volumes went from about 74 GB to 22 GB. The evidence
  packages under `data/phase12-*-evidence/` were kept. The retained HAPI states of
  items 12.1 to 12.4 no longer exist: re-auditing them requires a new campaign. The
  `payer-data-readiness` dev volumes and other repositories' volumes were not touched.
- PR #52 (draft) CI run 48686589091 passed in 35m07s (main v3.9.0 run 48221228417: 31m59s).
  The FHIR API benchmark (48686588880) and Scale benchmark (48686588858) also passed. Audits,
  all `passed`: initial Patient Access 35.8 s (42,525 resources, 138,776 references), Provider
  Access 29.9 s (42,957, 188,405); after the increment 37.0 s (42,603, 139,088) and 32.8 s
  (43,040, 188,737, 5 `api_created` match groups). The snapshot has 40 reference metrics. dq-check
  verified all 8 new checks, and no dq-check failed.
- Step times against main: new steps "FHIR reference audit, initial publish" 66 s, "after the
  incremental publish and HAPI restart" 70 s and the fixtures 2 s. FHIR validation took +24 s,
  and every other step was within ±9 s. The whole job took +183 s (+3m03s), mostly the two audits.

## 2026-12-24 — Phase 13, first delivery (local only)

Times are Brasília time (UTC-3), from the clock read between steps.

- State before the work: `main` clean at `659ffa0`, equal to the remote; no open pull request; the
  last CI run of `main` (48695913653) passed in 39m21s. After the user's approval, created local
  branch `phase-13` at 09:33. Nothing was pushed or published, and no cloud was used.
- **13.1, SQL.** The lambda syntax that DuckDB 2.0 removes was in two files, not one as previously
  noted: `npi_check_digit_valid.sql` and `fhir_explanation_of_benefit_basis.sql` (four uses). Both
  use the new syntax. `blocking_analysis()` reads its input with `con.sql()`, and still runs the
  query and holds the whole result before the analysis; its lakehouse connection is now closed
  explicitly. Checked on DuckDB 1.5.6, on synthetic values, with no network and no extensions:
  old and new forms equal on 200,003 NPI values and 5,000 claims, nulls and empty lists included;
  with the old syntax switched off, the old files fail and the new ones pass.
- **13.2, time zone.** `generate_synthea.sh` generates in UTC, asks Java which zone it would use
  before deleting anything, stops if it is another one, and records it in `settings.json`. Tested
  with a stand-in for the generator: the JAR did not run, and `data/synthea` was not touched
  (611,144 records before and after). Found while preparing it: the local campaigns of Phase 12 ran
  in Brasília time. Their figures stay, with a note in `results.md`.
- **13.3, contract.** ADR 0013, the schema, the policy and 74 negative controls. Planting 70 defects
  in a copy of the policy showed 22 that the first version of the tests missed: the runner of the
  controls accepted refusals that came from an artifact refused in any case, and some rules had no
  control. After the correction, 68 are caught; the other two do not change any result, because a
  later rule blocks the same case.
- **13.1, binaries.** Official packages for amd64 and arm64 were downloaded to a temporary
  directory and only read: none was installed, imported or run. The 18 extension files carry valid
  signatures of the DuckDB project's keys, and both PyArrow wheels valid ones of a key in Apache's
  list; an altered file and a swapped signature were refused. The attestations of the DuckDB and
  dbt-duckdb wheels were found but **not verified**: no verifier is installed. The two architectures
  do not embed the same library versions everywhere, so each needs its own inventory. Two points for the
  next step: time zone support leaves the DuckDB package in 2.0, and extensions are installed
  automatically by default, which could download one during a run. Report, hashes and scripts are kept outside the
  repository.
- **Tests run**, in a separate copy with no network: `sql-lambda-test` (4), `synthea-timezone-test`
  (5), `security-contract-test` (19, 9.0 s), `evidence-test`, `fhir-reference-history-test` (7),
  `fhir-reference-test` (its integrity file, 5), `scripts/test_fhir_scale.py` (3) and `dbt parse`
  (1.12.5, dbt-duckdb 1.11.0). All passed. The repository has no lint configuration.
- **Not run:** a dbt build, the generator, anything on DuckDB 2.0, Compose services, the complete
  CI, a scan. The new tests are not in the CI workflow, which was not changed.
- **Pending decisions:** which proof is enough for official binaries that others built (a signature
  shows who signed, not the source revision, and the contract asks for both); whether
  "not applicable" may release a vulnerability known to be exploited (the contract says no).

Effort, by the clock. The activities overlapped, so the intervals do not add up to work per item:

| Interval | What |
|---|---|
| 09:27–09:29 | reading of the state and the evidence; design presented |
| 09:33 | implementation authorized and started |
| 09:33–09:35 | 13.1, SQL and benchmark, to its commit |
| 09:35–09:39 | 13.2, time zone, to its commit (two tool calls were held for review and sent again) |
| 09:39–09:53 | 13.3, contract, to its commit; about 10 minutes of it were the two rounds of planted defects and the tests |
| 09:34–09:55 | binaries, in parallel; the first download took 11 s |
| 09:55–09:57 | backlog, final tests (17 s) and these records |

Human time and the assistant's cost were not measured. Rework avoided: the earlier investigation,
the digests of the UTC files and the DuckDB 1.5.6 environment were reused; no data was generated again.

## 2026-12-24 — Phase 13, second delivery (local only)

Times are Brasília time, from the clock read between steps. The four earlier commits are unchanged.

- **Data protection (13.2).** `make synthea` deleted `data/synthea/fhir` before generating. It now
  writes only to a new or empty directory (`SYNTHEA_OUTPUT_DIR`), checks the real path before anything
  else, and refuses the project's dataset, what is inside it and what contains it. The data takes its
  name only when complete. `make reset`, which deleted all of `data/`, keeps the Synthea dataset and
  the evidence packages. Neither has an option to override it: if replacing data is ever
  needed, that is a decision for the user. `make all` would have stopped at this step on a second
  run: it now uses the dataset that is there (`make synthea-if-missing`). Tests use temporary directories and a stand-in for the
  generator; the names, sizes and dates of the real files are the same before and after. 12 defects
  planted in copies of the two scripts are all caught.
- **Contract, provenance (13.3).** An attestation can state a build, a publication or a release.
  The contract did not tell them apart, and would have accepted a verified publication as provenance
  of the build. It now asks for an attestation of the build. This is stricter: five new controls, 79
  in all.
- **Contract, planted defects.** The first round had 70 defects, of which 2 survived, and the
  earlier entry says that they change no result. **That was wrong.** Both are in the test of who may
  have an exception. The finding stays blocked, but the note that the exception was refused
  disappears from the result. They were not equivalent; a test now catches both. The defects are in
  the repository, and `make security-contract-mutations` repeats them: 119 planted (74 in the policy,
  45 in the collection), 119 detected, none survived, none declared equivalent. Gross rate 100%; no
  adjusted rate is needed. It measures these defects only, not every possible one.
- **Contract, collection.** `collect.py` turns reports of Grype and Trivy, a KEV snapshot and advisories
  by library into the contract's documents, and works out the coverage. Comparing its field names with
  the tools' source showed that both list suppressed findings apart, which it ignored: it now
  refuses such a report. The KEV catalog of 2026-12-23 (1,867 entries) was read with it; the copies on
  the agency's site and in its repository have the same digest.
- **Provenance of the candidates (13.1).** With `pypi-attestations` 0.0.32 and `gh` 2.108.0, from a
  temporary directory: the publication of both DuckDB wheels and of dbt-duckdb is verified, with
  repository, workflow and commit; both PyArrow wheels are verified as part of the project's release.
  Altered files, another repository, another tag and the other architecture's attestation were
  refused. **None has an attestation of the build**, so none is eligible under the contract. The
  DuckDB wheels can be traced to one source commit by that attestation, the pinned submodule, the
  public build log and the identifier inside each binary. The last two are statements of the build,
  not signed ones. Libraries differ between architectures in two more packages.
- **A dependency in use, found on the way:** `dbt-core` 1.12.5 needs a package whose source
  distribution downloads a prebuilt binary during installation, checked only against a digest inside
  that package. It has to be in the inventory as an artifact downloaded automatically.
- **Rebuild and next runs:** [phase-13-plan.md](../phase-13-plan.md), from reading only. The official JAR was
  built from the commit before the tag; the two differ in one version line.
- **Tests run:** `synthea-timezone-test` (17), `security-contract-test` (20 and 26), the mutations
  (53 s). **Not run:** the generator, any candidate, Gradle, a scanner, Compose, dbt, the complete CI.

| Interval | What |
|---|---|
| 10:16–10:19 | data protection, to its tests; the verifiers and the files downloaded meanwhile |
| 10:19–10:34 | contract, to its two commits; attestations, dependencies and logs read in parallel |
| 10:34–10:37 | rebuild and isolation: reading and plan |
| 10:37–10:39 | suppressed findings, and embedded libraries of the other packages |
| from 10:39 | these records and the final checks |

Waiting for tests inside these intervals: about 7 minutes, nearly all in five runs of the planted
defects (125, 159, 53, 53 and about 53 s). The first two were slow; keeping the result of validating an
unchanged document and using more processes brought them under a minute.

## 2026-12-27 — Phase 13, consolidated delivery (local only)

- **Review findings.** Each was reproduced on the earlier code before being changed. R01: a record that
  called its own signature verified was eligible. R02: an inventory without present components, or a
  failed scan with an inconclusive advisory, counted as complete. R03: `1.1.1a` was ordered before
  `1.1.1`. R04: `make reset` would have deleted the local snapshots of the quality history, the scale
  results and any unknown file; found by reading, never run. R05: a finding went to the first of two
  components with the same name. All five are fixed, with tests. The rules are in ADR 0013.
- **Scanner pilot, on a public wheel for two architectures.** Nothing in it was executed or installed.
  Grype 0.124.0 ran without network. On the wheel alone it recognised one component and
  reported nothing, although the wheel has 15 and 16 native libraries. With an inventory made by
  reading them, it evaluated 15 of 16 components on amd64 and 17 of 17 on arm64. The contract refused both, as it
  should: no provenance, findings without a decision, and one library without a version. The details are
  outside the repository. The verification of an attestation was tried on a real build (`gh`
  2.108.0) and refused another revision, another repository and an altered file.
- **Seen on the way.** The scanner finds nothing, and does not fail, for a distribution package that does
  not name its distribution or its source package. The first set of canaries caught this.
- **CI measured** on 14 successful runs, read-only. One job, so every step is on the critical path. The
  quality history's step grew from about 150 s to 350 s; most of the last one was `collect` (287 s, against 101 s
  five archived runs before). Inserting 27,052 metrics row by row took 27.8 s locally and 0.09 s together,
  with equal rows. That this is the whole cause in CI was not shown.
- **CI divided into jobs**, checked with `actionlint` 1.7.12 (checksum of its release; its attestation could
  not be verified, so it ran without network) and with tests that every earlier check is still there.
- **Static inventory.** The wheel that dbt's dependency downloads has a digest equal to the one in the package
  and on the release; the release can be changed, and there is no attestation. DuckDB is still at 2.0.1.
- **Tests run:** contract (31, 43, 6, 6 and 6), its 194 planted defects (all noticed, 119 of them from before),
  Synthea (18 and 4), reset (9), CI (17), audits, history, SQL, evidence, archive, names, validator counts.
  **Not run:** the CI on GitHub, HAPI, dbt, Compose (no Docker in this session), the parallel audits against
  real servers, the generator, Gradle, the new engine.
- The 611,144 historical records are unchanged: every file of `data/` has the digest it had at the start.

## 2026-12-27 — Phase 13, answers to the second review

- **R06, coverage.** A scanner's report does not say which packages it compared. Each component's line now says
  whether its evaluation was shown or inferred, and what the report leaves open. A database without the
  source for a kind of package is inconclusive. The pilot of the same day, collected again, keeps its
  coverage: of its evaluated components, 10 were shown and 5 inferred on one architecture, 10 and 7
  on the other.
- **R07, copies.** One entry used to cover two copies of a library. It no longer does.
- **R08, the result of the CI.** A job missing from `needs` was not noticed when the workflow ran, only by the
  offline test. The program now knows the jobs, and refuses any other set.
- **R09, light files.** The rule accepted everything under `security/` and any new test. The list is now file by
  file. The trusted identities are also written in a test.
- **R10, limits.** The isolated Synthea run limited only affinity and Java's heap. `spikes/sandbox/run.py` limits
  memory, processes, CPU, disk and time with a systemd user scope, and tries each limit before a run.
- Files between jobs carry their digests, commit and run. Actions are pinned by commit, checkouts keep no
  token, and a draft pull request runs no server or generator.
- Planted defects: 215 of 215 noticed (194 before). Nothing was pushed.

## 2026-12-27 — Phase 13, experiments (branch `phase-13-experiments`)

Every program below ran in the sandbox, without network, after its self-test. None of this approves a
component for the pipeline or a release.

- **E1, generation only.** The official Synthea ran twice in UTC: 609,078 records each, equal in all 24
  files. Two files differ from the UTC runs of 2026-12-23, by the two variations already known; one of
  them had not been seen in UTC, so its cause was looked for before accepting it
  ([plan](../phase-13-plan.md#the-official-jar-in-utc-2026-12-27)). The pipeline has not run on them.
- **Rebuild of Synthea.** Two builds with the same digest, upstream's suite without failures, 170
  components inventoried ([README](../../spikes/synthea/rebuild/README.md)). A preparation from an empty
  directory showed that the first list of digests, made with a warm cache, lacked 41 files; it was made again,
  and no digest had changed.
- **dbt.** The native parser is optional: the project parses without it
  ([plan](../phase-13-plan.md#6-dbt-and-its-native-parser)).
- The 3,516 files of `data/` have the digests they had before Phase 13's work.
- **DuckDB 2.0.1**, alone: the same query results as 1.5.6, and four differences in how it behaves
  ([plan](../phase-13-plan.md#4-duckdb-201-on-its-own-2026-12-27)). The first run failed four checks: one
  expected ICU to come from a file, two met the open result, one met the sandbox's own limit of tasks.

## 2026-12-27 — Phase 13, E1 and E2 (branch `phase-13-experiments`)

- **E1** complete: the pipeline twice on the canonical UTC data, equal, with the published identity figures.
- **E2** ran and was not accepted. **Correction:** the earlier entry and the plan said that the official JAR had, beyond
  the public source, an X12 exporter and 24 data files. It also has simulation resources, and they change every
  patient. The rebuild's comparison had looked at the public resources and the classes, not at all the rest.
- **E3** has not run: it was approved only after an accepted E2.
- DuckDB 2.0's extra threads come from `async_threads`; the runs now have a budget for them. `fetchone()` on a lakehouse
  connection was replaced where another relation can follow. The checks of the FHIR API still use it.
- The first pipeline run stopped at its first step: the sandbox had no name for `localhost`.
- Tools: `spikes/engine/isolated_pipeline.sh`, `pipeline_run.py`, `compare_tables.py`.

## 2026-12-27 — Phase 13, E2b, E3 and the safe CI

- Draft pull request 53 opened from `phase-13` at `0c84db5`. The push alone started nothing. CI run 52188956128: `scope` 9 s
  and `offline` 3 min 25 s passed, five jobs held, `pipeline` red because it is a draft.
- **E2b** accepted for what this project uses; **E3a** and **E3b** ran on DuckDB 2.0.1 with the same identity decisions
  ([plan](../phase-13-plan.md#5-duckdb-201-on-the-pipeline-e3-2026-12-27)).
- A first idea was wrong and is kept here: the decimal literals alone do not explain the scores; the order of the sums does most
  of it, and only both together explain all.
- **The safe CI**, on the experiments branch, tested offline. The isolated generator ran here in a container and gave the canonical
  files. Its first run was refused by its own check, which did not know Synthea's `parameters.json`.
- The scripts of the FHIR API no longer use `fetchone()` on DuckDB, and a test keeps it so.
- Upstream's suite on the second rebuild: 628 tests, **one fails** (the RIF exporter, for a table the public source
  lacks), 6 skipped by upstream. It passed on the first rebuild only because no simulated person needed that table.

## 2026-12-28 — Phase 13, integration, isolation of the CI

- **Nested `repeat`:** the memory is taken when DuckDB 2.0 binds the query, and doubles with each level of lambdas. The compiler
  now folds the levels: same rows and order on both engines, 23 MB instead of 2.4 GB. It is corrected upstream in the builds of 2.1.0
  in development, and not in those of 2.0.2.
- **The failing upstream test:** the generator gave the same 24 files with the 49 classes of that exporter taken out.
- **The CI:** preparation with network, then work without it. The stand-ins found that a Docker network without address translation
  still had a way out in WSL: the CI uses a firewall, and tries it.
- **The codes are not checked by a terminology server in the CI any more**, because the validator has no network. The run says it and fails.
- Of 93 Python packages, 51 have a publication attestation, and none a build attestation.
- The 48 tables that were only counted now have their content compared ([matrix](../equivalence.md)).
- **The first complete CI on GitHub** took 26.1 minutes: every functional check passed, and three jobs are red, for the missing campaign
  and for one FHIR package with an empty index, corrected since ([results](../phase-13-plan.md#3-the-ci)). No second run was started.

## 2026-12-28 — Phase 13, integration, the codes and what was lost in a clean-up

- **The check of the codes:** `scripts/tx_proxy.py`. All five guides through it: 2,318 resources and messages without an error, 158 of 158 questions answered.
  38 questions about CPT and 27 about systems the server lacks are *not checked*, and the summaries say so.
- **The Subscriptions Backport package:** its correction ran, 24 definitions instead of 1, and the 10 messages have no error.
- **`closing`**, step by step on the files of the first complete CI: it ends, after its last check was given network and a read-only token.
- **A lost answer to a `COMMIT`:** the same on both engines ([plan](../phase-13-plan.md#a-lost-answer-to-a-commit-2026-12-28)).
- **DuckDB 2.0.1 with the FHIR servers: not done.** The first try stopped for a defect of the port forwarder. The next needs this system's own Docker engine:
  Docker Desktop had taken its socket. `with_servers.sh` now refuses another engine by its name; a first version of that check compared the bridge's
  address, and was useless, because both have the same.
- **The directories of three earlier rounds were deleted to free the disk.** Their reports, digests and SBOMs are kept. The next steps needed four things from
  them: Java, the packages and extensions of 2.0.1, and the canonical data. The packages, the extensions and the data were found again with their recorded
  digests, the data as an artifact of the first complete CI; Java is the same release, from an image by digest. **Nothing was generated again.** The rebuilt Synthea JARs are gone. No pending step needs them, and `rebuild.sh` makes them again: their
  digests are in its README.
- Offline tests: 222, all passed.

## 2026-12-28 — Phase 13, round 9: the FHIR servers on DuckDB 2.0.1, and the pins

- Ran the project with its servers on the native Docker engine and DuckDB 2.0.1: 18 of 18 steps. Two earlier runs were not valid, for faults of the test's set-up.
- Pinned DuckDB 2.0.1, PyArrow 26.0.1 and the two extensions by digest. The lock was installed under Python 3.12 in a container: the offline tests passed there, but
  for nine cases of `test_campaign_gate.py` that need `git`, which that image does not have; they pass on Python 3.14. The dashboard's image was built and loads the engine offline.
- One test had 2.0.1 as its example of a wrong version. It now takes a version that differs from the lock.
- The three snapshot exports of the Provider Access check run together: the step took 328 s, and 364 s before. The comparisons are the same 175.
- Docker Desktop started as the last run ended and took the socket, so the run's containers were not removed. The script now sees this, says so and touches nothing.
- Recorded the user's decisions on dbt and on the generator, and completed the provenance proposal. The rule in force is unchanged.
- One push to pull request 54 and one complete CI by hand on `5210050`: every functional job passed, in 23.6 minutes. No third run. This entry is later than that commit, and changes only documents.

## 2026-12-28 — Phase 13, round 10: the packages without proof, the scan, and the scale campaign prepared

- **Local only: no push, no CI, no campaign.** The candidate changed, so the complete CI of `5210050` does not cover it.
- Of the eight packages without any proof, three were removed or replaced by a pure version (psycopg-binary, watchdog, protobuf), pandas moved to an attested version, and PyArrow's
  signatures were found verified for the pinned file. cffi was rebuilt twice with the same bytes and PyYAML works without its native part; both wait for a place for our files. pydantic-core is open.
- Airflow's image installs the lock by digest, without dbt's native parser. That Airflow loads the DAGs was not checked.
- Scanned what the candidate runs, without network. Published corrections were taken: cryptography, certifi, msgpack, PostgreSQL's image, and an image of ours for the FHIR servers.
  Pillow was removed from the dashboard. 13 distinct critical findings are left to decide on ([counts](../phase-13-plan.md#inventory-and-static-scan-2026-12-28)).
- The old and the new dashboard show the same for the 43 series of the real history: 1,040 charts and 86 tables, no exception.
- The same code on DuckDB 1.5.6 and on 2.0.1 at 1x: 238 of 246 tables equal, the other 8 only in Splink's scores (2e-14 at the most).
- The project with its servers on the new images: 18 of 18 steps, on `a2215c2`: 143, 175, 112, 107 and 12 checks, CDC, the incremental publication and both audits.
  The 77 tables equal those of round 9 but for times, load identifiers and log positions. Two earlier runs were stopped by me, because the candidate had changed under them.
- The 175 questions of the CI were reconciled with the distinct codes, each asked again once: 29 codes are not checked ([table](../phase-13-plan.md#questions-and-codes)).
- `scale.yml` has a control: the same commit with only DuckDB changed. The gate refuses it as a campaign.
- One commit was made while a test of the CI's supply failed: the test did not know a Dockerfile with stages of its own. It was corrected in the next one.

## 2026-12-28 — Phase 13, round 11: the policy in force, three packages built here, and the critical findings

- **Local only: no push, no CI, no campaign.** The user adopted the levels P1 to P4 and authorised the builds, the FHIR servers' image as a candidate, and Airflow outside the baseline.
- **Contract 3.0.0.** The comparison with the source and the check of a publisher's signature are new programs of it. 149 negative controls, one or more for each condition, and
  275 planted defects, all noticed, in one consolidated run of a minute and a half on 20 processors. The controls found an error of mine: the result's format refused the names of the new reasons.
- **cffi, PyYAML and pydantic-core** are built from source without network, with the same digests in every build. In dbt, in the tokens and in the servers' checks they do what the published ones do; pydantic-core
  takes 0.095 s where the published one takes 0.089 s, in one short measurement. The build of cffi does not load on Airflow's older system, so that image takes the published one, and its build now fails if it does not load.
- **pydeck removed.** The dashboard shows the same for the 43 series: 1,040 charts and 86 tables, no exception.
- **The 13 critical findings** have an answer each, and no decision: 1 corrected, 10 absent, 1 not affected, 1 that does not apply. To get there, PostgreSQL's image has a corrected library and one
  module less, and the FHIR servers' package has some unused classes less. The test of that program found that my check missed the names inside the methods' signatures; corrected, it still finds nothing.
- The project with its servers, on Python 3.12 as the CI, the rebuilt packages and the three new images: 18 of 18 steps, on `7303dea`: 143, 175, 112, 107 and 12 checks, CDC, the incremental
  publication and both audits. The 77 tables equal those of round 10 but for times, load identifiers and log positions. What changed after that commit is the contract, the documents, a label of the
  FHIR image and Airflow's recipe.
- Not done: Airflow loading its DAGs; the high findings one by one; a check of the kinds of signature that Tomcat's and Debian's files have.
- The base images' build statements were read: nobody signed them, so they are P4.

## 2026-12-29 — Phase 13, round 12: the frozen candidate on GitHub, and what an approval still needs

- `b049564` was pushed without force, and one complete CI ran on it by hand
  ([52468784259](https://github.com/matheusjo83/payer-data-readiness/actions/runs/52468784259)): every functional job is green. `campaign` and `pipeline` are red
  only because there is no evidence of the scale campaign. The draft's light run is as expected.
- **The packages built here gave the same three digests on GitHub's machine**, and the other jobs took them from the cache after checking them again.
- 26 min 38 s, against 23 min 35 s. The build of the packages is a new first stage of 127 s. The job `data` was slower in every step, and used 1.8 times the processor time for the
  same work; the other two jobs with servers were not slower, so the machine is the likely cause. It was not shown.
- Checked again on the candidate's own files: the FHIR package gives the same digest when it is built from nothing. The image does not, so a decision has to name the file.
- The high findings were consolidated: 193 distinct, 134 of them excluded with evidence. The detail is private. **Some of the others have published corrections that change the content,
  so a scale campaign on this commit would not serve the release.**
- The publishers' attestations of 18 packages were verified. Of the 21 possible approvals of level P3 none is ready, and 10 already have a later version published.
- Not done: scale, merge, any approval, identity or exception. The contract was not changed.

## 2026-12-29 — Phase 13, round 13: one batch of corrections in the images and the packages

- Local only: no push, no run on GitHub, no scale campaign. What changed and why is in the
  [plan](../phase-13-plan.md#11-the-images-and-packages-of-round-13-2026-12-29), and the levels in the [policy](../provenance-policy-proposal.md#round-13-fewer-that-depend-on-p3-2026-12-29).
- **Images:** the two of PostgreSQL, the gateways' and the dashboard's are on a base with an attested build and only the C library. The FHIR servers' is on an attested image of Java.
  PostgreSQL and wal2json are built from source. The contract's own program verified the statements of both bases and of CPython.
- **Packages:** twelve are built from source, twice, equal but for the place where they were built. DuckDB has its two extensions inside, so the project no longer installs any.
  From 67 to 79 packages with their source shown, and from 19 to 4 with only the publisher's word.
- **Contract 3.1.0** reads GitHub's present statement of a release and OpenPGP signatures. No rule changed. 295 planted defects, all noticed.
- **High findings:** the round 12 totals were right (134), and its detailed table counted lines (144). The report now checks its own totals. The count of open ones fell from 59 to 10. None of
  the 10 has a corrected version published.
- **Critical findings:** of the 13, eight are gone with the component or by an update, five are left with evidence bound to the final files, for the user to decide. Comparing the base's libraries by upstream version showed one more, which its authors do not take for a defect.
- **Browser libraries:** the scanner does not open compiled JavaScript. The FHIR servers still served a page of the OpenAPI description, with an embedded library that has a high finding: that page and four
  libraries that nothing names were taken out, and the other 523 files of the package are the same. The dashboard's JavaScript has four high findings by its published versions, none of them applicable; they are now in the count.
- **Found and corrected on the way**, all mine: libffi was missing on the new base; the PostgreSQL client inside DuckDB was an old correction level; OpenSSL was compiled without optimization, with signatures 2.6 times slower;
  the round 11 method for the known exploited finding does not work on this binary, and a stronger one replaced it, with the old version as a control.
- **DuckDB's first builds took all the memory of this machine**, and the kernel ended the user's service manager. The sandbox of `spikes/sandbox/` needs it, so the run with servers used
  the same limits given by Docker, without a limit on what is written. A new login brings the manager back.
- **Tests on the final content** (`2aa4b2f`): 13 offline suites; the project with its servers, 18 of 18 steps (checks 143, 175, 112, 107 and 12, the change capture, a batch of changes, the incremental
  publication and both audits of references); 77 tables against round 11, 65 equal and 12 different only in times and identifiers of a run; the lost answer to a `COMMIT`, as before in the four cases; the
  dashboard's 43 series, all equal. The planted defects ran once, before the last change, which did not touch the contract.
- **Not tested here:** that a GitHub machine builds the same bytes. If it does not, the job `wheels` stops there. The first run builds DuckDB and takes longer than usual; the next ones find it in the cache.
- Not done: the complete CI and the scale campaign on this content; any approval, identity or exception.

## 2026-12-29 — Phase 13, round 14: the static report, the scope, PyArrow

- **Report:** `scripts/quality_report.py`, one HTML page from the history in gold or from the archive alone, with the standard library only. It is equal to the dashboard in 43 series, 15 benchmarks, 1,496 charts and 11,872 values.
  `make dq-check` reads it back; planted defects of each kind are noticed (`make dq-report-test`, offline, in the CI).
- **Scope:** `security/baseline.json` has the baseline, the optional services, the experimental ones (the FHIR servers and the dashboard, by the user's decision) and what is left out. A test holds it to Compose, the locks, the
  programs' imports and the CI. No check was removed: interoperability is tested with the experimental servers.
- **PyArrow:** the pipeline without network, twice, with the published build and with another builder's ([result and limit](../phase-13-plan.md#12-the-report-the-scope-and-pyarrow-2026-12-29)). The first try of the second run stopped at the
  start, because of the order of two versions of OpenSSL in the test's own setup; it was corrected and run again.
- **CI:** the installed files of the packages built here are compared with what was built, in the runner's Python and inside the images; and the runner's Python is recorded.
- **Correction of what was said before:** one library embedded in PyArrow is in its main library too, and not only in those for cloud storage. The pipeline's Python is not one of the evaluated images.
- The contract did not change, so its 295 planted defects were not run again. Its own tests were.
- Nothing in `dbt/`, `ingestion/`, `fhir/`, `legacy_db/`, the images or the locks changed since `2aa4b2f`.
- **Complete CI on `4b1d81e`:** stopped at `inputs` ([what it showed, and the cause](../phase-13-plan.md#12-the-report-the-scope-and-pyarrow-2026-12-29)). The mistake is from round 13, and the test that should have seen it did not read
  the CI's own steps. Corrected here with that test; the parts that only the CI and the scale benchmark do with the new images were then tried locally.
- The workflows ask for one exact Python, that of the images, and a test holds them to it.
- The runner's Python has no statement of origin: replaced by the images' ([why, and what was compared](../phase-13-plan.md#12-the-report-the-scope-and-pyarrow-2026-12-29)).
- `make dq-fetch`: the only step with the token computes nothing, and those that compute have neither network nor token. Tried on a real lakehouse with the public history: 71 of 71 checks.
- Not done: a complete CI on the corrected commit; the scale campaign; any approval, identity or exception.

## 2026-12-29 — Phase 13, round 16: the campaign isolated, then frozen

- **Scale benchmark:** preparation and computation apart, every step in the isolation of the CI and writing only where it has to ([how](../phase-13-approval.md#isolation-of-what-computes-in-both)). The gate asks for it.
- **Its evidence now has what the criteria compare:** fingerprints of every table and the identity decisions whole; `scripts/scale_tables.py compare`. Before, it had only totals. Processor time too.
- **The control's extensions** come by digest, before the computation.
- **Rehearsed here at 1x**, whole, with both engines and the real services, in a container without a way out. Stand-ins: `sudo` and `systemd-run`, whose limits Docker gave. The CI tries the real ones in the job `inputs`.
- **PyArrow:** the 48 raw FHIR tables, before only counted, compared by content from the files of the earlier runs.
- Nothing in `dbt/`, `ingestion/`, `fhir/`, `legacy_db/`, the images, the locks or the contract changed.
- **Complete CI on `fc6d630`** (run 52642307292, 27 minutes): every job green but `campaign`, and `pipeline` for it. The isolation held on the runner, with the write limits of the campaign.
- **The two campaigns on `fc6d630`** (control 52646539372, candidate 52650684275), whole and isolated at 1x, 10x and 30x. The gate refuses the control and accepts the candidate. No identity decision and no candidate pair differs; dbt's results are the same.
- **One value is above the tolerance, so nothing is accepted yet:** the probability shown in the review queue differs by 0.0001 in one row at 10x and six at 30x. It is rounded twice, to 6 and then to 4 decimals, which makes exact ties, and DuckDB 2.0
  rounds a tie of a floating-point number by its binary value. The scores behind them differ by less than 1e-13. The user decides: accept it as explained, or change the model and measure again.
- The machines of the two campaigns had different processors, so their times do not compare the engines.
- **PostgreSQL:** two more builds of the recipe, in other conditions, gave the same files, which are those in the images.
- Not done: the CI that reads the evidence, which waits for that decision; any approval, identity or exception.
- **Round 17, the CI that reads the campaign's evidence** (run 52654980286, by hand, on `fc6d630`, no push): all twelve jobs green, `campaign` and `pipeline` included, in 26 minutes. The gate names the candidate's run; the control is refused by the same program.
- **The user accepted the seven differences in the number shown** as [one specific deviation](../phase-13-approval.md#result-of-the-two-campaigns-2026-12-29). The original criterion stays not passed. The double rounding is in the backlog; no model changed.
- **PyArrow compared again with the exact file of the baseline:** the earlier comparison had used another file of the same version. The 246 tables are equal but for times and identifiers of a run. No new run: the ones that were kept were compared.
- **A correction:** the steps of the CI and of the campaign have no internet, and do reach the databases. That is not the isolation that level P3 asks for, so its approval can only be for the local context.
- Everything a person has to decide is prepared in the private evidence. Not done: any approval, identity, exception, push, merge or release.

## 2026-12-29 — Phase 13, round 18: decisions tied to where they hold

- **Contract 3.2.0,** stricter in every point. A decision or an exception names its architecture and its context, and lasts 90 days at the most. A critical finding whose code is there is released only by a
  condition that every recorded use enforces, by named images, with a configuration whose content the evaluation reads. The identity of a build names the file's digest. An image is known by the manifest of
  one architecture, and not by an index. 184 negative controls.
- **Why:** a decision about a library shared by several images would have counted for all of them, and in any context. And "no thread was seen" was a test, not a restriction.
- **Planted defects:** the whole set ran once on 337, and one was not noticed, for lack of a control; with it, it is. Reading the change again showed a mistake in how a profile was read (two comparisons
  of one argument are alternatives for the container runtime): corrected, with its test and one more defect, and the 15 defects of that part ran again. 338, all noticed.
- **[The local context](../local-sandbox.md),** which no document defined, now has a definition, and ran whole with the project's two PostgreSQL images and the profile that refuses threads.
- **A correction:** the earlier isolated run had the PostgreSQL of a Linux distribution, and not the project's images. The results are the same.
- **Digest of an image's content,** with modes, owners, links and attributes: equal in two builds from nothing. The images of the CI and of the campaigns stay tied to it only by the recipe.
- **Found, and open:** the system libraries that the pipeline's Python loads are [not in the inventory](../local-sandbox.md). The user decides whether they are platform or have to come in.
- Only light files changed since `fc6d630`, so its campaign still counts. Nothing was pushed. Not done: any approval, identity or exception.

## 2026-12-30 — Phase 13, round 19: the new candidate, local

- Branch `phase-13-candidate`, from `923cb6d`. Not pushed. `phase-13-integration` and the frozen `fc6d630` were not touched.
- **The system under Python:** the 15 packages of a Linux distribution that Python loaded are gone. A third image has Python, the packages and this project's libpq on the same attested base as the databases. Built again from nothing: 7,198 files, all equal, and libpq from the database's image.
- **One thread:** the three containers run under the profile that refuses a second one. What had to change is in `local_sandbox/sitecustomize.py` only. On the way: a pool of dbt's template reader, a thread of DuckDB's PostgreSQL
  extension, asynchronous work given to a thread that did not exist, and a recursive query that waits for ever with one thread, reproduced alone in a few lines, without the profile too.
- **Whole run, from a clean clone and with the documented instructions:** 23 steps ended well, the static report included. Against the run of round 18: 183 of 246 tables equal in everything, 53 different only in times, durations,
  positions and identifiers of the run, and 10 because the clone brought a newer NDC directory; dbt 402, 53 and 402, all equal. The clean clone corrected the instructions four times (the environment, the NDC input, `JAVA_HOME`, a whole JDK).
- **Refused for real:** without the profile, with an altered one, and with another image. No container started.
- `sqlparse` 0.6.1 instead of 0.6.0 (within dbt's range, equal to its source): the worst severity known raised a finding of the older one that had only been recorded.
- **Contract 3.3.0:** reads the launcher's record of each run; severities bound; the worst severity known. 205 controls, and one complete campaign on the final version: 377 mutations, all detected. The first try had a survivor:
  a new rule refused before an older one, whose control no longer reached it. The control was corrected and the campaign repeated whole.
- **Inventory:** the locale definitions of Debian in the databases' images had been left out. Nothing in the contract compares an image's files with the inventory: it was found by listing them.
- **Repository:** profile for the three databases in Compose, tried in a disposable project; content digests of the images in `ci_images.sh`; `CITATION.cff` 3.11.0; dbt's static page left out, because the notices of the libraries inside it are not delivered with it.
- Not done: no push, no CI, no campaign, no approval.

## 2026-12-30 — Phase 13, round 20: the candidate is frozen

- **The same NDC directory in both campaigns:** the control and the candidate shared a cache by the week, and nothing refused another file if it was gone. `scale.yml` has now `ndc_sha256`: another directory stops the run before it measures. The file stays with the run for 90 days, because the FDA keeps no old one.
- **The ten tables of round 19:** two runs with the same directory were compared, one with up to 105 threads and one in the closed context with one. Nothing differs but times, durations, log positions and identifiers of a run. So the ten came from the directory only, and one thread loses no result.
- **The number shown in the review queue:** the user set, before the campaigns, when a difference of 0.0001 in it is accepted ([rule](../phase-13-approval.md#tolerances)).
- **What ties what ran to what was evaluated:** the content digest of each image is in the launcher's list, in the record of the run and in the decision that names the images. Another content is refused by the launcher and by the contract.
  The record is not signed, and who can write on the machine can write it. The contract was not changed, so its planted defects were not run again.
- `CITATION.cff` has no `date-released`: valid by the format's schema, where it is optional.

## 2026-12-30 — Phase 13, round 20: the frozen candidate is run

- `8c081ab` pushed once, without force. Complete CI 52739616720: attempt 1 red in `prior-auth` (the HL7 validator could not open its session with the public terminology server) and, as expected, in `campaign`.
  With the user's authorization only the failed jobs ran again, once: green but for `campaign` and `pipeline`. The ten messages of the exchange were validated, without errors, and all 35 terminology requests were answered.
- Scale: control 52747467254, then candidate 52751918331, both with the same NDC directory. Within the criteria; one setting of the control's 1x was a different number, and why is in the result.
- Complete CI 52756749634 on the same commit: all twelve jobs green, `campaign` by the evidence of run 52751918331. 27.3 minutes, 75.2 of runner. Nothing was run again.
- Not run: anything local that needs Docker (the native daemon does not answer, and it was left alone), the mutation campaign (the contract did not change), and nothing in a cloud.

## 2026-12-30 — Phase 13, round 21: last review before the approval

- **PyArrow's OpenSSL, finding by finding:** its libraries keep their table of functions, so who calls what was read in the machine code. Of eleven findings that had one common reason (no network), ten need something that the file does not have or that nobody in it calls. One stays as an exception, with its own reason.
- **Corrected:** one common text for the findings of curl named three libraries, and curl is also in a fourth, which is loaded. End dates that had moved by some hours when the drafts were dated again are back to the first ones.
- **Contract:** not changed. Evaluated on the drafts, with uses that have to be refused, planted findings and dates before and after each end. Nothing is signed.
- New guide: [evaluating the baseline yourself](../security-evaluation.md). The user accepted the reading of the memory limit ([result](../phase-13-approval.md#result-of-the-two-campaigns-of-the-new-candidate-2026-12-30)).
- Not done: no push, no CI, no campaign, no image, no approval.

## 2026-12-30 — Phase 13, round 24: the inventory is read from the files, and a new candidate

- **Why a new candidate:** the inventory of `8c081ab` had what recipes and package lists said, and not all that the files have inside. A second look at every file found more than twice as many components, and critical findings in browser libraries inside dbt-core and Splink. No exception is allowed for those.
- **dbt-core 1.12.5 and Splink 5.0.0** are built here from their authors' source without the files for a browser or for Java ([list and reasons](../../security/rebuilds/inputs.json)). Licences and notices stay. No line that computes is changed. The files are gone from the wheels and from the final image, looked for by name and by content, also inside archives, with the earlier image as the control.
- **The engine** is built with OpenSSL 3.5.10, of the long-term series, in place of 3.6, whose support ended. Everything that had been read in the earlier file was read again in the new one.
- **Proof:** the fourteen packages built twice on this system's own Docker engine. Ten are equal byte by byte. The four with Rust differ only in the name of the directory where they were built. A first try had run on Docker Desktop without being noticed. It does not count, and was repeated.
- **Contract 3.4.0:** its own program reads each file, and the inventory has to explain everything that is seen. 177 tests; one complete campaign on the final version, 472 planted defects, all detected. That shows that the tests notice these defects, and not that nothing else can be missed.
- **Local context, whole, against `8c081ab` on the same inputs and the same NDC directory:** 185 of 246 tables equal in everything, 61 different only in times, durations, positions in the log and identifiers of the run. dbt 402, 53 and 402 results, all equal. Identity pairs, scores and decisions are among the equal ones.
- **A lost answer to a `COMMIT`:** the same behaviour and the same recovery with both engines.
- **Report and dashboard:** 43 series, 15 benchmarks, 1,496 charts and 11,872 values compared, no difference. The report from the archive has the same bytes with either build of the packages.
- **CI:** the job `offline` has 30 minutes in place of 15, because there are more planted defects. Nothing was taken out of it.
- Not done yet when this was written: push, CI, campaigns. Nothing is signed.
