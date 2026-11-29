# Limitations

- Built after the run from its artifacts and job log; facts the run did not record are marked in manifest.json, never reconstructed.
- Implied by the code at the commit, not observed in the run: git.dirty, git.release, parameters.as_of, parameters.synthea, rules_version, seeds.change_batch, seeds.legacy, seeds.pbm, seeds.synthea, seeds.synthea_clinician, versions.containers, versions.synthea.
- Not recorded: dataset.fingerprint, dataset.legacy_tables, dataset.pbm_files, dataset.synthea_ndjson, dataset.terminology, limits.watchdog_min_available_mb, runner.cpu_model, runner.kernel, versions.docker, versions.postgres.
- Timings depend on the machine: GitHub's runners of one type vary between jobs (CPU model, neighbours); compare medians of repeated runs on the same runner type, not single runs.
- The change batch picks rows with Postgres's random() and stamps them with the time it runs, so the data after it differs between runs; the dataset fingerprint covers the data before it.
- Synthea's CarePlan and AllergyIntolerance vary between runs with the same seeds; they are fingerprinted but left out of the dataset fingerprint (no model reads them).
- The NDC directory has no release to pin: it is the week's download (its Last-Modified is recorded).
- Peak memory is the largest resident set of each step's process tree (wait4), not the containers' (sampled once a second by docker stats).
