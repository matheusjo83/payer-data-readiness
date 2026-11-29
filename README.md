# Data quality history archive

This branch keeps, for good, what the data quality history of
[payer-data-readiness](../../tree/main) is rebuilt from: each finished CI run of
`main` and each run of the scale benchmark, with its quality snapshot and a byte
copy of its artifacts, which GitHub deletes after 90 days.

- `ci/<run id>/` and `scale/<run id>/`: `run.json` (the run and its artifacts, as
  GitHub described them), `snapshot.json` or `snapshots.json`, the artifacts as
  `<name>.zip`, and `SHA256SUMS`.
- Written only by the Quality history archive workflow
  (`.github/workflows/quality-history.yml`, `scripts/quality_archive.py`), one
  commit per run. A run's directory is never changed once added; a repository
  ruleset refuses force pushes and deleting this branch.
- `python scripts/quality_archive.py verify` (or `make dq-archive-verify`), run
  from `main`, checks the hashes, the digests, the snapshots and that no commit
  changed or removed a file.

It shares no history with `main`. A plain `git clone` fetches it too (a few MB);
`git clone --single-branch` does not.
