# ADR 0001: An append-only branch for the data quality history

- **Status:** accepted
- **Date:** 2026-11-28
- **Backlog item:** [8.0](../backlog.md#80-durable-quality-history)
- **Decided by:** Matheus Julio de Oliveira, from alternatives Claude Code presented

## Context

The data quality history (v3.5.0, pull request #26) is rebuilt on every run from the artifacts of
earlier runs: each CI run of `main` uploads its snapshot (`quality-snapshot`) and its reports
(`reports`), each scale benchmark run its `scale-results-<factor>x`, and `make dq-history`
downloads them. When it was built, the store chosen was the artifact itself, with no database
that outlives a runner and no commit from CI; its documentation noted the cost, GitHub's 90-day
retention of artifacts.

On 2026-11-28 the repository had 22 finished CI runs of `main` and 2 scale benchmark runs, about
3.8 MB of artifacts, each with GitHub's SHA-256 digest. The first ones, from 2026-09-30, expire on
2026-12-29. The local cache of downloaded snapshots lives under `data/`, which git ignores and
`make reset` deletes. After that date, a clean clone could no longer rebuild the history it
publishes.

## Decision

An orphan branch, `quality-history`, keeps each finished CI run of `main` (started by a push) and
each scale benchmark run for good: a directory per run with `run.json` (the run and its artifacts
as GitHub describes them), the snapshot the collector builds, a byte copy of each artifact checked
against GitHub's digest, and `SHA256SUMS`. A workflow of its own, the only one with
`contents: write`, writes it with an idempotent sweep, one commit per run, and the collector reads
it before the artifacts. The design is in [architecture.md](../architecture.md#data-quality-history).

The requirements set for it, and how each is met:

| Requirement | How |
|---|---|
| Idempotence | A sweep skips the runs that have a directory; a second sweep commits nothing. |
| Concurrent CI runs | One sweep at a time (a concurrency group); every sweep archives all the runs missing, so a dropped trigger costs nothing; a refused push is rebased and retried, and stops if another writer archived the same run with different files. |
| Integrity | Each zip checked against GitHub's digest before the commit; `SHA256SUMS` per directory; each snapshot equal to the one built again from the archived zips. |
| No overwrite | The script refuses to write into an existing directory; `verify` refuses any commit that changes, removes or renames a file, or touches more than one run; a repository ruleset refuses force pushes and deleting the branch. |
| Recovery | `make dq-history ARCHIVE_ONLY=1` rebuilds the history from the branch alone; the zips are kept so that a snapshot can be built again if the collector changes. |

## Alternatives considered

- **Assets of a dedicated release**, uploaded by CI. No commits and no growth of the git
  repository, like the evidence the releases already carry. Not chosen: a release is meant to
  describe a version, and its assets can be replaced or deleted without a trace in history.
- **Snapshots committed to `main` by hand** (for example at each release). No write permission in
  CI. Not chosen: whatever ran between two commits depends on the 90 days again.
- **The orphan branch** (chosen). The git history itself records what was added and when, which
  the add-only rule makes checkable. It reverses part of the v3.5.0 choice of no commits from CI,
  limited to a branch that shares no history with `main` and to one workflow.

## Consequences

- The history no longer depends on GitHub's retention: since 2026-11-28 a local copy of every
  artifact still available had been kept outside the repository, until the first sweep archived
  them.
- A plain `git clone` fetches the branch too: about 3.7 MB at the start and about 0.25 MB per run
  of `main` after it (the `reports` artifact). `git clone --single-branch` does not.
- The workflow cannot run before it is on `main` (`workflow_run` and `schedule` use the default
  branch's files), so the first archive is written after the merge; until then `make dq-check`
  reports that there is no archive to check, and from then on a missing archive fails it.
- Pull request runs and local runs are not archived, as they were not part of the history before.
- A run re-run after it was archived keeps its first archived state. The re-run's own
  `make dq-check` leaves that run out of its archive comparisons: its snapshot replaces the
  archived one in its own history, and GitHub then serves the later attempt's artifacts, so
  comparing either with the archive would fail every re-run (as it did for run 46614592299,
  whose first attempt failed on a tx.fhir.org outage). The comparison with GitHub's artifacts
  takes the newest and oldest archived runs whose attempt is still the one GitHub serves.
  The history check of a run rebuilt from its reports reads such a run's `reports` from the
  archive, the attempt the history collected.
- The ruleset protects the branch from accidents and from every workflow, not from the
  repository's owner, who can turn it off; what shows a change then is `verify`, which rejects any
  history that did more than add runs, and the copies of the branch in other clones.
