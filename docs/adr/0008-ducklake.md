# ADR 0008: DuckLake as the lakehouse, with an incremental CDC current state

- **Status:** accepted (**retrospective**, written on 2026-12-07 for backlog item [8.10](../backlog.md#810-architecture-decision-records))
- **Date:** 2026-11-11 (the merge of the pull request that put it in place; the sources do not date the decision itself)
- **Decided by:** Matheus Julio de Oliveira, from alternatives Claude Code presented with a recommendation ([write-up](../write-up.md#ducklake-and-a-current-state-that-is-not-rebuilt-every-time))
- **Sources:** pull request [#18](https://github.com/matheusjo83/payer-data-readiness/pull/18) (commit `3e0ec61`); [architecture.md](../architecture.md#the-lakehouse-ducklake); [write-up](../write-up.md#ducklake-and-a-current-state-that-is-not-rebuilt-every-time)

## Context

Two limits were on the list of what the project did not show: the lakehouse was a DuckDB file,
which takes one writer at a time, so the CDC loader and dbt took turns; and every build recomputed
each legacy table's current state with a window function over its whole change history.

## Decision

DuckLake, DuckDB's lakehouse format, with its catalog in a Postgres service (`lakehouse-catalog`)
and its data in Parquet under `data/lakehouse/`; and an incremental current state per legacy table
(`silver.cdc_current__<table>`), merged by key (delete+insert) from an `_lsn` watermark, deletes
kept as tombstones, rebuilt on a TRUNCATE past the watermark or a new snapshot.

## Alternatives considered

The write-up says Claude Code presented alternatives; the sources keep only the one chosen and the
DuckDB file it replaced. Which other formats were weighed: unknown. The documentation states what
DuckLake is not: Apache Iceberg or Delta Lake.

## Consequences

- Several writers: during a full dbt build the loader applied 626 changes, median latency 0.42 s,
  without a conflict (pull request #18).
- Engines that read Iceberg or Delta (Spark, Trino, Snowflake) cannot read these tables; reading
  them takes DuckDB with the DuckLake extension.
- DuckLake has no primary keys, allows one `UPDATE` or `DELETE` per `MERGE` (hence
  delete+insert) and keeps no row order: the Splink scores changed between builds until the models
  sorted their input.
- `assert_cdc_current_state_matches_full` and `scripts/cdc_reconcile.py` check the incremental
  state against a full rebuild and against Postgres.
