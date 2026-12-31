# ADR 0011: A data quality history built from each run's snapshot

- **Status:** accepted (**retrospective**, written on 2026-12-07 for backlog item [8.10](../backlog.md#810-architecture-decision-records))
- **Date:** 2026-11-15 (the merge of the pull request that put it in place; the sources do not date the decision itself)
- **Decided by:** Matheus Julio de Oliveira, from a design Claude Code presented (pull request #26)
- **Sources:** pull request [#26](https://github.com/matheusjo83/payer-data-readiness/pull/26) (commit `0782879`); [architecture.md](../architecture.md#data-quality-history); [ADR 0001](0001-quality-history-archive.md), which keeps it for good

## Context

Each run measured its quality in reports under `data/` and in the quality marts in gold, and both
started empty on every CI runner, so nothing accumulated from one run to the next.

## Decision

- At the end of a run, `scripts/quality_history.py` writes a snapshot
  (`data/quality_snapshot.json`): the run (time, commit, branch, scenario, CI or local) and its
  metrics as area, metric, dimension and value.
- CI uploads it as an artifact, so the history needs no database that outlives a runner and no
  commit from CI's own workflow; a collector rebuilds the history from the artifacts, including
  the earlier runs of `main` from their reports.
- A dashboard (Streamlit, in its own image) shows load reliability, CDC latency, FHIR conformance
  and identity quality over time.

## Alternatives considered

The sources record the reason to keep snapshots as artifacts (no database outliving a runner, no
commit from CI). Which other stores or dashboards were weighed: unknown.

## Consequences

- GitHub deletes artifacts after 90 days, so the history depended on them until the archive branch
  of [ADR 0001](0001-quality-history-archive.md) (item 8.0).
- **Since Phase 13 (2026-12-29)** the history is shown in a static page (`make dq-report`), and the dashboard is optional and
  experimental: four of its packages have only their publisher's word, and it serves on the network. Both are checked against gold.
- The scale benchmark marks its runs with the scenario (`1x`, `10x`, `30x`), which is how later
  items compared their metrics across runs.
