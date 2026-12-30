# Backlog after v3.5.0

The original backlog ended with v3.5.0 (2026-11-16). This page plans the next phase: fixing the
limits the scale benchmark measured, making the FHIR APIs reliable under failure and load, and
strengthening the security and conformance evidence. It continues the numbering of the README
roadmap (Phases 1 to 7): Phase 8 is release v3.6.0, Phase 9 v3.7.0 and Phase 10 v3.8.0. v3.8.0
closes the phase: items found along the way go to the list at the end, not into a release, and
the scope does not grow past it. Phase 11 (v3.9.0, decided 2026-12-08 after v3.8.0) resolves the
findings of Phases 9 and 10 and the open items of that list; it adds no new scope.

The project stays an experimental reference architecture on synthetic data, runnable locally at
no cost. It is not a product and does not claim regulatory certification.

## Rules for every item

- **Design first.** Each item starts with a diagnosis and a technical design (alternatives and a
  recommendation), approved before implementation. Architectural decisions get an ADR in
  [`docs/adr/`](adr/).
- **Comparable evidence.** Thresholds, datasets, approval criteria and methods are not changed to
  get better results. When one has to change, the reason is written down and the old figure stays
  reproducible next to the new one. Earlier results are never deleted or overwritten, worse ones
  included; the v3.5.0 results stay as published.
- **Kinds of statement.** Results say whether a figure is measured, an estimate, a hypothesis, an
  experimental target or inconclusive, and list the known limitations and the hypotheses that were
  not confirmed.
- **Done** means: design approved; implementation, tests (positive, negative, boundary,
  regression) and CI green; CI time per step compared with the last run of `main`; results,
  limitations, reproduction steps and documentation updated; evidence tied to the commit; no known
  critical regression.

Classes: **required**, **recommended**, **optional**, **depends on investigation**. Complexity is
relative: S, M, L.

## Decisions (2026-11-28)

1. **Quality history:** an orphan branch, `quality-history`, holds the history durably (item 8.0).
2. **Demographics:** an additional synthetic scenario may use public name frequency distributions
   (U.S. Census Bureau surnames, Social Security Administration first names). The original
   scenario, hard cases included, stays as it is, and the new scenario's results are reported apart
   (item 8.5).
3. **Authorization server:** the earlier choice (a server written for the project, over Keycloak)
   is reopened. A comparative ADR decides it without assuming either outcome (item 10.1).
4. **ADRs:** new decisions get an ADR; the main earlier decisions get retrospective ADRs, marked as
   such, whose reasons come only from the documentation and the project's history. A reason those
   sources do not support is recorded as unknown, not reconstructed (item 8.10).

## Experimental method

Comparative campaigns record each stage apart, on the same runner type, configuration, seeds and
datasets:

| Stage | What it is |
|---|---|
| Historical baseline | the v3.5.0 figures as published (run 43761757360), not rerun |
| Rerun baseline | the v3.5.0 tag rerun with the current harness, in the same campaign |
| After the join fix | 8.2 alone |
| After the compiler | 8.2 and 8.3 |
| After the identity model | 8.2, 8.3, 8.6 and 8.7 |
| Release | v3.6.0 as released |

The additional demographic scenario (8.5) is reported in its own tables, so that a gain the
dataset brings is not attributed to the model.

## Diagnosis (2026-11-28)

Confirmed against the artifacts of the v3.5.0 scale benchmark (run
[43761757360](https://github.com/matheusjo83/payer-data-readiness/actions/runs/43761757360)) and
measured locally on a 30x lakehouse (DuckDB 1.5.6). Local timings come from a different machine
than the CI runner and serve only to locate the cost.

- **Terminology check.** At 30x the full dbt build took 2,786.2 s, of which
  `terminology_code_check` took 2,658.6 s (95.4%). The cause is the join plan, not the volume: a
  condition on the left table only (`c.code_system = '<system>'`) inside the `on` of each `left
  join` makes DuckDB use a blockwise nested loop join instead of a hash join, so every code is
  compared with every row of the NDC (219,258) and ICD-10-CM (580,747) references. On a 50,000-row
  input the NDC join took 7.7 s with that condition and 0.09 s without it. On a 30,000-resource
  sample the joins took about 88% of the model's time and the `eob_codes` ViewDefinition (JSON
  extraction) the rest, about 9 s. The sample's 198,000 coded elements hold only 44 distinct
  (system, code) pairs, because the generator draws codes from short lists.
- **Record linkage.** Splink's recall (model alone, before review; denominator: the legacy members
  the PBM shares, 92,801 at 30x) falls from 96.3% at 1x to 91.9% and 80.0%. At 30x, the cardholders
  whose ZIP code moved have 2.5% recall and account for 14,124 of the 18,576 false negatives; 15,739
  of the 17,725 pairs in review are below the automatic link probability (0.95), with a median of
  0.897. The prior probability that two random records match falls as 1/N, so the same evidence
  (same name, birth date and gender, another ZIP) is above 0.95 at 1x and below it at 30x. The
  legacy generator draws 15 first names and 14 last names (210 combinations for 150,000 people at
  30x) and uniform ZIP codes unrelated to the state, which also explains why 99% of the 67.4 million
  candidate pairs come from one blocking rule. `state` is not compared.
- **Deduplication.** The second Splink model, which merges duplicate cardholders within the PBM, has
  69.2% recall at the base volume (62.8% and 63.8% at 10x and 30x) and merged wrongly at 10x and 30x.
- **Quality history.** GitHub keeps artifacts 90 days. The first CI runs of `main` are from
  2026-09-30, so their artifacts expire on **2026-12-29**; every artifact carries GitHub's SHA-256
  digest. The local cache is under `data/`, which git ignores.
- **Already done** (not repeated here): the Payer-to-Payer consent is checked again at export, and
  the new payer revokes it by deleting the match group (v3.4.0); exports expire and a client may
  run at most two (v3.4.0); PAS notifications are persistent with an outbox and backoff (v3.5.0);
  the security check runs 74 checks (v3.2.0).
