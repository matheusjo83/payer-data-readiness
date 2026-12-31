# Payer Data Readiness Lakehouse

[![CI](https://github.com/matheusjo83/payer-data-readiness/actions/workflows/ci.yml/badge.svg)](https://github.com/matheusjo83/payer-data-readiness/actions/workflows/ci.yml)

A reproducible reference implementation of how a health plan (payer) can modernize a legacy
analytics warehouse into a governed lakehouse, so that the data behind interoperability APIs,
analytics and AI is **reliable, timely and traceable**.

> All data in this project is **synthetic**. No real patient, member or claim data is used.

## Why this matters

Federal interoperability rules, such as CMS-0057-F (Interoperability and Prior Authorization),
require many payers to expose claims, coverage and prior authorization data through FHIR APIs.
An API is only as trustworthy as the data behind it. In practice, that data often lives in legacy
warehouses with duplicated records, unenforced relationships and unparseable dates.

This project demonstrates the data layer underneath those APIs:

1. **Migrate** a legacy payer warehouse into a lakehouse (bronze, silver, gold).
2. **Measure and remediate** data quality with automated tests.
3. **Trace** every dataset from source to consumption (lineage).
4. **Bridge to FHIR**: flatten FHIR resources into analytics-ready tables using the
   [SQL on FHIR v2](https://build.fhir.org/ig/FHIR/sql-on-fhir-v2/) `ViewDefinition` specification.

**Read more:** the [technical write-up](docs/write-up.md) covers the design decisions, results and
limitations, and the [migration checklist](docs/migration-checklist.md) turns them into steps for
other legacy migrations.

## How this was built

This project was developed with AI assistance, using Claude Code (Anthropic's coding assistant).

- **Idea, architecture and stack.** Matheus Julio de Oliveira came up with the project idea and
  defined its layered architecture (bronze, silver, gold), designed to run locally with Docker. He
  chose the tools (Postgres, DuckDB, dbt, Synthea) with help from Claude Code, which also helped
  narrow his initial, broader idea to payer data, CMS-0057-F and SQL on FHIR.
- **Phase 1** (legacy source, synthetic data generator, bronze ingestion, first silver and gold
  models) was written by Matheus.
- **Phases 2 to 4** (change data capture, modeling and orchestration, FHIR) were implemented by
  Claude Code under Matheus's supervision. For each main design decision, Claude Code presented
  alternatives with a recommendation; Matheus evaluated them and chose the recommended option each
  time. Claude Code wrote the code; ran the tests, reconciliations and validations; and found and
  diagnosed the problems described in the write-up. Matheus decided how to handle the eligibility
  artifact. He supervised by reading Claude Code's explanations and summaries at each step.
- **After Phase 5** (reproducibility pinning, metric fixes, continuous integration, Phase 6,
  profile conformance, and Phase 7, identity resolution) the work was done the same way, by Claude
  Code under Matheus's supervision, including changes to the legacy generator Matheus wrote in
  Phase 1. In Phase 6, Matheus chose how to handle the fields the legacy source lacked, the invalid
  gender codes and the references; in Phase 7, the second source (a PBM feed), the matching method
  (Splink compared with a deterministic baseline) and the scope (through FHIR). The replication
  slot monitoring that followed v2.0.0 was built the same way; Matheus chose where to measure and
  alert (history in the lakehouse plus a separate check) and to cap the WAL the slot can hold.
  After v2.0.0, Matheus also chose how to check codes (tx.fhir.org in the CARIN validation, plus
  the public CMS and FDA code lists checked in dbt against every resource, with CPT left
  unverified because it is licensed) and how to finish identity resolution (reviewer decisions in
  a versioned dbt seed applied over the model, with an audit trail and a simulated reviewer, and a
  second Splink model that deduplicates the PBM's own cardholders). When the merged CI run still
  showed warnings, Matheus asked for the project to be completely clean and chose to treat every
  warning Claude Code traced, rather than only document them. For the FHIR API, Matheus chose a
  HAPI FHIR server loaded from gold, prior authorizations as Da Vinci PDex ExplanationOfBenefit
  resources (STU 2.1.0, without PAS), and, when the prior authorization data fell short of the
  profile, to fix the legacy generator (requests inside the member's coverage, a requested
  amount) and to code denials with X12's A3, which no open source could confirm. For the
  storage, Matheus chose DuckLake (a Postgres catalog with Parquet data) and an incremental CDC
  current state merged by key from an `_lsn` watermark, with deletes applied. After v3.0.0,
  Matheus chose the Provider Access and Payer-to-Payer APIs as the next step (keeping the other
  options in the backlog below) and, for them, a gateway in front of HAPI for the Da Vinci PDex
  operations HAPI lacks, the claims without financial data as a gold model served from a second
  HAPI server, the opt-outs as a legacy table captured by CDC, and PDex 2.1.0. For API security,
  Matheus chose a minimal SMART authorization server written for the project over Keycloak, the
  enforcement in the gateway over HAPI interceptors, and, for a provider's plain search, that it
  must name one member on the provider's list who has not opted out. For the prior authorization
  exchange, Matheus chose the payer side of all three Da Vinci guides (CRD, DTR and PAS 2.1.0)
  with a script playing the provider, the requests written to the legacy table `pa_req` so that
  CDC carries them to the member, deterministic rules with a simulated reviewer and Subscription
  notifications; after a prototype, the ordering clinicians and medical record numbers kept in the
  provider's simulated EHR, new `pa_req` columns and a documentation table, and two services that
  need authorization (physical therapy and chest X-ray).
- **Documentation.** Claude Code drafted the Results section (now in `docs/results.md`) and the
  README sections added from Phase 2 on (now in `docs/architecture.md`), the technical
  write-up and the migration checklist, in the language, format and voice Matheus chose. Matheus
  reviewed the drafts and checked facts independently, including whether CMS requires or
  recommends the CARIN Blue Button guide.
- **Git history.** Matheus made the commits and merged the pull requests, so git lists him as the
  author of every commit. Commit authorship records who committed a change, not who wrote the code.

## Architecture

```
Synthea (synthetic FHIR R4) ──── NDJSON load ──┐
                                               ├─► Bronze ─► Silver ─► Gold ─► SQL on FHIR views
Legacy payer DB (Postgres) ──── CDC (WAL) ─────┤   (raw)    (tested)  (models)  Quality & lineage
                                (logged)       │                 │    Identity resolution
PBM files (pipe-delimited) ──── file load ─────┘                 │
                                                                 └─ publish ─► HAPI FHIR server
                                                                 │             (Patient Access: search, Bulk $export)
                                                                 └─ publish ─► HAPI FHIR server ◄─ FHIR gateway
                                                                               (Provider Access, Payer-to-Payer:
                                                                                no financial data; PDex operations)
          └─── orchestrated by Airflow (CDC sync, slot monitor, FHIR and PBM loads, dbt, coverage) ───┘
```

| Layer  | Location (DuckLake)       | Contents                                                 |
|--------|---------------------------|----------------------------------------------------------|
| Bronze | `bronze.*`                | Legacy change tables (CDC), raw FHIR JSON, PBM files, load log |
| Silver | `silver.*` (dbt staging)  | Current state of each source (incremental for the legacy tables): deduplicated, typed, tested |
| Gold   | `gold.*` (dbt marts)      | Dimensions, facts, identity cross-reference, quality scorecard, reliability metrics, FHIR resources |

The lakehouse is [DuckLake](https://ducklake.select/): its catalog is a Postgres database and its
data is Parquet files in `data/lakehouse/`, so several processes can write at once. It is not
Iceberg or Delta Lake (see [docs/architecture.md](docs/architecture.md#the-lakehouse-ducklake)).

How each component works (change data capture, orchestration, SQL on FHIR, the legacy-to-FHIR
mapping, identity resolution) is described in [docs/architecture.md](docs/architecture.md).

## Stack

Runs fully local, at zero cost: **Postgres** (legacy source, Docker, with the **wal2json** logical
decoding plugin for CDC), **DuckDB** with **DuckLake** (lakehouse engine and format: a Postgres
catalog, Parquet data), **dbt** (transformations, tests, lineage),
**Synthea** (synthetic FHIR data), **Splink** (probabilistic record linkage), **Python** (ingestion),
**Apache Airflow** (orchestration, Docker), **HAPI FHIR** (the FHIR APIs, Docker), and a small
**Python** gateway (standard library) for the Da Vinci PDex operations HAPI does not implement, and
**Streamlit** (an optional dashboard of the data quality history, Docker). The results are shown in a
static HTML page that needs none of these.

## Quickstart

Requirements: Docker, Python 3.11+, Java 17+ (for Synthea), `make` and PostgreSQL's client library
(`libpq`; on Debian and Ubuntu, `apt install libpq5`).

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

make up        # build and start the legacy Postgres database and the lakehouse catalog (Postgres)
make seed      # generate legacy data with deliberate quality issues
make pbm       # generate the PBM feed: the same members under other IDs, with known variations
make synthea   # generate synthetic FHIR R4 data (bulk NDJSON)
make ingest    # CDC snapshot of the legacy tables + FHIR, PBM and code system loads into the bronze layer
make dbt       # build silver/gold layers and run data tests
make review    # optional: work the identity review queue as a simulated reviewer (rewrites the decisions seed)
make coverage  # documentation and test coverage of the dbt models
make docs-env  # once: dbt's official package apart from the baseline, for its page (experimental: dbt_docs/README.md)
make docs      # browse models and the lineage graph
make docs-static  # write the dbt docs as one static page (dbt/static_index.html, not kept in the repository, not to be published)
                  # both are experimental and use an environment of their own, outside the baseline (dbt_docs/README.md)
make local-sandbox  # the whole pipeline in a closed context, without network (docs/local-sandbox.md)
```

`make synthea` never replaces data: it stops if `data/synthea` already has content. To generate
another dataset, set `SYNTHEA_OUTPUT_DIR` to a new directory; the pipeline reads `data/synthea`.
To go through the Quickstart again with the data already there, use `make synthea-if-missing` in its
place, as `make all` does.
`make reset` deletes only what the pipeline writes again (the list is in `scripts/reset_data.sh`) and
keeps everything else in `data/`: the Synthea dataset, evidence, scale results, the quality history.

FHIR (Phases 4 and 6):

```bash
make conformance          # run the official SQL on FHIR v2 test suite against the view compiler
make views                # recompile fhir/view_definitions/*.json into dbt macros (after editing a view)
make fhir-validate-carin  # validate a sample against the CARIN Blue Button 2.1.0 profiles, codes checked by tx.fhir.org (HL7 validator, Java)
make fhir-validate-pdex   # validate the prior authorizations against Da Vinci PDex 2.1.0 (HL7 validator, Java)
make fhir-validate-provider  # validate the Provider Access data: claims without financial data (CARIN Basis), attribution lists and opt-outs (PDex)
make fhir-validate        # validate a sample against base FHIR R4 only
```

FHIR APIs:

```bash
make fhir-up              # start the FHIR servers (data kept on PostgreSQL, fhir-db), the SMART authorization server (http://localhost:8093)
                          #   and the gateways: Patient Access at http://localhost:8090/fhir,
                          #   Provider Access and Payer-to-Payer at http://localhost:8092/fhir
                          #   (and at http://localhost:8095/fhir, keeping exports 20 s, for the expiry checks)
make fhir-publish         # register the SMART clients (make fhir-clients) and load the gold FHIR resources into both
                          #   (incremental: only what changed since the last publish; --full sends everything)
make fhir-publish-check   # the incremental publish after a change to gold, a second publish, a HAPI restart
make fhir-reset           # empty both FHIR servers and the publish's state
make fhir-api-check       # check the Patient Access server against gold: counts, CARIN/PDex searches, Bulk $export
make fhir-provider-api-check  # check the gateway against gold: attribution, $davinci-data-export, opt-outs, $bulk-member-match
make fhir-security-check  # check the SMART authorization: tokens, a member's own data only, attribution and opt-outs
make fhir-prior-auth-check  # prior authorization end to end: CRD, DTR, PAS $submit/$inquire, review, notifications, the member's app
make pa-review            # the simulated reviewer: decide the requests PAS pended
make fhir-failure-check   # the failures no other check covers: expired token, concurrent and duplicate exports, the payer's database and HAPI down (item 9.4)
make fhir-perf            # k6 benchmark of the FHIR API (pinned image): p50/p95/p99, throughput, errors, evidence in data/perf/ (item 9.3)
make fhir-validate-p2p    # validate the Payer-to-Payer request and response the check saved (PDex 2.1.0)
make fhir-validate-prior-auth  # validate the prior authorization exchange the check saved (CRD, DTR, PAS 2.1.0)
make fhir-validate-all    # fhir-validate-carin, -pdex, -provider, -p2p and -prior-auth in one validator run, as CI does
```

Data quality history:

```bash
make dq-snapshot          # record this run's quality metrics (reports in data/, quality marts) in data/quality_snapshot.json
make dq-history           # collect the snapshots (the archive, main's CI runs not archived yet, local runs, this one) into gold.quality_history
make dq-history ARCHIVE_ONLY=1  # the same, with main's CI runs from the archive alone (no artifact)
make dq-report            # the history as one HTML page, data/quality_report.html: no server, script or network
make dq-report ARCHIVE=dir  # the same from a clone of the quality-history branch alone, without a lakehouse
make dashboard-up         # optional and experimental: the same history in a dashboard at http://localhost:8501
make dq-fetch             # what dq-history and dq-check read from GitHub, alone: with QUALITY_GITHUB=fetched they then need no network or token
make dq-check             # check the snapshot, the history, the archive, the report and the dashboard against their sources (run the two above first)
make dq-archive-verify    # clone the quality-history branch and verify it (hashes, GitHub digests, snapshots, add-only commits)
make dq-archive-test      # self-test of the archive on temporary repositories
```

Scale benchmark (deletes the legacy database and the lakehouse; `make reset` and the Quickstart
return to the base data):

```bash
make scale SCALE="1 10 30"  # the data pipeline at 1x, 10x and 30x the base volumes: time, memory, disk, Splink pairs (data/scale/)
make scale SCALE=1 SEED=1001  # the same on an evaluation dataset (seed 42, the default, is the calibration one); identity evaluation in identity_eval.json
make dq-history dashboard-up  # the results in the history and the dashboard's Scale tab
make scale-api SCALE=10 STORE=postgres  # HAPI at a scale's volume, on H2 or PostgreSQL: publish time, memory, disk, reads (item 9.0)
make scale-check          # check the results, their evidence packages, the history and the Scale tab
make evidence-verify      # verify the evidence packages (evidence/, data/scale/*/evidence/): checksums, facts and their provenance
make evidence-test        # self-test of the evidence packages on temporary packages
make change-batch-test    # the change batch is repeatable: the same tables twice from the same data (throwaway databases)
make terminology-equivalence  # the terminology check against its v3.5.0 version on the built lakehouse (rows and aggregate, EXCEPT ALL)
```

The legacy schema gained columns in Phase 6, `pa_req.req_amt` with the FHIR API, the table
`mbr_cnsnt` with the Provider Access API, and seven `pa_req` columns and the table `pa_doc` with
the prior authorization exchange. A database created before any of them needs a new legacy
database (`make reset`, which deletes what the pipeline writes again, or only the `legacy_data` volume) and the
Quickstart again.

To watch change data capture at work, run the loader and the activity simulator side by side,
then rebuild the models:

```bash
make cdc       # terminal 1: stream legacy changes into bronze every 5 seconds (Ctrl+C to stop)
make changes   # terminal 2: 300 inserts/updates/deletes in the legacy database over 60 seconds
make dbt       # after stopping `make cdc`: refresh silver/gold, including gold.cdc_latency
```

`make slot-check` reports how much WAL the replication slot holds and fails above 512 MB
(the database caps it at 1 GB); `make slot-drill` pushes the slot past the cap with the loader
stopped and checks the alert and the recovery. The recovery is a new snapshot, which replaces the
CDC change history (and so `gold.cdc_latency`); run the drill before a `make cdc` demo, not after.

`make cdc` can keep running while `make dbt` builds: DuckLake takes several writers, and the dbt
models of the legacy tables apply only the changes that arrived since their last build. `make
cdc-check` exercises that path (simulated changes, a sync, the incremental build) and checks the
result against a full rebuild and against Postgres.

**What is in the baseline and what is experimental.** [`security/baseline.json`](security/baseline.json) says it, and a test holds it to Compose, the lock files and the CI:

| | What | State |
|---|---|---|
| Computational baseline | the data pipeline, its two PostgreSQL services, the FHIR resources in gold with their reference contract, and the quality report | under evaluation; not approved yet |
| Optional | the project's authorization server and gateways, and the FHIR servers' database | held to the same rules; of no use without a FHIR server behind them |
| Experimental | the two HAPI FHIR servers, and the Streamlit dashboard | **waiting for a security approval, and not presented as approved**. They work and the CI tests them |
| Left out | Airflow | not evaluated |

The evaluation is for one context, [`local-sandbox`](docs/local-sandbox.md), on x86-64. The CI and the scale benchmark validate what is computed, and approve nothing; no approval passes to AWS, GCP, Azure or anybody else's machine ([how to evaluate it yourself](docs/security-evaluation.md)).

A volume of PostgreSQL made before v3.11.0 keeps working, with a warning about the collation version: once per database, run
`REINDEX DATABASE name` and `ALTER DATABASE name REFRESH COLLATION VERSION`. Make a copy of the volume first.

**Continuous integration.** On every pull request and push to `main`, GitHub Actions
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs `make up fhir-up seed pbm synthea ingest
slot-drill dbt conformance fhir-publish fhir-api-check fhir-provider-api-check fhir-security-check
fhir-prior-auth-check fhir-validate-all cdc-check dbt fhir-publish-check dq-archive-test dq-snapshot dq-history dq-report dashboard-up dq-check` on a clean runner (`fhir-validate-all` runs the five
`fhir-validate-*` samples with IGs in one HL7 validator run). The run fails
if the slot drill fails, if a model or data test fails, if any shareable SQL on FHIR test fails, if
the HL7 validator reports an error against the CARIN Blue Button or PDex profiles in the samples or
the Payer-to-Payer messages, or against CRD, DTR or PAS in the prior authorization exchange, if a check
of a FHIR API against gold, of its authorization or of the prior authorization exchange fails, or if the incremental
current state differs from a full rebuild or from Postgres, or if the data quality history, its report or its
dashboard differs from their sources, or if the history's archive does not verify. Each run uploads its quality snapshot as an artifact, which the
next runs collect into the history; GitHub deletes artifacts after 90 days, so a third workflow
([`.github/workflows/quality-history.yml`](.github/workflows/quality-history.yml)) copies each
finished run of `main` and of the scale benchmark, with its artifacts, to the append-only branch
`quality-history`, from which the history can be rebuilt alone. The scale benchmark has its own workflow
([`.github/workflows/scale.yml`](.github/workflows/scale.yml)), run by hand and on pull requests
that change it: `make synthea scale dq-history dashboard-up scale-check`, each scale factor in a
job of its own (up to 6 hours each); the main CI collects its snapshots into the history. Each
factor leaves an evidence package (manifest with the provenance of each fact, results, sanitized
logs, reproduction steps, limitations, SHA-256 sums; [ADR 0002](docs/adr/0002-evidence-packages.md)),
and the workflow's last job gathers them with the jobs' logs and the comparison into the artifact
`scale-evidence`.

Some data tests are configured as **warnings** on purpose: they flag issues that exist in the
legacy source. The `gold.dq_issue_summary` model counts them.

## Results at a glance

Figures for the reference date 2026-09-28, from synthetic data. Every figure, where it is measured
and how to reproduce it are in [docs/results.md](docs/results.md).

| Area                | Result                                                                                           |
|---------------------|--------------------------------------------------------------------------------------------------|
| Data quality        | 312 of 312 injected orphan claim lines and 242 of 242 claims with an unknown member detected      |
| Change data capture | 640 streamed changes, median latency 2.16 s with 5-second polling; rebuilt state matched the source row for row. On DuckLake, the incremental current state equals a full rebuild and Postgres after simulated changes, a new snapshot and a TRUNCATE, and the loader kept writing during a full dbt build (626 changes, median latency 0.42 s) |
| SQL on FHIR         | 133 of 133 shareable tests of the specification's test suite passed                              |
| Legacy data as FHIR | 24,507 ExplanationOfBenefit resources round-tripped with zero differing rows                     |
| Identity resolution | PBM cardholders linked to members with 100% precision and 97.3% recall against ground truth (deterministic baseline: 99.5% and 93.4%), 98.3% after the review queue was worked; duplicate cardholder IDs within the PBM merged with 96.8% recall by the model and 98.9% after review, none wrongly (main's CI run 47905205673, after items 8.6, 8.7 and 8.11) |
| FHIR validation     | 0 errors and 0 warnings on a 1,600-resource sample against the CARIN Blue Button 2.1.0 profiles and on 547 prior authorizations against Da Vinci PDex 2.1.0, references resolved, codes checked by tx.fhir.org (warnings the data cannot remove counted apart, with their reason); 1,000 of 1,000 failed CARIN before remediation |
| FHIR API            | 42,550 resources (32,224 ExplanationOfBenefit, 3,000 of them prior authorizations) served by HAPI FHIR; 143 of 143 checks of counts, CARIN and PDex searches and a Bulk $export passed, every exported resource equal to gold |
| Provider Access and Payer-to-Payer | 300 attribution lists from claims, 89 opted-out members left out and checked again at export; claims without financial data valid against the CARIN Basis profiles, attribution lists and opt-outs against PDex 2.1.0 (0 errors); 154 of 154 checks through the PDex gateway passed, including an opt-out added after the list was built, a 22-member `$bulk-member-match`, a consent that ends or is revoked before the export, and export files that expire |
| API security        | SMART App Launch (PKCE) for Patient Access and SMART Backend Services (signed JWTs) for Provider Access and Payer-to-Payer; 112 of 112 checks passed: a member's app sees only that member, a provider only members on its list who have not opted out (an opt-out applies to the next search), another payer only its own match groups, which only it may delete |
| Prior authorization | Da Vinci CRD, DTR and PAS 2.1.0 on the payer side: 102 of 102 checks passed for 9 requests from two providers' simulated EHRs, from the order (coverage requirements) through the questionnaire, the submission (approved or pended on arrival), the reviewer's decisions and the Subscription notifications (kept across a restart, retried with backoff, only to registered endpoints), to the legacy tables, gold (PDex) and the member's app; the exchange validates with 0 errors and 0 warnings |
| Data quality history | Every CI run of `main` since the first and each new run's 339 metrics in `gold.quality_history`, with a dashboard; every finished run archived for good on the append-only branch `quality-history` (26 runs), from which the history rebuilds row for row without any artifact; 50 of 50 checks of the snapshot, the history, the archive and the dashboard against their sources passed |
| Scale benchmark     | The data pipeline at 1×, 10× and 30× the base volumes (150,000 members and 750,000 claims at 30×) on a 16 GB runner: the incremental current state in 13 s against 45 minutes for a full rebuild, equal to Postgres at every factor; the full build was 95% the terminology check, which item 8.2's join plan made 92.8% faster at 30× (the build 2,814 to 329 s, same output); Splink's candidate pairs grow with the square of the volume (67 million at 30×) and its recall falls from 96.3% to 80.0%, so the identity quality gates fail at 10× and 30×; each run leaves an evidence package per factor whose 45 facts state their provenance, all recorded since item 8.1 (14 of 45 for the v3.5.0 run, packaged afterwards); the consolidated benchmark of v3.6.0 (item 8.8, three runs per stage): the full build at 30× from 2,814 to 201 s, the whole benchmark from 95 to 8 minutes, peak memory 9.7 GB |
| FHIR API in operation | k6, five scenarios on the base volume: no errors in about 29,000 requests, Patient Access p50 21–62 ms, Provider Access about 890 ms, 55–93 ms since item 11.1 (the attribution lists and opt-outs cached, re-read when they change; 2.5–4.4 times Patient Access), a Bulk Export in about 20 s; 12 of 12 failure checks (expired token, concurrency, duplicates, the payer's database and HAPI down); HAPI's in-memory H2 runs out of memory at 10× and 30×, HAPI on PostgreSQL takes the 2.5 million resources of 30× in 109 minutes (21.9 GB), and is the default since item 11.2, with an incremental publish (after the change batch about 190 of 42,600 resources sent, in 6 s; data kept across a restart) |
| Terminology         | Every ICD-10-CM, NDC and place of service code in the 29,224 exported claims valid on its service date (CMS and FDA releases); CPT, NUBC and NCPDP codes counted as unverified |

## Roadmap

- [x] **Phase 1 – Foundation:** legacy source, synthetic data, bronze loaders, first silver/gold models
- [x] **Phase 2 – Ingestion:** change data capture from the legacy database and latency metrics
- [x] **Phase 3 – Modeling:** complete silver/gold layers (eligibility, providers, plans), Airflow orchestration
- [x] **Phase 4 – FHIR:** run SQL on FHIR ViewDefinitions, compare with hand-written models, map legacy data to FHIR-aligned outputs
- [x] **Phase 5 – Dissemination:** technical write-up and reusable migration checklist
- [x] **Phase 6 – Profile conformance:** CARIN Blue Button 2.1.0 profiles (baseline, remediation, Organization resources, reference checks), validated in CI
- [x] **Phase 7 – Identity resolution:** a PBM feed with the same members under other IDs, probabilistic matching (Splink) against a deterministic baseline, measured against ground truth, through to FHIR
- [x] **Operations – Slot monitoring:** a WAL retention cap, an alert outside the loader, slot lag history in gold, recovery from a lost slot, and a drill in CI
- [x] **Terminology:** codes checked by tx.fhir.org in the CARIN validation, and every code in every exported claim checked in dbt against the CMS ICD-10-CM and FDA NDC releases
- [x] **Identity – Review and deduplication:** reviewer decisions as a versioned seed with an audit trail, a simulated reviewer, and duplicate cardholders within the PBM merged by a second Splink model
- [x] **Cleanup:** every CI, Synthea, Splink and validator warning traced to its cause and fixed, or counted apart when the data cannot remove it
- [x] **FHIR API:** a HAPI FHIR server loaded from gold (search and Bulk `$export`), with prior authorization as PDex ExplanationOfBenefit
- [x] **DuckLake:** a Postgres catalog with Parquet data, and an incremental CDC current state
- [x] **Provider Access and Payer-to-Payer APIs:** attribution lists from claims, opt-outs captured by CDC and checked at export, claims without financial data (CARIN Basis), and a gateway implementing the PDex `$davinci-data-export`, `$bulk-member-match` and HRex `$member-match`
- [x] **API security:** SMART on FHIR for the Patient Access API and SMART Backend Services for the provider and payer APIs, from a minimal authorization server, enforced in the gateways
- [x] **Prior authorization exchange:** Da Vinci CRD, DTR and PAS 2.1.0 on the payer side, from the provider's order to the payer's decision, written to the legacy source and seen by the member
- [x] **Payer-to-Payer consent at export:** each member's consent period kept on the match group and checked again when `$davinci-data-export` runs, and a revocation (the new payer deleting its match group), with checks for a consent that ends or is revoked between the member match and the export
- [x] **Export file expiry:** the `Expires` the export status announces fixed when the job ends and enforced on the status and the files, expired jobs and files removed, HAPI's own copies deleted once read, a restart that leaves no file, and at most two running exports per client
- [x] **Robust PAS notifications:** subscriptions and the record of what was notified kept in the payer's database (an outbox), so a restart forgets nothing; failed deliveries retried with backoff, then the subscription in error; and only the rest-hook endpoints each provider registered
- [x] **Data quality history:** each run's metrics stored with its date, commit, scenario and volume (main's CI runs, back to the first, and local runs), in `gold.quality_history`, and a dashboard of load reliability, CDC latency, FHIR conformance and linkage quality over time
- [x] **Scale benchmark:** the current base, 10× and 30× (the PBM feed and its ground truth scaled with it), measuring initial load, incremental refresh and resources in DuckLake, and candidate pairs, blocking, precision and recall in Splink
- [x] **Phase 8 – Data quality at scale (v3.6.0):** a durable quality history, an evidence package, the terminology check's join plan, the SQL on FHIR compiler, record linkage and deduplication measured and tuned at 10× and 30× (and on an additional scenario with public name distributions), the write-up and architecture decision records
- [x] **Phase 9 – The FHIR API in operation (v3.7.0):** a prior authorization state machine, Bulk Export jobs that survive a restart, one member's Payer-to-Payer consent revoked by either payer, a failure matrix with its checks, a k6 benchmark of the API, and HAPI measured at 10× and 30× (its in-memory H2 runs out of memory; PostgreSQL holds 30×)
- [x] **Phase 10 – Security and conformance (v3.8.0):** the authorization server compared with Keycloak and hardened (persistent keys and grants, rotation, revocation, introspection), negative tests and an access audit without tokens, seven Inferno test kits, twelve seeded defects (expected against detected), a traceability matrix checked in CI

- [x] **Phase 11 – Findings (v3.9.0):** HAPI on PostgreSQL with an incremental publish, the Provider Access gateway's cache of attribution lists and opt-outs, Inferno's resource validator reachable for every kit (it was killed for memory), DuckLake commit retries, and the legacy database image pinned
- [x] **Phase 12 – FHIR referential integrity (v3.10.0):** a versioned reference contract shared by dbt and the publisher with a gate before any write, an independent audit of what each HAPI serves (two seeded defects detected), validation at 1×, 10× and 30×, and two blocking audits in CI recorded in the quality history
- [ ] **Phase 13 – Security baseline (candidate v3.11.0, not released):** DuckDB 2.0.1, a security contract independent of any cloud, packages and PostgreSQL built from source, and [a closed local context](docs/local-sandbox.md) to run the pipeline in. Nothing is approved yet ([what is left](docs/phase-13-approval.md))

## Project structure

```
legacy_db/     Legacy schema, Postgres image (wal2json), data generator and activity simulator
scripts/       Synthea download and configuration, PBM feed generator, simulated identity reviewer, dbt coverage report, data quality history, the scale benchmark and their checks
ingestion/     Lakehouse connection (DuckLake) and bronze-layer loaders (CDC for legacy, NDJSON for FHIR, files for the PBM, CMS and FDA code lists) with load logging
dbt/           Silver and gold models (including the Splink Python models), seeds (with the review decisions), tests, lineage
airflow/       Airflow image and DAGs
dashboard/     Optional dashboard of the data quality history (Streamlit image)
fhir/          SQL on FHIR ViewDefinitions, DuckDB compiler, conformance runner, HL7 validation (base, CARIN, PDex), FHIR server publish, the PDex gateway and API checks
docs/          Technical write-up, migration checklist, architecture details and results
.github/       CI workflow (runs the Quickstart and the FHIR checks on every pull request) and the scale benchmark workflow
```

## Author

Matheus Julio de Oliveira, data engineering specialist focused on data platform modernization.

## License

MIT. Some files come from others and keep their terms: [third-party notices](THIRD_PARTY_NOTICES.md).
