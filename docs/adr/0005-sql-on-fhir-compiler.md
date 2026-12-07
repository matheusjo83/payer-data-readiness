# ADR 0005: SQL on FHIR views compiled to DuckDB SQL

- **Status:** accepted (**retrospective**, written on 2026-12-07 for backlog item [8.10](../backlog.md#810-architecture-decision-records))
- **Date:** 2026-09-29 (the merge of the pull request that put it in place; the sources do not date the decision itself)
- **Decided by:** Matheus Julio de Oliveira, from three options Claude Code presented with a recommendation ([write-up](../write-up.md#sql-on-fhir-compiled-to-duckdb))
- **Sources:** pull request [#3](https://github.com/matheusjo83/payer-data-readiness/pull/3) (commit `47994f5`, Phase 4); [architecture.md](../architecture.md#sql-on-fhir); [write-up](../write-up.md#sql-on-fhir-compiled-to-duckdb)

## Context

SQL on FHIR v2 ViewDefinitions project FHIR resources into tables with FHIRPath expressions. The
goal was to run them inside the lakehouse, on the raw FHIR JSON, as part of the dbt build.

## Decision

A compiler written for the project (`fhir/sof_duckdb/`, a FHIRPath parser and the compiler) turns
each ViewDefinition into DuckDB SQL; `make views` writes one dbt macro per view, parameterized by
its source, and `--check` fails on a macro that is out of date.

## Alternatives considered

As the write-up records them:

- **The JavaScript reference implementation.** It runs outside the database.
- **Pathling on Spark.** It runs outside the database.
- **A compiler to DuckDB SQL** (chosen; Claude Code's recommendation).

## Consequences

- DuckDB does not allow subqueries inside lambda functions, so every FHIRPath expression becomes
  an expression over a single resource (a `JSON[]` collection) and every `select` a list of rows.
- The project maintains the compiler. Pull request #3 recorded 133 of 133 shareable tests of the
  official suite (pinned at its commit `0821b67`) and 3 of 11 experimental ones; `lowBoundary` and
  `highBoundary` are not implemented.
- The views are checked against hand-written models and round trips (`gold.fhir_view_parity`).
  Item 8.3 later changed how paths are extracted, with the same output and tests.
