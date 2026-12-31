# Changelog

The notable changes of each release. Every release's full notes, with its figures, are on the
[releases page](https://github.com/matheusjo83/payer-data-readiness/releases); the figures and how
to reproduce them are in [docs/results.md](docs/results.md).

## [3.11.0] – not released

Phase 13: security baseline ([backlog](docs/backlog.md#phase-13--candidate-v3110-security-baseline), [approval](docs/phase-13-approval.md), [equivalence](docs/equivalence.md)).
A candidate: no component is approved yet, and the equivalence with other environments is not shown.

- **Engine** (item 13.1): DuckDB 2.0.1 with its extensions inside, PyArrow 27, Splink 5 and dbt 1.12 without the native parser, compared with DuckDB 1.5.6 on the same data.
- **Synthetic data** (item 13.2): generated in UTC, in isolation, and checked byte by byte against a canonical set. The generator is an external program and is not distributed.
- **Security contract** (item 13.3, [ADR 0013](docs/adr/0013-security-contract.md)): inventory, compared with what each file says, provenance by levels, findings, decisions and approvals, each for one file, architecture and context, with negative controls
  and planted defects. It approves nothing by itself.
- **Built from source:** fourteen Python packages (`make wheels`), PostgreSQL 16 and wal2json, on minimal base images whose build is attested.
- **A local context to run the baseline in** (`make local-sandbox`, [guide](docs/local-sandbox.md)): three images with nothing of a Linux distribution's libraries, no network, no privileges and no new threads.
- **CI and scale campaign** (item 13.4): inputs by digest, no way out while anything computes, one job per subject and one result. A release asks for a campaign at 1×, 10× and 30× on its own commit.
- **dbt and Splink without their web pages:** both are built here without the browser files that they carry, which nothing in the pipeline uses. Nothing that computes is changed. dbt's documentation page (`make docs`) has an environment
  of its own (`make docs-env`), experimental and outside the baseline: it still has old browser libraries inside, and is not to be published.
- **Static quality report** (`make dq-report`) is the main presentation. The Streamlit dashboard and the HAPI servers are experimental; the project's gateways are optional; Airflow is outside the baseline.
- **Known limits:** x86-64 only; two quality gates fail at 10× and 30×, as in earlier releases; the codes of licensed systems are not checked; a probability shown in the review queue is rounded twice.
- **OpenSSL:** the engine is built with 3.5, a series with long-term support. PyArrow, as its authors publish it, has a 3.6 release inside, a series without support. The baseline is only for the local context, which has no network. The reviews of its findings end on 2027-01-29 at the latest, and are not renewed by themselves.
- **Evaluating it yourself:** [guide](docs/security-evaluation.md). No approval passes to another machine, architecture, CI or cloud.

## [3.10.0] – 2026-12-10

Phase 12: FHIR referential integrity and conformance regression ([backlog](docs/backlog.md), [results](docs/results.md#fhir-referential-integrity-phase-12), [guide](docs/fhir-reference-integrity.md)).

- **Reference contract and pre-publication gate** (item 12.1): one versioned contract shared by
  dbt and the publisher; publication stops before any write if a destination fails it.
- **Independent HAPI audit** (items 12.2 and 12.3): what each HAPI serves, read back through its SMART
  gateway and compared with gold, after full and incremental publication; seeded server-side
  defects are detected and then restored.
- **Scale** (item 12.4): audits passed at 1×, 10× and 30× in local evidence packages.
- **CI and history** (item 12.5): two blocking audits in CI (initial, and after the incremental
  publish and HAPI restart); audit metrics in the quality snapshot, history and dashboard.

## [3.9.0] – 2026-12-09

Phase 11: the findings of Phases 9 and 10 and the items found along the way ([backlog](docs/backlog.md), [results](docs/results.md#findings-phase-11)).

- **HAPI on PostgreSQL** (item 11.2): both FHIR servers keep their data on PostgreSQL by default
  (`fhir-db`), in CI too; the publish is incremental (only new and changed resources sent, those
  gone from gold deleted), checked in CI by `make fhir-publish-check` (only the changes, nothing on
  a second publish, the data kept across a HAPI restart); `make fhir-reset`.
- **Provider Access cache** (item 11.1): the gateway caches each attribution list and the opt-outs
  and asks HAPI only whether they changed; p50 from about 890 ms to 55–93 ms, an opt-out still
  applying to the next request; 2.5–4.4 times Patient Access, short of the target of 2.
- **Inferno** (item 11.3): the resource validator, found killed for memory, restarted before each
  kit, so every test reaches it; the Provider Access CapabilityStatement no longer carries an
  `oauth-uris` extension without `authorize`; the `authorization_endpoint` difference reported to
  the SMART kit (#121).
- **Found along the way** (item 11.4): DuckLake retries a commit up to 100 times (the default 10
  failed 3 dbt runs of 100); the legacy database image pinned; `logs/` ignored.

## [3.8.0] – 2026-12-08

Phase 10: security and conformance ([backlog](docs/backlog.md), [results](docs/results.md#security-and-conformance-phase-10)).

- **Authorization server** (item 10.1): compared with Keycloak in [ADR 0012](docs/adr/0012-authorization-server-compared.md)
  and kept; its keys, clients, grants and issued tokens now in the payer's database, so a restart
  invalidates nothing; key rotation (`make fhir-auth-rotate`), token revocation (RFC 7009) and
  introspection (RFC 7662).
- **Negative tests and access audit** (item 10.2): forged, unsigned, algorithm-confused, expired and
  revoked tokens refused; every request audited without its token; no token in any log; the
  gateways learn of revocations from a list read every 5 seconds, chosen over per-request
  introspection by measurement.
- **Inferno test kits** (item 10.3): seven kits pinned to commits, run headless by the workflow
  `inferno.yml`; Bulk Data and SMART comparable, the others reported apart; CORS added to the
  discovery documents.
- **Seeded defects** (item 10.4): twelve labelled defects, which the project's checks and Inferno
  each detect; two blind spots of the project's checks found and closed.
- **Traceability matrix** (item 10.5): the requirements the project implements, each with the checks
  that cover it; `make traceability` in CI.

## [3.7.0] – 2026-12-08

Phase 9: the FHIR API in operation ([backlog](docs/backlog.md), [results](docs/results.md#fhir-api-in-operation-phase-9)).

- **Prior authorization state machine** (item 9.5): the transitions in one table, decided under a
  row lock; an invalid transition answers 409 and is audited.
- **Persistent Bulk Export jobs** (item 9.1): jobs and files in the payer's database, six states, the
  per-client cap counted there; finished jobs survive a restart, an interrupted one runs again.
- **One member's consent** (item 9.2): the new payer revokes one member of a match group, or the
  member revokes through this payer (a legacy table through CDC and dbt to a published Consent);
  revoked members are left out of running exports, and finished files holding them answer 410;
  every step audited.
- **HAPI at scale** (item 9.0): `make scale-api` and the scale workflow's `api` input; HAPI's
  in-memory H2 runs out of memory at 10x, HAPI on PostgreSQL holds 30x (2.5 million resources,
  109 minutes, 21.9 GB).
- **Failure matrix** (item 9.4): 20 failures in [architecture.md](docs/architecture.md#failure-matrix-item-94),
  `make fhir-failure-check` in CI; the database or HAPI down now answers 503 with `Retry-After`,
  and an export running through a database outage completes.
- **FHIR API benchmark** (item 9.3): `make fhir-perf` with k6 pinned by digest, a manual workflow,
  p50/p95/p99 per request and an evidence package; Provider Access found about 15 times slower than
  Patient Access.

## [3.6.0] – 2026-12-08

Phase 8: evidence and identity resolution at scale ([backlog](docs/backlog.md)).

- **Durable quality history** (item 8.0): every CI run of `main` and every scale benchmark run is
  archived on the append-only branch `quality-history`, with byte copies of its artifacts checked
  against GitHub's digests ([ADR 0001](docs/adr/0001-quality-history-archive.md)).
- **Evidence packages** (item 8.1): each scale benchmark run writes a package with the provenance of
  each fact (recorded, from logs, derived from the commit, not recorded), its logs and checksums;
  `make evidence-verify` and `evidence.py compare` ([ADR 0002](docs/adr/0002-evidence-packages.md)).
- **Terminology check** (item 8.2): joins on (system, code), so DuckDB plans hash joins; the check
  is about 93% faster at every volume, with identical output.
- **SQL on FHIR compiler** (item 8.3): one `json_extract` per path step; the views 48–60% faster
  at 1x, the same output and conformance.
- **Identity resolution at scale** (items 8.4, 8.6, 8.7, 8.11): evaluation datasets apart from the
  calibration one; a first-name guard, a swapped-date level and blocking with the birth year in the
  linkage; a first-name guard in the deduplication (recall at 1x from 67.0% to 96.8%); a birth date
  guard in both.
- **Public-names scenario** (item 8.5): `--names public` generates names, ZIP codes and nicknames
  from SSA, Census and ZCTA tables, reported apart from the original scenario
  ([ADR 0003](docs/adr/0003-public-names-scenario.md)).
- **Architecture decision records** (item 8.10): [docs/adr/](docs/adr/README.md), eight of them
  retrospective.
- **Fixes:** the FHIR validation's handling of code systems tx.fhir.org cannot resolve; the scale
  benchmark's pipeline of another ref no longer keeps the harness commit's files.

## [3.5.0] – 2026-11-16

Robust PAS notifications (subscriptions and an outbox in the payer's database, retries with
backoff, registered endpoints only), the data quality history with its dashboard, and the scale
benchmark at 1x, 10x and 30x.

## [3.4.0] – 2026-11-14

API hardening: the Payer-to-Payer consent checked again at export and revocable by the new payer;
export files that expire, with at most two running exports per client.

## [3.3.0] – 2026-11-14

The prior authorization exchange: the payer's side of Da Vinci CRD, DTR and PAS 2.1.0, from the
order to the decision and on to the member's app.

## [3.2.0] – 2026-11-13

API security: SMART on FHIR for the Patient Access API, SMART Backend Services for the Provider
Access and Payer-to-Payer APIs, enforced in the gateways.

## [3.1.0] – 2026-11-12

The Provider Access and Payer-to-Payer APIs (CMS-0057-F): attribution, opt-outs, claims without
financial data, and a gateway for the PDex operations.

## [3.0.0] – 2026-11-11

A FHIR API (HAPI FHIR) loaded from gold, prior authorizations as Da Vinci PDex, codes checked
against their code systems, identity review and deduplication, replication slot monitoring, and
DuckLake with an incremental CDC current state.

## [2.0.0] – 2026-11-10

Conformance to CARIN Blue Button 2.1.0, a PBM feed with identity resolution (Splink), continuous
integration, and pinned generators.

## [1.0.0] – 2026-09-29

The first complete version: a simulated legacy payer warehouse, CDC from the Postgres log, bronze,
silver and gold in dbt, Airflow, a SQL on FHIR compiler to DuckDB and legacy data as FHIR.

[3.6.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.6.0
[3.5.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.5.0
[3.4.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.4.0
[3.3.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.3.0
[3.2.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.2.0
[3.1.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.1.0
[3.0.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.0.0
[2.0.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v2.0.0
[1.0.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v1.0.0
