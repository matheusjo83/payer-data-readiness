# ADR 0006: Probabilistic record linkage with Splink, measured against a deterministic baseline

- **Status:** accepted (**retrospective**, written on 2026-12-07 for backlog item [8.10](../backlog.md#810-architecture-decision-records))
- **Date:** 2026-09-30 (the merge of the pull request that put it in place; the sources do not date the decision itself)
- **Decided by:** Matheus Julio de Oliveira, who chose Claude Code's recommendation on three decisions: the second source, the method and the scope ([write-up](../write-up.md#identity-resolution))
- **Sources:** pull request [#12](https://github.com/matheusjo83/payer-data-readiness/pull/12) (commit `624fe73`, Phase 7); [architecture.md](../architecture.md#the-pbm-feed-and-identity-resolution); [write-up](../write-up.md#identity-resolution)

## Context

Validation says that a Patient is well formed, not that it is the same person as one arriving
through another feed. The project had no such case, so Phase 7 created one: a PBM feed with its
own cardholder IDs, injected variations at documented rates and a ground truth.

## Decision

Splink, a Fellegi-Sunter record linkage library that runs on DuckDB, as a dbt Python model inside
the lineage, trained without labels, next to an exact-rule baseline
(`identity_matches_deterministic`), so that the gain is measured rather than assumed. The ground
truth is read only by the model that scores the results. A likely match that fails the automatic
link rules goes to a review queue instead of being merged.

## Alternatives considered

The sources record the decision and its reasons, not the other methods or libraries that were
weighed: unknown.

## Consequences

- At the base volume Splink linked 98.17% with no wrong link, the baseline 93.76% with 14 wrong
  links (the twins) (pull request #12).
- The model runs on an in-memory, single-thread DuckDB, and since DuckLake it sorts its input, so
  its scores are identical from build to build ([ADR 0008](0008-ducklake.md)).
- The automatic links are guarded by rules outside the model: first names that do not disagree
  completely (from pull request #12, against twins), tightened to alike first names at scale
  (items 8.6, 8.7), and birth dates at most a year apart (item 8.11, found with another name
  distribution, [ADR 0003](0003-public-names-scenario.md)).
- `assert_identity_match_quality` fails the build on a wrong automatic link or a recall below 95%.
