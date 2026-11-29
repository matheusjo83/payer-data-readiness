# Evidence packages

Packages of earlier experimental runs, kept in the repository because what they were built from
does not last: GitHub deletes a run's job logs after 90 days. The format, the provenance of each
fact and the commands are in [ADR 0002](../docs/adr/0002-evidence-packages.md) and
[architecture.md](../docs/architecture.md#evidence-packages). New runs do not add packages here:
the scale benchmark workflow uploads its own as the artifact `scale-evidence`, which the quality
history archive keeps.

| Directory | Run | Stage | Built |
|---|---|---|---|
| [`v3.5.0-historical/`](v3.5.0-historical/) | [43761757360](https://github.com/matheusjo83/payer-data-readiness/actions/runs/43761757360), the v3.5.0 scale benchmark (1x, 10x, 30x) as published in [results.md](../docs/results.md#scale-benchmark) | historical baseline | 2026-11-29, from the archived artifacts (branch `quality-history`, `scale/43761757360/`) and the jobs' logs |

Check them with `make evidence-verify` (or `sha256sum -c SHA256SUMS` in a package). Build one
again with `python scripts/evidence.py from-run <run id> --dest <dir>`: while GitHub has the logs,
it gives the same files but for `created_at` in the manifest (and so the manifest's line in `SHA256SUMS`).