- **Confirmed gaps.** Export jobs live in memory only (`fhir/gateway/gateway.py`, `JOBS`) and their
  directory is removed at start; one member of a group cannot be revoked, nor can a member revoke
  through this payer; the authorization server keeps its signing key and tokens in memory and has
  no revocation, introspection or TLS; the FHIR APIs are not run at scale (HAPI on embedded H2,
  republished in full).
- **Documentation.** `docs/write-up.md` says the Payer-to-Payer consent is checked only at the match
  and that the PAS subscriptions live in memory (both changed in v3.4.0 and v3.5.0), does not cover
  the quality history or the scale benchmark, and its "Reproduce it" lists an older set of targets.

## Phase 8 – v3.6.0: Data quality at scale

Critical path: 8.1 → 8.4 → 8.6 / 8.7 → 8.8. Item 8.0 is independent and has a deadline; 8.2 and
8.3 are independent of the identity items and of each other's measurement.

### 8.0 Durable quality history

- **Class, complexity:** required, S–M. **Deadline:** archived before 2026-12-29.
- **Problem and evidence:** `make dq-history` rebuilds the history from CI artifacts, which expire
  after 90 days (see Diagnosis).
- **Goal:** rebuild the whole history from a clean clone without the artifacts, with every file's
  integrity checked.
