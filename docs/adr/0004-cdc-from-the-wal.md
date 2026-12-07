# ADR 0004: Change data capture from the database log

- **Status:** accepted (**retrospective**, written on 2026-12-07 for backlog item [8.10](../backlog.md#810-architecture-decision-records))
- **Date:** 2026-09-28 (the merge of the pull request that put it in place; the sources do not date the decision itself)
- **Decided by:** Matheus Julio de Oliveira, from four options Claude Code presented with a recommendation ([write-up](../write-up.md#change-data-capture-from-the-database-log))
- **Sources:** pull request [#1](https://github.com/matheusjo83/payer-data-readiness/pull/1) (commit `ad0257d`, Phase 2), [#13](https://github.com/matheusjo83/payer-data-readiness/pull/13) (slot monitoring); [architecture.md](../architecture.md#change-data-capture); [write-up](../write-up.md#change-data-capture-from-the-database-log)

## Context

The first version reloaded full snapshots of every legacy table. According to the write-up, that
cannot see deletes, loads the source, and says nothing about how fresh the data is.

## Decision

Log-based change data capture: `ingestion/cdc_legacy.py` reads the legacy database's write-ahead
log through a logical replication slot with wal2json, creates the slot before the initial
snapshot, and stores each batch before releasing it from the slot (peek, store, advance), into
append-only bronze change tables with the log position and the commit time.

## Alternatives considered

As the write-up records them:

- **Debezium with Kafka.** It solves the same problem with much more infrastructure than a local
  reference project needs.
- **Triggers writing to an audit table.** They change the source system, which legacy owners often
  refuse.
- **A watermark on update timestamps.** It misses deletes, and two of the tables have no timestamp
  column.
- **Log-based CDC with a replication slot** (chosen; Claude Code's recommendation). It captures
  deletes and gives each change its commit time without touching the legacy tables.

## Consequences

- A replication slot makes Postgres keep WAL until it is consumed, so a stopped loader makes the
  log grow. Pull request #13 added a cap (`max_slot_wal_keep_size`), an alert that reads only
  Postgres, the slot's history in gold and recovery by a new snapshot when the slot is lost.
- The current state of each table is derived from the changes. Until pull request #18 it was
  recomputed from the whole history on every build ([ADR 0008](0008-ducklake.md)).
