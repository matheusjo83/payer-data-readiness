# Changelog

The notable changes of each release. Every release's full notes, with its figures, are on the
[releases page](https://github.com/matheusjo83/payer-data-readiness/releases); the figures and how
to reproduce them are in [docs/results.md](docs/results.md).

## [3.6.0] – unreleased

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

[3.6.0]: https://github.com/matheusjo83/payer-data-readiness/compare/v3.5.0...main
[3.5.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.5.0
[3.4.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.4.0
[3.3.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.3.0
[3.2.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.2.0
[3.1.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.1.0
[3.0.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v3.0.0
[2.0.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v2.0.0
[1.0.0]: https://github.com/matheusjo83/payer-data-readiness/releases/tag/v1.0.0
