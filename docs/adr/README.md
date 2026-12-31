# Architecture decision records

One record per architectural decision: its context, the decision, the alternatives and their
consequences. Numbers follow the order in which the records are written. Records of decisions taken
before this directory existed are marked **retrospective**: they keep the date of the decision, and
their reasons come only from the documentation and the project's history (commits, pull requests);
a reason those sources do not support is recorded as unknown.

| ADR | Decision | Status | Date |
|---|---|---|---|
| [0001](0001-quality-history-archive.md) | An append-only branch for the data quality history | accepted | 2026-11-28 |
| [0002](0002-evidence-packages.md) | Evidence packages with the provenance of each fact | accepted | 2026-11-29 |
| [0003](0003-public-names-scenario.md) | An additional scenario with public name and ZIP code distributions | accepted | 2026-11-30 |
| [0004](0004-cdc-from-the-wal.md) | Change data capture from the database log | accepted, retrospective | 2026-09-28 |
| [0005](0005-sql-on-fhir-compiler.md) | SQL on FHIR views compiled to DuckDB SQL | accepted, retrospective | 2026-09-29 |
| [0006](0006-splink-with-deterministic-baseline.md) | Probabilistic record linkage with Splink, measured against a deterministic baseline | accepted, retrospective | 2026-09-30 |
| [0007](0007-hapi-behind-a-gateway.md) | A HAPI FHIR server behind a gateway | accepted, retrospective | 2026-11-11 |
| [0008](0008-ducklake.md) | DuckLake as the lakehouse, with an incremental CDC current state | accepted, retrospective | 2026-11-11 |
| [0009](0009-authorization-server.md) | An authorization server written for the project, enforcement in the gateway | accepted, retrospective | 2026-11-12 |
| [0010](0010-pas-notification-outbox.md) | PAS notifications kept in the payer's database, with an outbox | accepted, retrospective | 2026-11-15 |
| [0011](0011-quality-history.md) | A data quality history built from each run's snapshot | accepted, retrospective | 2026-11-15 |
| [0012](0012-authorization-server-compared.md) | The authorization server, compared again (item 10.1) | accepted | 2026-12-08 |
| [0013](0013-security-contract.md) | A security contract for the baseline, independent of the cloud | accepted as the initial design, not in operation | 2026-12-24 |
