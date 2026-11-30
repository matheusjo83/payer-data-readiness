# ADR 0002: Evidence packages with the provenance of each fact

- **Status:** accepted
- **Date:** 2026-11-29
- **Backlog item:** [8.1](../backlog.md#81-evidence-package)
- **Decided by:** Matheus Julio de Oliveira, who approved the design Claude Code presented for item 8.1; the alternatives below were written down with this record

## Context

Phase 8 compares the pipeline before and after each change in campaign stages (historical
baseline, rerun baseline, after each fix; [backlog](../backlog.md#experimental-method)), and its
rules ask for comparable evidence tied to the commit. The scale benchmark of v3.5.0 recorded its
steps, resources, sizes and candidate pairs (`benchmark.json`) and a quality snapshot, but not what
a comparison needs to be trusted: the versions installed, the runner's image, the seeds (the
generators ran with their defaults), the identity of the data, the version of the rules, or the
logs of the job itself, which GitHub deletes after 90 days. Run
[43761757360](https://github.com/matheusjo83/payer-data-readiness/actions/runs/43761757360), the
published v3.5.0 figures, was also a pull request run: it checked out the merge of the pull request
into `main` (`37861db`), not the commit GitHub lists for it (`c164467`), a fact found only in its job
log.

## Decision

Every experimental run writes an evidence package, a directory with a manifest, its raw and summary
results, its logs with secrets removed, reproduction steps, known limitations and `SHA256SUMS`
(`scripts/evidence.py`; the design is in
[architecture.md](../architecture.md#evidence-packages)). Each fact of the manifest states where it
comes from:

| Provenance | Meaning |
|---|---|
| `recorded` | written down by the run itself, while it ran |
| `from_logs` | read afterwards from the run's job log |
| `derived_from_commit` | implied by the code at the run's commit (a default, a pin), not observed |
| `not_recorded` | unknown; its value is null, never reconstructed |

The scale benchmark writes one package per factor and the workflow's last job gathers them, with
the jobs' logs and the comparison (median and range per step and stage), into the artifact
`scale-evidence`, which the quality history archive ([ADR 0001](0001-quality-history-archive.md))
keeps for good. Runs from before the packages get one built from their archived artifacts and job
logs (`from-run`), committed in [`evidence/`](../../evidence/) while GitHub still has the logs.
The snapshot gains the release, the seeds and the rules version; older snapshots keep them empty.

What identifies the inputs: the legacy tables as generated (per table, the SHA-256 of its rows'
md5 in sorted order, taken after the seed and before CDC, untimed), the PBM files, Synthea's NDJSON
(the SHA-256 of each file's lines in sorted order) and the code system releases, combined into one
dataset fingerprint over the parts that are stable between runs. What identifies the rules: the
SHA-256 of the dbt project's definitions as they are on disk (models, tests, macros, seeds and the
project file), which works for a run of another ref's pipeline with this harness too.

## Alternatives considered

- **More fields in `benchmark.json` and the snapshot only.** Smaller, but a field without its
  source cannot tell a seed passed by the run from a default read in the code later, and the logs
  and reproduction steps would still be outside the run's record.
- **An existing format** (for example a research object crate or an in-toto/SLSA provenance
  statement). They describe artifacts and builds; none has a way to say that a fact is implied or
  unknown, which is what a package built after the run has to say. A plain JSON manifest with
  `SHA256SUMS` (readable by `sha256sum -c`) needs no tool to check.
- **A content hash of the whole lakehouse as the dataset's identity.** DuckLake writes its files
  in an order and with names that change from run to run, so equal data would not give equal
  hashes; the sources are hashed instead, before anything reads them.
- **Packages with provenance per fact** (chosen).

## Consequences

- A comparison names the facts that differ between the runs of a stage (dataset, parameters,
  versions, runner) and the ones that are not recorded, so equality is never assumed.
- Fingerprinting the legacy tables reads them once more before the CDC initial load, which may warm
  the page cache for that step; the files are fingerprinted after the last step for that reason.
  The historical baseline did not do either, which is one more reason for the rerun baseline.
- Any change to the dbt project's definitions, a description included, changes the rules version:
  two runs with the same value ran the same rules, two with different values may not have.
- Synthea's CarePlan and AllergyIntolerance differ between runs with the same seeds (checked: two
  runs a fortnight apart differed in those two files only), so they are fingerprinted but left out
  of the dataset fingerprint. The data after the change batch is not part of the identity either:
  until 2026-11-30 the batch used Postgres's `random()` and the clock and was not repeatable; it
  now runs on the generator's reference date with a fixed clock (`parameters.change_batch_clock`,
  a fact added later, not required of the older packages), but the identity stays the data as
  generated.
- The committed historical packages grow the repository once (about 3.3 MB of files); a run's
  package afterwards goes only into its artifact and the archive.
