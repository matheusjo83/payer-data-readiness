# Legacy payer data migration checklist

A checklist for moving a legacy payer warehouse into a lakehouse whose data can back FHIR APIs,
analytics and AI. It comes from building this repository, so each item says why it matters and
where the repository shows it. Items marked **Not covered here** matter in practice but are outside
what this project demonstrates.

Use it as a starting point, not a standard. Adapt the items to your sources, regulations and
platform.

## 1. Baseline the source before moving anything

- [ ] **Inventory tables, keys and constraints actually enforced.** Legacy schemas often declare
  keys they never enforce, or enforce none. Your models have to handle what the data contains, not
  what the schema claims.
  *In this repo:* `legacy_db/init/01_schema.sql` (no foreign keys, dates as `VARCHAR(8)`).
- [ ] **List the known data issues and their expected rates.** Duplicates, invalid codes,
  unparseable dates, orphan records, broken references. Without a baseline you cannot tell whether
  the migration fixed, hid or introduced a problem.
  *In this repo:* the injection rates at the top of `legacy_db/seed/generate_legacy_data.py`.
- [ ] **Find records you can identify independently of the pipeline.** A set of known-bad records,
  found by a query or a manual review, lets you check detection against ground truth instead of a
  rate.
  *In this repo:* the orphan lines (`C9…`) and unknown members (`M9…`) traced in the [results](results.md#data-quality).
- [ ] **Check test data for artifacts of how it was produced.** Synthetic or masked data can create
  "issues" that are really side effects of generation. Investigate surprising rates before you
  report them.
  *In this repo:* the 25% outside-eligibility artifact, fixed in Phase 3 (see `docs/write-up.md`).

## 2. Ingest without losing changes

- [ ] **Choose the capture method on purpose.** Compare log-based CDC, triggers, timestamp
  watermarks and full snapshots against three questions: do you need deletes, can you change the
  source, and does every table have a reliable update timestamp?
  *In this repo:* log-based CDC with a Postgres replication slot (`ingestion/cdc_legacy.py`).
- [ ] **Start CDC before the initial snapshot.** Create the replication slot, or record the log
  position, before copying the tables, so changes committed during the copy are not lost.
  *In this repo:* `snapshot()` in `ingestion/cdc_legacy.py`.
- [ ] **Release source changes only after the target commits.** Read, write in one transaction
  together with the position you reached, and only then acknowledge. Store that position in the
  target so a crash between the two steps never applies a batch twice.
  *In this repo:* `peek` → lakehouse transaction with `bronze._cdc_state` → `pg_replication_slot_advance`.
- [ ] **Keep raw changes append-only and derive current state.** An append-only change log keeps
  history and lets you rebuild state after a bug; overwriting in place does not.
  *In this repo:* `bronze.legacy_<table>_changes`, and the incremental `silver.cdc_current__<table>`.
- [ ] **Maintain the current state incrementally, and prove it equals a full rebuild.** Apply only
  the changes past a watermark, keep deletes as tombstones so the watermark stays exact, rebuild
  when the history no longer continues (a truncate, a new snapshot), and compare the result with a
  full rebuild up to the same watermark and with the source.
  *In this repo:* macro `cdc_current_state`, `assert_cdc_current_state_matches_full`,
  `scripts/cdc_reconcile.py`, `make cdc-check` in CI.
- [ ] **Handle truncates, deletes and bulk writes.** Test a full reload (`TRUNCATE` + `COPY`), not
  only single-row changes. Bulk writes can share one log position across many rows.
  *In this repo:* `_op = 'T'` handling and the `_seq` tie-breaker.
- [ ] **Make both load paths agree on representation.** Snapshot and change paths can render the
  same value differently (for example, padded `CHAR(n)` values).
  *In this repo:* `normalize()` in `ingestion/cdc_legacy.py`.
- [ ] **Record every load.** Source, target, rows, start, end and status for each step. Reliability
  metrics can only be computed from what was logged.
  *In this repo:* `bronze._load_log` and `gold.load_reliability`.
- [ ] **Monitor replication lag and retained log.** A slot that nobody consumes keeps growing on
  the source database. Cap the retained log, alert from outside the loader (the lag grows when the
  loader is down), and decide what happens when the cap is hit.
  *In this repo:* `max_slot_wal_keep_size`, `make slot-check` in its own DAG, `gold.cdc_slot_lag`,
  a new snapshot when the slot is lost, and `make slot-drill` to prove it.

## 3. Reconcile continuously

- [ ] **Compare rebuilt state with the source, row by row.** Counts can match while values differ.
  Compare full rows in both directions (`EXCEPT ALL`).
  *In this repo:* the reconciliation run after every CDC test (reported in the [results](results.md#change-data-capture-latency-phase-2)).
- [ ] **Measure source-to-target latency from commit time.** Use the source commit timestamp and
  the arrival time, not the job schedule. Know whether latency comes from polling or from
  processing.
  *In this repo:* `gold.cdc_latency`.
- [ ] **Account for clock skew** when the source and the target run on different hosts.
  **Not covered here** (single machine).

## 4. Model in layers with explicit contracts

- [ ] **Separate raw, conformed and business layers.** Raw keeps what arrived; conformed
  deduplicates, types and decodes; business models answer questions.
  *In this repo:* bronze, silver (`dbt/models/staging`) and gold (`dbt/models/marts`).
- [ ] **Decide how to resolve duplicates, and record that it happened.** Pick a survivorship rule
  and keep a flag, so the deduplication stays visible downstream.
  *In this repo:* `stg_legacy__members` (latest version wins, `had_duplicates`).
- [ ] **Parse legacy encodings in one place.** Text dates, sentinel values such as `99991231` and
  single-character codes belong in the conformed layer, documented.
  *In this repo:* `stg_legacy__eligibility`, `stg_legacy__claims`.
- [ ] **Build the standard denominators.** For payers, member months are the base for utilization
  and cost metrics.
  *In this repo:* `gold.fct_member_months`.

## 5. Test data quality with intent

- [ ] **Split tests into errors and warnings on purpose.** Invariants that must hold (keys, allowed
  values) fail the build. Known source issues warn and are counted, so the pipeline keeps running
  and the issues stay visible.
  *In this repo:* `severity: warn` in `dbt/models/staging/legacy/_legacy__models.yml`.
- [ ] **Publish a scorecard of detected issues.** One table with each check, its count and its
  population.
  *In this repo:* `gold.dq_issue_summary`.
- [ ] **Keep failing records, flagged, instead of dropping them.** Downstream consumers can exclude
  them; auditors can still find them.
  *In this repo:* `has_known_member`, `is_within_eligibility` and `paid_exceeds_charged` in
  `gold.fct_claims`.
- [ ] **Measure documentation and test coverage against the real schema.** Compare documented and
  tested columns with the columns that exist in the database, not with the YAML.
  *In this repo:* `scripts/dbt_coverage.py` (`make coverage`).
- [ ] **Report coverage honestly.** Low column-level coverage is fine to publish if you can explain
  what is tested. Padding the metric with trivial tests makes it less useful.

## 6. Orchestrate and operate

- [ ] **Keep business logic out of the orchestrator.** Tasks should call the same commands you run
  by hand, so the pipeline can be run and debugged without the scheduler.
  *In this repo:* `airflow/dags/payer_lakehouse.py` with `BashOperator` calling scripts and
  `dbt build`.
- [ ] **Isolate pipeline dependencies from the orchestrator's.**
  *In this repo:* a separate virtualenv in `airflow/Dockerfile`.
- [ ] **Encode engine constraints in the scheduler.** If the storage allows a single writer, make
  writers queue (for example, with a one-slot pool) instead of failing; if it allows several,
  queue only the jobs that rewrite the same tables.
  *In this repo:* the `lakehouse` pool, now only for `dbt_build` (DuckLake takes several writers).
- [ ] **Pin versions that share state.** Components that read and write the same files must agree
  on formats, and sort any input whose order a computation depends on: a lakehouse table has no
  fixed row order.
  *In this repo:* `requirements.txt`.
- [ ] **Define the failure policy.** Retries, which test severities fail a run, and who is alerted.
  *In this repo:* two retries per task, warnings do not fail `dbt_build`. Alerting is
  **not covered here**.
- [ ] **Production deployment, authentication and secrets management.**
  **Not covered here** (local `airflow standalone`, no login).

## 7. Map to FHIR without inventing data

- [ ] **Pick the target profiles early.** Know which implementation guide the API will follow (for
  payer data, often CARIN Blue Button, US Core and Da Vinci guides) and which elements it requires.
  *In this repo:* CARIN Blue Button STU 2.1.0 (the version CMS lists for the Patient Access API),
  declared in each resource's `meta.profile`, and Da Vinci PDex STU 2.1.0 for the prior
  authorizations. Measuring the gap first showed which missing elements were mapping work and
  which were data the legacy source did not have. Follow the references too: PDex sends the
  Coverage to Da Vinci HRex, which requires things CARIN did not (a payer identifier, a birth
  date).
- [ ] **Never map an invalid source value to a plausible one.** Omit it, or use a data-absent
  reason or the standard's own "unknown" value when the profile requires the element, and keep the
  quality flag in the analytics layer.
  *In this repo:* invalid gender codes become `unknown` in `fhir_patient` (CARIN requires a gender),
  and an invalid birth date becomes a data-absent reason (HRex requires a birth date); both stay
  counted in `gold.dq_issue_summary`.
- [ ] **Enforce FHIR JSON rules while building resources.** No null values, no empty arrays, valid
  date formats.
  *In this repo:* `json_merge_patch('{}', …)` in `dbt/models/marts/fhir/`.
- [ ] **Gate exports on required references.** If a resource requires a patient or a coverage, do
  not export records without them. Count what is held back and why.
  *In this repo:* the integrity filter in `fhir_explanation_of_benefit` (493 claims held back).
- [ ] **Use stable identifiers and consistent references** between resources.
  *In this repo:* `Patient/<member_id>`, `Coverage/cov-<eligibility_id>`, `Organization/payer` and
  `Organization/<provider_id>`.
- [ ] **Derive restricted views from the full resource, not from a second mapping.** When an API
  must leave data out (CMS-0057-F's Provider Access and Payer-to-Payer APIs exclude remittances
  and cost-sharing), remove it from the resource the other APIs serve, and test that what is left
  is unchanged.
  *In this repo:* `gold.fhir_explanation_of_benefit_basis` (CARIN Basis profiles) and
  `dbt/tests/assert_basis_eob_has_no_amounts.sql`.
- [ ] **Treat consent as source data, checked when the data leaves.** Capture opt-outs and opt-ins
  like any other table, and check them when an export runs, not only when a list is built.
  *In this repo:* the legacy table `mbr_cnsnt` (CDC), `gold.fhir_provider_consent`, and the
  gateway's check at export time, proven by an opt-out added after the list was built.

## 8. Resolve identities before the API

- [ ] **Keep each source's identifiers and link them in a cross-reference table.** Do not overwrite
  one source's ID with another's; record which source ID resolves to which person, how and with
  what confidence.
  *In this repo:* `gold.member_xref` (PBM cardholder ID to legacy member ID).
- [ ] **Measure matching against known truth before trusting it.** Build or label a set where you
  know who is who, including look-alikes, and report precision and recall by kind of variation.
  *In this repo:* the PBM generator's ground truth and `gold.identity_match_quality`.
- [ ] **Compare against a simple baseline.** Exact rules show what a probabilistic model adds, and
  where both fail.
  *In this repo:* `identity_matches_deterministic` against `identity_matches_splink` (Splink).
- [ ] **Look for relatives who share everything but a first name.** Twins and family members with
  the same last name, birth date and address are the classic false merge.
  *In this repo:* no automatic link when first names disagree completely; those cases go to review.
- [ ] **Send uncertain matches to people, not to a merge.** A wrong merge exposes one person's data
  to another; a missed match only delays it.
  *In this repo:* `gold.identity_review_queue`; claims of unresolved cardholders are held back.
- [ ] **Gate the build on matching quality** where the truth is known.
  *In this repo:* `dbt/tests/assert_identity_match_quality.sql`.
- [ ] **Deduplicate within each source too.** One source can hold the same person under two IDs
  (a reissued card, a re-enrollment); merge them before linking, under the same rules and review.
  *In this repo:* `gold.identity_pbm_duplicates_splink`, `gold.pbm_duplicate_pairs` and
  `gold.pbm_persons`, measured by `gold.identity_dedupe_quality`.
- [ ] **Record review decisions as versioned data, applied over the model.** Keep who decided,
  when and why; keep the model's own decision next to the final one; and flag decisions the data
  has made stale instead of applying them blindly.
  *In this repo:* the seed `identity_review_decisions`, `gold.identity_review_audit` and the
  warning test `assert_identity_review_decisions_apply`; `make review` simulates the reviewer.
- [ ] **Unmerge history and real reviewers.** **Not covered here:** a decision can be replaced in
  the seed, but there is no unmerge workflow, and the simulated reviewer reads the ground truth.

## 9. Validate and prove parity

- [ ] **Round-trip the data through FHIR.** Flatten the generated resources back into tables and
  compare them with the source tables, row by row, in both directions.
  *In this repo:* `gold.fhir_view_parity` and `dbt/tests/assert_fhir_view_parity.sql`.
- [ ] **Use a standard to flatten FHIR.** SQL on FHIR ViewDefinitions make the flattening portable
  and reviewable, instead of ad hoc JSON queries.
  *In this repo:* `fhir/view_definitions/` compiled by `fhir/sof_duckdb/`.
- [ ] **Test your tools against the specification's own tests.**
  *In this repo:* `fhir/conformance.py` against the SQL on FHIR shared test suite.
- [ ] **Run the official validator on a reproducible sample.** Choose the sample by a hash of the
  ID, not by physical row order, which can change on every rebuild.
  *In this repo:* `fhir/validate.py` with the HL7 FHIR validator, against base FHIR R4 and against
  CARIN Blue Button 2.1.0, in CI.
- [ ] **Trace every validator warning to its cause.** Fix the ones the mapping causes; when the
  data cannot remove one (a code the profile requires but the base value set lacks, an outdated
  terminology server), count it apart with the reason instead of hiding it or adding a wrong code.
  *In this repo:* narratives, Payer Type codes and the NPI type were fixed; `KNOWN_WARNINGS` in
  `fhir/validate.py` lists the two that remain.
- [ ] **Prove that each check can fail.** Run parity checks and validators against deliberately
  broken input and confirm they report the expected number of failures.
  *In this repo:* the sabotage runs reported in the [results](results.md#fhir-phases-4-and-6).
- [ ] **Validate against the target profiles, with references resolved.** Validate each resource
  together with the resources it references, so the referenced resources are checked against their
  target profiles too, and check separately that every reference resolves: the HL7 validator does
  not report an unresolved reference inside a Bundle as an error.
  *In this repo:* `make fhir-validate-carin` (Bundles) and `dbt/tests/assert_fhir_references_resolve.sql`.
- [ ] **Validate codes with a terminology server, and check every code against the published
  code lists.** A server checks the sample; the code lists check all resources, on the service
  date (an ICD-10-CM code valid one year can be a non-billable category the next). Clear the
  validator's terminology cache on each run, or the result depends on what earlier runs cached.
  Say which code systems stay unverified because they are licensed.
  *In this repo:* `make fhir-validate-carin` with tx.fhir.org, and `gold.terminology_code_check`
  (CMS ICD-10-CM, FDA NDC, CMS place of service) with `assert_terminology_codes_valid`; CPT, NUBC
  revenue codes and the X12 review action codes are unverified.
- [ ] **Serve the resources through a real FHIR server and check it against the source.** Count
  each type, run the searches the implementation guides require of a server, and run a Bulk
  export whose every resource must equal the source. Ask for fresh search results: a server may
  reuse a cached one.
  *In this repo:* `make fhir-up fhir-publish fhir-api-check` (HAPI FHIR, `fhir/api_check.py`).

## 10. Report results people can trust

- [ ] **Tie every published number to a query or a command** that reproduces it.
  *In this repo:* the [results](results.md) page names the model or `make` target for each figure.
- [ ] **State what the numbers do not show.** Synthetic data, single machine, validation scope.
- [ ] **Update published numbers when the code changes them**, and say why they changed.
  *In this repo:* the Phase 3 note in the [results](results.md).
- [ ] **Make runs reproducible.** Fixed seeds, pinned tool versions and a single command sequence.
  *In this repo:* seed 42, a fixed reference date, pinned Python packages, Synthea and HL7 validator
  versions, and the Synthea download checked by SHA-256.

## 11. Govern the data

- [ ] **Keep real PHI out of development and demos.** Use synthetic or properly de-identified data.
  *In this repo:* all data is synthetic (Synthea and the legacy generator).
- [ ] **Document lineage from source to consumption.**
  *In this repo:* dbt docs (`make docs`, in [an environment of its own](../dbt_docs/README.md)).
- [ ] **Access control, audit logging, retention and consent,** including SMART on FHIR
  authorization on the API, so that each member reads only their own data.
  *In this repo:* SMART App Launch for the Patient Access API and SMART Backend Services for the
  Provider Access and Payer-to-Payer APIs, enforced in the gateways (`make fhir-security-check`);
  audit logging and retention are not covered.