- **Scope:** the orphan branch `quality-history`, written only by a workflow, append-only; each
  finished run of `main`'s CI and of the scale benchmark archived with its snapshot and a byte copy
  of its artifacts (checked against GitHub's digest); the collector and `make dq-check` reading it;
  a backfill of every artifact still available. **Out of scope:** datasets, lakehouse files, pull
  request runs, local runs; new snapshot fields (8.1).
- **Requirements:** idempotence, concurrent CI runs, integrity, no overwrite, recovery.
- **Acceptance:** `gold.quality_history` rebuilt from the branch alone equals the full collection
  row for row; a modified, removed or added-but-unlisted file fails the check; archiving twice
  changes nothing; the branch grows only by the runs' files.
- **Docs:** ADR, architecture.md (Data quality history), results.md, README.

### 8.1 Evidence package

- **Class, complexity:** required, S–M. **Depends on:** nothing.
- **Goal:** a common format for every experimental run: a manifest (commit, tag, dependency
  versions, runner and resource limits, seeds, dataset identity, rules version), raw and summary
  results, sanitized logs, SHA-256 checksums, reproduction steps and known limitations. The
  snapshot gains the fields it lacks (release, seeds, rules version); older runs keep them empty
  rather than inferred.
- **Scope:** the scale benchmark first, then the API benchmarks; the rerun baseline of v3.5.0.
- **Acceptance:** a package's checksums verify; the v3.5.0 rerun within the variation of the
  published figures, or the difference explained.

### 8.2 Terminology check: join plan

- **Class, complexity:** required, S. **Depends on:** 8.1 (for the measurement).
- **Goal:** remove the nested loop joins and keep the check's semantics.
- **Alternatives:** joins on (system, code) with the system as a column of each reference; checking
  distinct (system, code, service date) combinations and joining the counts back; materializing the
  references. Chosen from the query plans, not assumed.
- **Equivalence:** the new table against the old one with `except all` in both directions, at 1x,
  10x and 30x, so duplicate rows count; null codes, systems and service dates; codes valid in one
  ICD-10-CM fiscal year only, service dates outside every loaded release, NDC marketing start and
  end dates (inclusive bounds), an invalid code. Each case fails `assert_terminology_codes_valid`
  when it should.
- **Target (hypothesis):** at least 90% less time for the terminology check at 30x. Estimate from
  the local sample: fixing the joins alone gives about 90%, because the JSON extraction remains. The
  figure measured is reported whether or not it reaches the target.

### 8.3 SQL on FHIR compiler: one extraction per path

- **Class, complexity:** recommended, M. **Depends on:** 8.2, measured separately from it.
- **Problem:** the generated SQL calls `json_extract` up to three times per path step (null check,
  type check, cast). Every view built from the compiler pays it, not only the terminology check.
- **Acceptance:** 133 of 133 shareable tests of the SQL on FHIR suite still pass; view parity
  unchanged; each view's time measured before and after, and the terminology check's time after 8.2
  alone and after 8.2 and 8.3.

### 8.4 Identity evaluation method

- **Class, complexity:** required, M. **Depends on:** 8.1.
- **Goal:** measure before changing, for record linkage and deduplication separately. Calibration
  and evaluation datasets from different seeds (rules and thresholds tuned on calibration data
  only); pair metrics (precision, recall, F1, false positives and negatives by injected variation,
  candidate pairs, reduction ratio, pair completeness, review queue size) and cluster metrics
  (pairwise and cluster-level precision and recall of the merged persons); time and memory;
  precision-recall curves.
- **Acceptance:** the current models' figures reproduced by the new metrics; the baseline dataset,
  configuration and quality gates kept as they are.

### 8.5 Demographic scenario from public distributions

- **Class, complexity:** depends on investigation, M. **Depends on:** 8.4.
- **Goal:** an additional scenario whose first and last names follow the SSA and Census frequency
  distributions and whose ZIP codes agree with the state, keeping homonyms, frequent names, typos,
  missing values, moved addresses, inconsistent identifiers, duplicates and look-alikes at the
  original rates.
- **Constraints:** never a replacement for the original scenario; sources, versions, terms of use
  and the generation method documented; files pinned by URL and SHA-256, as the code systems are;
  results reported apart.

### 8.6 Record linkage at scale

- **Class, complexity:** required, L. **Depends on:** 8.4 (and 8.5 for its scenario).
- **Alternatives:** blocking rules that do not grow with the square of the volume; comparing
  `state` and partial ZIP codes; calibrating the prior and the thresholds from precision-recall
  curves on calibration data.
- **Acceptance:** no wrong automatic link (precision not lower than the baseline); recall higher at
  10x and 30x; fewer candidate pairs and a smaller review queue; `assert_identity_match_quality`
  unchanged; the trade-offs between precision, recall and cost documented. A wrong link between two
  people weighs more than a missed one.

### 8.7 Deduplication recall

- **Class, complexity:** required, M. **Depends on:** 8.4.
- **Problem:** 69.2% recall at the base volume, and wrong merges at 10x and 30x.
- **Goal:** find why the model misses duplicates (by injected variation, by threshold, by blocking,
  by clustering and transitive merges), then improve it.
- **Acceptance:** no wrong merge (`assert_identity_dedupe_quality` unchanged); recall higher at 1x,
  10x and 30x, or the reason it cannot be documented; pair and cluster metrics reported.

### 8.11 Birth date guard in record linkage and deduplication

Added on 2026-12-07, after item 8.5 (decided by Matheus Julio de Oliveira: option A of three, then
the guard of three designs), before 8.8 so that the consolidated benchmark measures it.

- **Class, complexity:** required, S. **Depends on:** 8.5.
- **Problem:** in the public-names scenario the models linked 27, 263 and 732 cardholders to the
  wrong member at 1x, 10x and 30x and merged different people (dedupe precision about 88%): people
  who share a rare first and last name and a ZIP code with a member but were born years apart. At
  1x every wrong link and merge had birth dates more than a year apart (Splink's birth date levels
  0 and 1), and one correct link of 2,981.
- **Alternatives:** a guard like the first-name guard (both birth dates known and more than a year
  apart: review, not an automatic link or merge); fixing the weight of the model's disagreeing
  birth date level by hand; dropping the term frequency adjustments of the names. The guard was
  chosen: it is local and visible, the other two change the model's calibration or remove the
  evidence that raised recall.
- **Acceptance:** no wrong automatic link or merge with birth dates more than a year apart, in both
  scenarios, at 1x, 10x and 30x; the original scenario's recall about unchanged; the review queue's
  growth reported; the evaluation seeds at 1x.

### 8.8 Consolidated benchmark

- **Class, complexity:** required, M. **Depends on:** 8.0 to 8.7.
- **Scope:** every stage of the experimental method at 1x, 10x and 30x, three runs each, with
  dispersion: time per component, full and incremental builds, CPU, memory, volume, throughput,
  identity quality and gate results.

### 8.9 Write-up up to date

- **Class, complexity:** required, S.
- **Scope:** the Payer-to-Payer consent at export, the persistent PAS notifications, the quality
  history, the scale benchmark and the v3.6.0 results; "Reproduce it" with the current targets.

### 8.10 Architecture decision records

- **Class, complexity:** required, S–M.
- **Scope:** `docs/adr/` with an index; retrospective ADRs for the main decisions already taken
  (among them DuckLake, CDC from the WAL, the SQL on FHIR compiler, HAPI behind a gateway, Splink with
  a deterministic baseline, the authorization server, the PAS outbox, the quality history), each
  marked retrospective, citing its sources (documentation, commits, pull requests).
- **Also:** a `CHANGELOG.md` and a `CITATION.cff` with v3.6.0.

## Phase 9 – v3.7.0: API reliability and performance

Detailed at design time. 9.1, 9.2 and 9.5 are independent; 9.3 follows 9.0 and 9.1.

| ID | Item | Class | Size | Depends on |
|---|---|---|---|---|
| 9.0 | Spike: can HAPI hold the 10x and 30x data? Publishing time, memory and disk on embedded H2, and what PostgreSQL would change; no architectural change assumed | required | S–M | 8.8 |
| 9.1 | Persistent Bulk Export jobs: IDs, states and transitions, parameters, concurrency, idempotence, recovery after a restart, expiry, file cleanup, ownership (the PAS notifications' pattern) | required | M–L | — |
| 9.2 | Individual consent and revocation: one member of a group, a member revoking through this payer, audit, exports started before the revocation defined explicitly | required | M | — |
| 9.3 | FHIR API benchmark with k6 (pinned Docker image): Patient Access, Provider Access, Payer-to-Payer, search, paging, Bulk Export, prior authorization; p50/p95/p99, throughput, errors; the volumes the spike shows feasible | recommended | M–L | 9.0, 9.1 |
| 9.4 | Failure matrix: restarts, interrupted processing, storage failures, duplicate requests, concurrency, expired tokens, revocation, reprocessing | recommended | M | 9.1, 9.2 |
| 9.5 | Prior authorization state machine: states, valid and invalid transitions, events, idempotence, concurrency, persistence, audit; a diagram and tests of the transitions implemented | required | S–M | — |

## Phase 10 – v3.8.0: Security and conformance

| ID | Item | Class | Size | Depends on |
|---|---|---|---|---|
| 10.1 | Comparative ADR on the authorization server (the project's own, Keycloak, others): SMART App Launch and Backend Services requirements, security, conformance, maintenance, operational complexity, integration with external suites, what the Open Finance API Readiness project learned; then its implementation (for example a persistent signing key with rotation, revocation, introspection) | required | M–L | — |
| 10.2 | Negative security tests beyond the 74 checks: wrong audience or issuer, invalid signature, credential reuse, another client's export, revoked consent; access audit without tokens in logs | required | S–M | 10.1 |
| 10.3 | Spike on external conformance suites (Inferno test kits for SMART, Bulk Data, CARIN Blue Button, PDex, CRD, DTR, PAS): kits, versions, coverage, effect of the missing TLS; passed, failed, skipped, not applicable and inconclusive kept apart | depends on investigation | M | 10.1 |
| 10.4 | Controlled security defect injection: a clean baseline, labelled defects, external suites and probes, expected against detected, masked and inconclusive cases | recommended, if 10.3 shows it feasible | L | 10.3 |
| 10.5 | Traceability matrix: guide, version, requirement, reference, component, test, result, evidence, limitation; built up from v3.6.0 on | recommended | M | — |

## Phase 11 – v3.9.0: Findings

Decided with the user on 2026-12-08: alternative A for 11.1, PostgreSQL by default for 11.2,
the issue on Inferno's SMART kit for 11.3. Done in the order 11.4, 11.3, 11.2, 11.1.

| ID | Item | Class | Size | Depends on |
|---|---|---|---|---|
| 11.1 | Provider Access about 15 times slower than Patient Access (9.3): a per-provider cache in the gateway, read again only when the attribution list or the opt-outs change (a cheap probe, like the revocation list); an opt-out must still apply to the next request; k6 before and after, target p50 at most twice Patient Access | required | M | 11.2 |
| 11.2 | HAPI on PostgreSQL by default (CI too) and an incremental publish (changes and deletions); CI time and 30x measured; the failure matrix's "a HAPI restart empties it" gets a check | required | M–L | — |
| 11.3 | Inferno (10.3): `authorization_endpoint` kept out of the Provider Access discovery, the kit-against-spec difference documented and reported to the kit; the validator ready for the kits' guides before they run | required | S | — |
| 11.4 | Found along the way: `logs/` ignored; the legacy database image pinned (base image digest and wal2json version); the DuckLake commit conflict reproduced if possible, fewer dbt threads against more retries measured, otherwise documented | required | S–M | — |

## Phase 12 – Target v3.10.0: FHIR Referential Integrity and Conformance Regression

Baseline: v3.9.0 at `7920c4d`. The first delivery (12.1) was approved on 2026-12-10.
Items 12.2 through 12.4 were authorized on 2026-12-10. Subsequent designs and the release require
their own approval. Continue to use the existing architecture, synthetic data and evidence conventions.

| ID | Item | Depends on | Acceptance |
|---|---|---|---|
| 12.1 | Versioned publication contract, profile-to-dbt traceability, permanent positive and negative fixtures, and mandatory pre-publication integrity | v3.9.0 | Reconcile each destination's models and profiles against its publication inventory and pinned profiles. Exercise all applicable array positions and nested paths, reject wrong-server targets, incompatible types and missing resources, distinguish contained and approved external references, and record four dimensions of coverage. Prove that the gate stops writes on every current publication entry point. Run the synthetic 1× workflow when Docker is available. |
| 12.2 | Independent HAPI post-publication audit | 12.1 | Verify references in each server's actual published data with no dependency on publisher state. Record retrieval completeness, target resolution and coverage per destination. |
| 12.3 | Incremental integrity and controlled server-side negatives | 12.2 | Audit after updates and deletes. Reuse the seeded-defect method to show detection against a clean baseline and report any masked or inconclusive cases. |
| 12.4 | Scale validation at 1×, 10× and 30× | 12.3 | Run an approved synthetic campaign using the existing scale harness. Capture time, memory, data volume and results for full and incremental publication, with comparable inputs. |
| 12.5 | CI gates, quality history, observability and release evidence | 12.1–12.4 | Extend the existing CI gates and append-only quality archive with audit metrics. Publish reproducible evidence and update technical documentation. Compare CI step times against main. Release v3.10.0 only after user approval. |

Item 12.1 is implemented and locally verified at 1×, including the existing incremental
publication checks. Item 12.2 is implemented and passed the independent audit on both HAPI
destinations at 1×. Item 12.3 passed the seeded incremental campaign, detected both controlled
HAPI defects and reproduced the clean audit after restoration. Item 12.4 passed initial and
incremental reference audits and no-op replay at 1×, 10× and 30×. The successful 30× retry
used a different dbt profile after a DuckDB buffer failure, with the FHIR settings held
constant. Item 12.5 adds two blocking HAPI audits to CI, after the initial publish and after
the incremental publish and HAPI restart, and records the audit metrics in the quality snapshot,
history and dashboard. Its first hosted CI run (48686589091) passed all four audits. CI took 35m07s,
3m03s more than main's 31m59s, mostly in the two audit steps (66 s and 70 s). Phase 12 is complete and released
as v3.10.0 ([results](results.md#fhir-referential-integrity-phase-12)). The v3.10.0 release requires user approval.
See the [work log](collaboration/WORK_LOG.md) for the commands, evidence and limitations.

## Phase 13 – Candidate v3.11.0: Security baseline

Started on 2026-12-24 from v3.10.0 (`659ffa0`), on the local branch `phase-13`. The first delivery
(the SQL of 13.1, the time zone of 13.2 and the first part of 13.3) was approved the same day; the
rest needs its own approval. v3.11.0 is a candidate number: the version is set only after the
compatibility results.

| ID | Item | Depends on | Acceptance |
|---|---|---|---|
| 13.1 | Engine: DuckDB 2.0.x with the matching DuckLake, PyArrow and dbt-duckdb | v3.10.0 | The SQL and the benchmark run on both versions with the same results. An inventory of the binaries read statically, for amd64 and arm64. On the new engine, with the same Synthea files: the same dbt nodes, types and results; identical identity decisions, any difference in a score measured and brought to the user, no tolerance created beforehand; no referenced file lost when a DuckLake commit fails; time and memory measured. The DuckLake catalog stays in format 1.0, if the tests allow it. Versions are pinned only then. |
| 13.2 | Synthea: data generated in UTC, and v4.0.0 rebuilt with updated libraries | v3.10.0 | The generation does not depend on the machine's time zone, and the zone is recorded. Two builds from the tag give the same digest. The records equal those of the official JAR in UTC; a difference of content stops the work. The JAR is named `pdr-synthea-4.0.0-rebuild.1.jar` and identified as an unofficial build. |
| 13.3 | A security contract independent of the cloud ([ADR 0013](adr/0013-security-contract.md)) | — | Schema, policy and approval checks kept apart, each rule with a negative control that is seen to run. Then the programs that produce the documents, defects planted with real tools, and the first evaluation of a published release, which has to find by itself what the evidence shows. |
| 13.4 | Joint validation and release | 13.1–13.3 | 13.1 and 13.2 are tested apart, then together once, on a frozen commit: the complete CI, the functional comparison and the contract. Release only after user approval. |

**Scope of the first baseline.** Required: the pipeline, with DuckDB, DuckLake, PyArrow, dbt, Splink,
the rebuilt Synthea and their transitive, native and embedded dependencies. The dashboard is a
candidate, evaluated apart. The HAPI server image, Airflow, the API services and the rest are
inventoried and *not approved* until evaluated. The HAPI libraries inside Synthea belong to Synthea,
not to the server image. While a component is pending, the whole solution is not declared secure.

**Experimental matrix.** One factor changes at a time:

| | Engine | Synthea | Time zone | State |
|---|---|---|---|---|
| E0 | DuckDB 1.5.6 | official | Brasília (UTC-3) | the local campaigns up to v3.10.0; historical |
| E1 | DuckDB 1.5.6 | official | UTC | **done** (2026-12-27): the control, with one thread ([plan](phase-13-plan.md#e1-the-control-2026-12-27)) |
| E2a | DuckDB 1.5.6 | rebuilt from the public source | UTC | ran, **not accepted**: [other data](phase-13-plan.md#e2a-the-rebuild-from-the-public-source-2026-12-27) |
| E2b | DuckDB 1.5.6 | rebuilt, with the official simulation resources | UTC | **accepted** for what this project uses ([plan](phase-13-plan.md#e2b-the-rebuild-with-those-resources-2026-12-27)) |
| E3a | DuckDB 2.0.1 | official, the files of E1 | UTC | [the same decisions](phase-13-plan.md#5-duckdb-201-on-the-pipeline-e3-2026-12-27); scores differ after the 14th digit |
| E3b | DuckDB 2.0.1 | the files of E2b | UTC | the same as E3a |

- E0 to E1 shows the effect of the time zone, E1 to E2b that of the rebuild, and E1 to E3a that of the
  engine. PyArrow, dbt-duckdb and the extensions change with the engine: every other changed
  dependency is recorded, and a difference calls for further runs that isolate its cause.
- Running a component with pending findings needs its own approval, and isolation.
- Existing evidence is reused where it is enough. The equivalence with other environments stays
  **NOT SHOWN EQUIVALENT** until there is evidence for another decision.

**CI time.** The last run of `main` (48695913653) took 39m21s, the longest of 14. The workflow is now
divided into jobs that run at the same time, with the new offline tests, on the branch only: 17 to 19
minutes are expected, and 20 to 22 in a slow run ([plan](phase-13-plan.md#3-the-ci)). The goal is 20
minutes. It has not run on GitHub.

**State on 2026-12-27.**

| ID | Done, locally | Still to do |
|---|---|---|
| 13.1 | SQL and benchmark; static inventory and provenance of the candidates; the new engine tested alone and on the pipeline, with a budget of threads; the memory of nested `repeat`, corrected in the compiler; the FHIR servers; the pins, as a candidate | the campaign at 1x, 10x and 30x, and its control ([strategy](phase-13-approval.md#the-control-and-the-candidate)) |
| 13.2 | UTC, data never replaced, incomplete runs refused, reset by an explicit list; the comparison and the isolated run; E1, E2a and E2b; the official JAR accepted as the external generator, in isolation (2026-12-28) | nothing that blocks; it is not distributed |
| 13.3 | contract 3.4.0, which compares each inventory with what the file says (2026-12-30), with the four levels of provenance the user adopted (2026-12-28) and decisions tied to architecture, context and enforced conditions (2026-12-29); scanner run and read on a real public artifact, for two architectures; an [inventory and static scan](phase-13-plan.md#inventory-and-static-scan-2026-12-28) of what the candidate runs; [fourteen packages, PostgreSQL and wal2json built here, on attested base images](../security/rebuilds/README.md); [evidence for each of the 13 critical findings](phase-13-plan.md#9-the-13-critical-findings-2026-12-28); the [scope of the baseline](../security/baseline.json), with the FHIR servers and the dashboard apart as experimental; the [static report](phase-13-plan.md#12-the-report-the-scope-and-pyarrow-2026-12-29); PyArrow compared with another build, without network | the user's decisions on the critical findings that are left, the high ones without a corrected version, the expected identities and the approval of level P3; what serves on the network and has only its publisher's word; the first evaluation of a release |
| 13.4 | the CI divided into jobs; the campaign's evidence, the pinned inputs, and the work without network, tried with stand-ins; two complete runs on GitHub, the second with every functional job green (on `5210050`, before the changes of round 10), and a third on `b049564`, before those of round 13 | a complete run of the present candidate; the scale campaign; the release |

## Future perspectives (not planned)

Extensions of the prior authorization exchange (more services per request, partial decisions,
updates, cancellations, more documentation, reprocessing, dynamic questionnaires, CQL) are not part
of this phase and carry no commitment. The state machine of the current flow is item 9.5.

## Found along the way

Problems outside the current items. They are not added to a release automatically.

- A `logs/` directory (dbt's log) appears in the repository root and is not ignored by git.
  **Fixed** in item 11.4 (`.gitignore`).
- The scale benchmark's "pipeline of another ref" laid the ref's `dbt`, `ingestion`, `legacy_db`
  and `fhir` over the harness commit's, so files only the harness had stayed: the first run of 8.8's
  campaign (47930189592, pipeline `026d9cc`) failed at 10x on 8.11's unit tests run against the
  older models. In 8.2's campaign both stages also built `identity_eval_metrics` and
  `identity_pr_curve` (item 8.4) and their test, and the rerun baseline ran 8.2's unit tests: at
  30x about 9 s of model time (0.2% of the rerun baseline's build, 2% of the after-joins one), and
  the rules version of those runs is not their pipeline's. **Fixed** (2026-12-07, before 8.8's
  campaign): the step removes those directories before checking out the ref's; 8.8's results
  report the extra models' time in the reused runs.
- The legacy database image is built from `postgres:16` (a moving tag) with an unpinned
  `apt-get install postgresql-16-wal2json`; two local runs of 8.1 recorded different image ids for
  it (found by the evidence comparison). **Fixed** in item 11.4: the base image pinned by digest
  (PostgreSQL 16.16 on Debian 13.8) and wal2json by its package version (2.7-2.pgdg13+1).
- The change batch (`legacy_db/seed/simulate_changes.py`) is not repeatable with a seed: it picks
  rows with Postgres's `ORDER BY random()` and uses the clock, so the figures after it vary between
  runs with the same seed (found by the first `scale-evidence` comparison). It bears on 8.2's
  campaign. **Fixed** (2026-11-30, before the campaign): with `--seed` and `--as-of` the batch
  picks rows with Python's seeded generator over rows read in a fixed order and runs on a fixed
  clock; `make change-batch-test` (in CI) runs it twice in throwaway databases and compares every
  table row for row, and two local 1x benchmarks gave the same data metrics after it (only times,
  resources and CDC latencies differ).
- One of four local 1x benchmarks (2026-11-30) failed in `dbt_rebuild`: DuckLake could not commit
  `fct_claims` (`duplicate key value violates unique constraint "ducklake_snapshot_pkey"`, after
  the 10 retries of `ducklake_max_retry_count`); the rerun passed. dbt runs 4 models at once
  against one catalog; whether that is the cause is not established. Item 11.4: reproduced by
  `spikes/ducklake/stress.py` (workflow `ducklake-stress.yml`) 3 times in 100 dbt runs with
  DuckLake's default of 10 retries, never in 40 with 100, which `dbt/profiles.yml` now sets (see
  the results).
- 2026-12-07: tx.fhir.org changed its answer for the NUBC revenue codes (licensed, not
  distributed): instead of "could not be found" it reports each code as unknown in a version 1.0.0
  of the code system, with an information issue that the code system could not be resolved, and
  the CARIN required binding then fails on it. The FHIR validation failed in CI with no change in
  the data (pull request #42, documentation only). **Fixed**: `fhir/validate.py` counts these two
  errors as unverified only when the same outcome says the server could not resolve that
  undistributed code system, and a binding error only when all its codes are from such code
  systems; `make fhir-validate-test` (in CI) checks the classification, both ways.

- Phase 9 (item 9.3): Provider Access about 15 times slower than Patient Access (p50 about 890 ms):
  every request reads the attribution list and every opt-out from HAPI, uncached. Planned for
  Phase 11 (v3.9.0): a per-provider cache in the gateway, read again only when the list or the
  opt-outs change. **Done** in item 11.1.
- Phase 9 (item 9.0): HAPI's in-memory H2 runs out of memory at 10x and empties on a restart;
  PostgreSQL holds 30x. Planned for Phase 11: HAPI on PostgreSQL by default, with an incremental
  publish. **Done** in item 11.2.
- Phase 10 (item 10.3): Inferno's SMART kit requires `authorization_endpoint` of a Backend
  Services-only server, which SMART 2.2.0 makes conditional; reported as
  [inferno-framework/smart-app-launch-test-kit#121](https://github.com/inferno-framework/smart-app-launch-test-kit/issues/121),
  the Provider Access discovery left as it is. Three CARIN tests could not reach the validator while
  it installed a package on demand; planned for Phase 11: load the guides' packages first. **Done**
  in item 11.3: the cause was the validator killed for memory after the warm-up; restarted before
  each kit, every test reaches it.

- Phase 13 (scale campaigns, 2026-12-29): the probability shown in `identity_review_queue` is rounded twice, to 6 and then to 4 decimals, so a tie can be shown
  differently by two versions of the engine ([seven cases](phase-13-approval.md#result-of-the-two-campaigns-2026-12-29)). **To do:** round once, from the score itself, by one explicit and deterministic rule
  for what is shown (for example a decimal type, with ties away from zero), used wherever a score is shown; with tests for exact ties, for values on both sides of a tie and on every engine in use. It changes a model, so it needs a new campaign.
- *Done on `phase-13-candidate` (2026-12-30):* the version in `CITATION.cff`, the content digest of the databases' images in the CI and in the campaign, and the [local context](local-sandbox.md) started from the repository.
- Phase 13: that every file of an image belongs to an artifact of the inventory was checked by a script outside the evaluation. Another content than the one that was checked is refused, by its digest. **To do:** make it a step of the evaluation.
- Phase 13: `pgbench` is in PostgreSQL's images only because the local context tries a thread with it. **To do:** a smaller program for that, and leave it out.
- Phase 13: with one thread, DuckDB 2.0.1 waits for ever on a recursive query that reads Parquet in its recursive part, unless `disable_parquet_prefetching` is on. **To do:** report it to its authors with the small case.
- Phase 13: the CI and the campaign run Python on the runner's system. **To do:** run them in the pipeline's image, so that what is measured and what is evaluated have the same libraries.
- Phase 13 (2026-12-30): in one run of the CI the HL7 validator could not open its session with the public terminology server, and stopped before it read a message. The server probably did not answer for a moment;
  the proxy's log was not kept, so the cause is not proved. **To do**, after v3.11.0: a few more tries, with a wait that grows and varies; a failure of the service told apart from a failure of the validation, and still red;
  the proxy's log kept, without contents (all three **done** on the same day, `scripts/tx_proxy.py` and `fhir/validate.py`); measure how often the service answers and how fast; and see whether answers can be kept, with their version and an end date.
- Phase 13 (2026-12-30): the engine is built with a series of OpenSSL whose support ended, and what a scanner says about such a series is incomplete: new advisories do not name it. **To do:** build it with a series
  that is supported, preferably a long-term one; (**done** on the same day for the engine, with 3.5; PyArrow's copy waits for its authors); and let the evaluation ask, of each native library, whether its series is still supported, so that silence does not count as an answer.
- Phase 13 (2026-12-30): the inventory left out components that lists made from build files do not name, and nothing compared it with the files. **Done:** contract 3.4.0 reads each file again
  ([ADR 0013](adr/0013-security-contract.md#an-inventory-is-compared-with-the-file)). **To do:** marks for more native libraries, and a way to find the version of a copy that names none.
- Phase 13 (2026-12-30): dbt-core and Splink carry browser pages with old libraries inside. **Done:** both are built here without them. **To do:** report it to their authors; use dbt's page again in the baseline when it has none of them.
- Phase 13 (2026-12-30): the script that compares two campaigns asks for the same memory limit in MB, and the protocol for the same share of the machine's memory. **To do:** compare the share, and the limit that results on each machine; ask for equal numbers only where the protocol does.
- **Candidate v3.11.1, required by the end dates of v3.11.0's reviews:** no library of a series without support. DuckDB's part is done in v3.11.0; a newer PyArrow, or one built here if its authors do not deliver a suitable one; Python and cryptography when their corrections exist.
  Then a new inventory, the decisions that change, the CI, the campaign that they ask for, and the comparison with v3.11.0. OpenSSL announced corrections for 2027-01-26: a forecast, and no other supplier has given a date. A review that ends before v3.11.1 is ready ends all the same.

## Status

| ID | Status |
|---|---|
| 8.0 | done (PR #32, 2026-11-29; results in [results.md](results.md#durable-archive-item-80)) |
| 8.1 | done for the scale benchmark (PR #34, 2026-11-30; results in [results.md](results.md#evidence-packages-item-81); ADR [0002](adr/0002-evidence-packages.md); the v3.5.0 historical baseline packaged in [`evidence/`](../evidence/)); the acceptance rerun of v3.5.0 ran in the 8.2 campaign (three runs): within the historical figures' variation at 1x and 30x, not at 10x, where the historical run is the fastest of five and its CPU model is unknown ([results.md](results.md#evidence-packages-item-81)); the API benchmarks' packages come with 9.3 |
| 8.2 | done (PR #36, 2026-11-30; campaign of six runs 2026-11-30/12-01, results in [results.md](results.md#terminology-check-join-plan-item-82)): the terminology check 92.8% faster at 30x (median 2,677.3 -> 192.7 s; target 90%), 93.1% at 1x and 92.7% at 10x; EXCEPT ALL 0 rows both ways at 1x, 10x and 30x; the 256 data metrics equal between stages |
| 8.4 | done (PR #37, 2026-11-30; evaluation runs 2026-12-07, results in [results.md](results.md#identity-evaluation-on-other-datasets-item-84)): seeds 1001-1003 at 1x and 1001 at 10x/30x, with seed 42 rerun on the same commit; linkage recall within 0.12 points of the calibration at 1x and 0.6 at 10x/30x; one wrong link at 1x on seed 1002 (a same-name non-member and a member with no legacy birth date, the known limit of 8.6), so the 1x linkage gate fails on one evaluation dataset of three |
| 8.3 | merged (PR #38, 2026-11-30): one json_extract per path step (bound once); at 1x the views 48–60% faster, output equal, 133/133 shareable tests; 10x/30x in item 8.8's after-compiler stage |
| 8.7 | merged (PR #39, 2026-11-30): first-name guard (level >= 2) and state comparison in the dedupe; 1x recall 67.0% -> 96.8% (seed 42), 70.1% -> 95.9% (seed 1001), 0 wrong merges; 10x wrong merges 3 -> 0 and 30x 4 -> 2, recall unchanged at both (reason in architecture.md) |
| 8.6 | merged (PR #40, 2026-12-01): first-name guard (level >= 2), day-month swapped birth date level, blocking first+last name+birth year; wrong links 10x 6 -> 3, 30x 2 -> 1; candidate pairs -97%; recall about unchanged (1x -0.6/-0.8 points, 10x -0.1, 30x +0.0) and review queue about unchanged: the state comparison's recall gain (30x 92.8%) came with 19 wrong links (homonyms of this generator) and was left out (architecture.md) |
| 8.5 | done (PR #45, 2026-12-07; [ADR 0003](adr/0003-public-names-scenario.md); results in [results.md](results.md#public-names-scenario-item-85)): the public-names scenario (`--names public`) with the original unchanged (same dataset fingerprint at 1x/10x/30x); linkage recall 96.4-96.8% and dedupe recall 95.6-99.0% at every factor (original 80.0% and 62.7% at 30x), but 27/263/732 wrong links and dedupe precision about 88%: the generator's `same_name` look-alikes, whose rare shared name and ZIP code outweigh a different birth date; follow-up left for a decision |
| 8.11 | done (PR #46 merged 2026-12-07; results in [results.md](results.md#birth-date-guard-item-811)): original scenario unchanged (seeds 42, 1001-1003); public names: wrong links 27/263/732 -> 0/2/9, wrong merges 13/133/388 -> 0/0/8, review +25/+235/+604 (linkage); the rest are records with no birth date and twins |
| 8.8 | done (2026-12-07; results in [results.md](results.md#consolidated-benchmark-item-88)): six stages at 1x/10x/30x, three runs each (8.2's six reused, nine new, three with public names); full build at 30x 2,814 -> 201 s (-92.8%), whole benchmark -91.5%, peak memory 8.5 -> 9.7 GB of an 11 GB limit |
| 8.10 | done (2026-12-07): eight retrospective ADRs (0004-0011) with their sources; CHANGELOG.md and CITATION.cff (version 3.6.0, released 2026-12-08) |
| 8.9 | done (2026-12-07): the write-up covers the consent at export, the persistent PAS notifications, the quality history, the scale benchmark and Phase 8's results; "Reproduce it" lists the current targets |
| 9.5 | done (PR #48, 2026-12-08; results in [results.md](results.md#fhir-api-in-operation-phase-9)): the transitions in one table, `decide()` under a row lock, `InvalidTransition` (409), every transition tried recorded in `pas_notify.transition`; checks in `fhir-prior-auth-check` (state machine group) |
| 9.1 | done (PR #48, 2026-12-08; results in [results.md](results.md#fhir-api-in-operation-phase-9)): jobs and files in the legacy database (schema `bulk_export`, `fhir/gateway/export_jobs.py`), six states, the per-client cap counted in the database, a job interrupted by a stop run again from scratch at startup (its upstream job deleted), finished jobs kept across a restart; files as `bytea` (minor detail: one store for rows and files, no orphan file possible); each gateway instance keyed by its public base; checks in `fhir-provider-api-check` (export jobs: restart) |
| 9.2 | done (PR #48, 2026-12-08; results in [results.md](results.md#fhir-api-in-operation-phase-9)): the new payer revokes one member (`PUT Group`, `member.inactive` true, final, idempotent); a member revokes through this payer (legacy `mbr_p2p_rvk`, CDC, dbt `fhir_p2p_consent_revocation`, base R4 Consent, published); exports leave revoked members out at start and before writing (so a revocation during a run applies), finished files holding them answer 410; audit `p2p_consent.revocation`; minor details: payers get `Group.u`, the files record their members (`bulk_export.output.members`); checks in `fhir-provider-api-check` (consent: one member) |
| 9.0 | done (PR #48, 2026-12-08; [results.md](results.md#hapi-at-10x-and-30x-item-90)): H2 (in memory) ran out of memory at 10x and 30x after about 300,000-360,000 resources; PostgreSQL took the 2.53 million resources of 30x in 109 minutes, 21.9 GB on disk, reads fast; moving to PostgreSQL left for Phase 10; `scripts/scale_api.py` (`make scale-api`), the scale workflow's optional `api` input (h2, postgres or both, with a publish budget); HAPI on PostgreSQL through `docker-compose.hapi-postgres.yml` (one container, a database per server); startup, publish per model, a few reads, peak memory and disk; one run at 1x/10x/30x (48026811578) |
| 9.4 | done (PR #48, 2026-12-08; results in [results.md](results.md#fhir-api-in-operation-phase-9)): the failure matrix in architecture.md (20 failures, each with what happens and the check that covers it, or "not checked"); `make fhir-failure-check` in CI (expired token, six exports at once, duplicates, the legacy database stopped and started, the FHIR server off the network and back); found along the way: a HAPI restart empties the server (embedded H2), in the matrix; fixed: the database or HAPI down answered 500 (now 503 with Retry-After), and an export running while the database was down stayed in progress until a restart (its start and result writes are now retried); minor detail: a payer client with 5-second tokens (`failure-check`, `token_seconds`) |
| 9.3 | done (PR #48, 2026-12-08; [results.md](results.md#fhir-api-benchmark-item-93)): no errors in about 29,000 requests; Provider Access about 15 times slower than Patient Access (p50 890 ms: every request reads the attribution list and every opt-out, uncached), a finding left for Phase 10; `make fhir-perf` (k6 2.4.0 pinned by digest, `perf/prepare.py`, `perf/k6/api.js`, `perf/report.py`), five scenarios at once, p50/p95/p99, throughput, errors, the export jobs' time, an evidence package; workflow `perf.yml` (by hand, and on pull requests that change it); a report, not a gate; minor details: three minutes (the tokens last five), PAS `$submit` left out (it writes requests), the base volume (9.0 measures 10x/30x) |
| 10.1 | done (PR #49, 2026-12-08; [ADR 0012](adr/0012-authorization-server-compared.md), results in [results.md](results.md#security-and-conformance-phase-10)): Keycloak 26.8.2 probed (an hour-long assertion accepted, `aud` ignored, no `patient` in the token response, 28–31 s and about 1 GB to start); the project's server kept (alternative 1) and hardened: state in the legacy database (schema `smart_auth`), key rotation (`make fhir-auth-rotate`), revocation (RFC 7009) and introspection (RFC 7662), checked across a restart |
| 10.2 | done (PR #49, 2026-12-08): negative tokens, access audit (`access_audit.request`, the token's `jti`, never the token), no token in any container's log, tokens masked in a query; the gateways' revocation mode chosen by measurement (`make fhir-revocation-bench`): the list (every 5 s) costs nothing measurable, introspection about 19 ms and 16% of the throughput; minor details: the gateways require a `jti`, a stale list for 60 s answers 503 |
| 10.3 | done (PR #49, 2026-12-08; spike, a report): seven Inferno kits pinned to commits run headless in `inferno.yml`; Bulk Data 2.0.0 and SMART 2.2.0 comparable (12 differ by design: the plain `$export`), CARIN, PDex, CRD, DTR and PAS at other versions (inconclusive by version); found and fixed: CORS on the discovery documents; found: `authorization_endpoint` (kit stricter than SMART 2.2 for a Backend Services-only API), the validator installing packages on demand |
| 10.4 | done (PR #49, 2026-12-08): twelve labelled defects, each alone; first run as expected for nine, D05 masked by the answer check as expected, two blind spots of the project's checks (wrong `client_assertion_type`, no `expires_in`) seen only by Inferno and now checked, and Inferno's discovery found not to check `private_key_jwt` |
| 10.5 | done (PR #49, 2026-12-08): `docs/traceability/requirements.csv` (51 requirements the project implements), `make traceability` in CI, failing on a missing or failed check |
| 11.4 | done (PRs #50 and #51, 2026-12-08; [results.md](results.md#ducklake-commit-conflict-item-114)): `logs/` ignored; the legacy database image pinned (base image digest, wal2json version); the DuckLake commit conflict reproduced 3 times in 100 dbt runs with the default 10 retries, never in 40 with 100, which `dbt/profiles.yml` now sets (one thread also avoids it, at about 70% more time) |
| 11.3 | done (PRs #50 and #51, 2026-12-08; [results.md](results.md#inferno-item-113)): `authorization_endpoint` left out of the Provider Access discovery, reported as smart-app-launch-test-kit#121; the validator mounts the kits' guide tarballs and loads them first, and is restarted before each kit (it was killed for memory after the warm-up): every test reaches it; found once it did and fixed: the Provider Access CapabilityStatement's `oauth-uris` without `authorize` (left out for Backend Services only, checked) |
| 11.2 | done (PR #50, 2026-12-08; [results.md](results.md#hapi-on-postgresql-and-the-incremental-publish-item-112)): HAPI on PostgreSQL (`fhir-db`) by default, H2 kept for `make scale-api`; the incremental publish (191 and 198 of about 42,600 resources sent after the change batch, a second publish sends nothing, a restart keeps the data) checked in CI by `make fhir-publish-check`; `make fhir-reset`; the first publish 207 -> 122 s in CI; found and fixed: HAPI's reused counts, the state table race, an interrupted export's leftover files; the incremental publish at 30x not measured |
| 11.1 | done, target not met (PRs #50 and #51, 2026-12-08; [results.md](results.md#provider-access-cache-item-111)): the gateway caches each attribution list and the opt-outs and asks only whether they changed (a conditional read, Consent's type history); Provider Access p50 about 890 ms -> 55-93 ms, 1.7 -> 20 requests a second, an opt-out still applies to the next request; 2.5-4.4 times Patient Access against a target of 2 |
| 13.1 | in progress (2026-12-24, local): the SQL lambdas DuckDB 2.0 removed are gone, and the benchmark reads its input as a relation (`make sql-lambda-test`); static inventory and provenance of the candidate binaries for both architectures, kept outside the repository; [isolation plan](phase-13-plan.md#2-isolation-for-e1-and-the-test-of-the-new-engine); nothing has run on DuckDB 2.0 |
| 13.2 | in progress (2026-12-24, local): generation in UTC, recorded, and never over existing data (`make synthea-timezone-test`); [design of the rebuild](phase-13-plan.md#1-rebuild-of-synthea-v400-132-run-e2); no data generated and nothing built |
| 13.3 | in progress (2026-12-24, local): schema, policy and approval checks, and the collection of reports (`make security-contract-test`, `make security-contract-mutations`), on synthetic data; no scanner run, no real artifact evaluated, not a CI gate yet |
| 13.4 | not started |
