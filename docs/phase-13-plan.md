# Phase 13: design of the next steps

Plans, and what came of them. The official Synthea ran twice in UTC and the rebuild exists (2026-12-27);
E1 to E3 have run: sections 1 and 5, and the
[equivalence matrix](equivalence.md)
([backlog](backlog.md#phase-13--candidate-v3110-security-baseline)).

## 1. Rebuild of Synthea v4.0.0 (13.2, run E2)

**Done on 2026-12-27:** [the rebuild](../spikes/synthea/rebuild/README.md), equal in two builds. What
follows is the plan it came from; the README has what was used.

### What the source and the official file show

- The tag `v4.0.0` is commit `0185c09ea9d10a822c6f5f3ef9bdcbcbe960c813`. The official JAR says, in its
  manifest, that it was built from the commit before (`v3.4.0-18-ga07a65555`), on a developer's
  machine. The two commits differ in one line, the version in `build.gradle`. But the JAR has more than
  the tag: an exporter, data files under `export/`, and additional simulation resources that the
  public source does not have. The simulation resources change the content that is generated, so a
  rebuild from the public source alone gives other data. All 426 resource files of the tag are in the JAR
  unchanged. It has no attestation, and a rebuild from the tag cannot equal it byte by byte.
- The build uses Gradle 9.2.1 through its wrapper, without the distribution's checksum, and Java 17
  or later. There is no dependency lock and no verification file, and one repository of snapshots is
  declared.
- 110 components can be read from the JAR's Maven metadata. Some libraries carry none (among them
  FreeMarker, OkHttp and GraalVM's JavaScript), so that list is not complete.

### Which libraries change

| Library | In v4.0.0 | Candidate | Note |
|---|---|---|---|
| HAPI FHIR | 6.1.0 | 8.12.1 | brings the HL7 core libraries 6.9.12, Jackson 2.21.6 and UCUM 1.0.9; needs Java 17 and the module `hapi-fhir-caching-caffeine`; FHIRPath classes move to another package |
| commons-text | 1.9 | 1.10.0 or later | HAPI 8.12.1 already asks for 1.10.0 |
| FreeMarker | 2.3.31 | 2.3.35 | templates of the C-CDA export, which this project does not use |
| SnakeYAML | 1.33 | 2.7 | the constructor needs `LoaderOptions` |
| XStream, BeanUtils, JSON Smart, and others that come with these | — | set by constraints | decided from a scan of the result |

These are candidates, not pins. The starting point is upstream's open
[pull request 1712](https://github.com/synthetichealth/synthea/pull/1712), which makes most of
these changes and whose checks pass on Java 17 and 25; its author reports the same output for three
patients. It leaves FreeMarker as it is. Another one,
[1782](https://github.com/synthetichealth/synthea/pull/1782), changes the exporters as well, and is
not needed for FHIR R4. On 2026-12-27 neither was merged. Upstream's main branch has since received
two changes that compute the enrollment period and the count of encounters in UTC. They only change the
result in another time zone: with the JVM in UTC, as here, both versions do the same, so the patch does not
need them. The changes are read and applied as a patch of ours, kept in
this repository.

The risk is in HAPI's serializer and in the order of its output, not in the simulation. Hence the test
on every record, not on a sample.

### Build

1. Source: the tag's commit by its full hash, plus the patch, whose digest goes into the build's name.
2. Fetch, with network: Gradle by its published SHA-256; the dependencies, with a lock file and
   verification metadata (SHA-256, and PGP where there is a signature). No snapshot repository.
3. Compile, without network, in a container pinned by digest, as an unprivileged user.
4. Same result twice: Gradle 9 writes archives with a fixed order and date by default, and the
   official JAR's entries already have a single date. What still varies is the
   manifest (`Build-Timestamp`, `Build-Jdk`, `Build-OS`) and `version.txt`, which comes from
   `git describe`: all four get fixed values. Two builds in different directories must give the same
   digest.
5. Upstream's tests run on the patched source.
6. A CycloneDX SBOM from the lock file, compared with what is read from the JAR; a record of the build
   (source, patch, tools, digests), in the form the contract asks for.

Name: `pdr-synthea-4.0.0-rebuild.1.jar`. Its manifest states that it is an unofficial build. It is not
published.

### Licences

Synthea is under Apache 2.0: a changed copy keeps the licence and the notice, and states the changes.
The JAR includes the SBSCL library, under LGPL 3, and content from LOINC, SNOMED CT and RxNorm, each
with its terms. Local use raises none of this. Before any distribution, those terms and the licences of
every bundled library have to be reviewed.

### Acceptance

E1 and E2 use the same seeds, dates and time zone. For every resource type: the same count and the
same set of records after sorting the lines. The two types already known to vary between runs
(`CarePlan`, `AllergyIntolerance`) were measured first, below. The narrative of each Patient
names the version of Synthea, and differs too. A difference
only in the form of the JSON is reported as such; one of content stops the work.
`scripts/compare_synthea.py` makes this comparison and has been checked on the existing dataset against
itself (611,144 records, about two seconds).

### The official JAR in UTC (2026-12-27)

Two runs in the sandbox, with the pinned JAR, OpenJDK 17.0.21.1 and the settings of the dataset: 609,078
records each, in 24 files, and **equal in all 24**. They took 243 s and 163 s, with 5.7 GB at the most.

Against the seven UTC runs of 2026-12-23, 22 files are equal and two differ. The known variation was
written down before the runs, but `CarePlan` had never varied in UTC. So the difference was not
accepted until its content was seen: a run with one thread gave all 24 digests of one of the earlier
runs, and was compared record by record.

- `CarePlan`: 3 of 1,699 plans have "Allergy education" once or twice. The narrative lists the
  activities, and changes with them. The rest of each plan is equal.
- `AllergyIntolerance`: 4 of 700 have or lack the severity of their reactions. Nothing else.

Which of these comes out depends on how the JVM runs: heap and threads. The same conditions gave the same
bytes every time. Nothing was normalized but the order of the lines.

### E1, the control (2026-12-27)

The canonical data is generated with **one thread** (`THREADS=1`). It gave again the same bytes in all 24 files
as the earlier runs with one thread, under other limits of memory and processors.

`spikes/engine/isolated_pipeline.sh` then ran the pipeline twice in the sandbox: the generators of the legacy
and PBM data, the first CDC load, dbt, the SQL on FHIR conformance, the blocking analysis, a batch of changes, the
next sync, the incremental and the full dbt build, and the reconciliation with PostgreSQL.

- dbt: 402 nodes, none failed, 6 warnings that test the planted quality issues. The same after the changes.
- The published identity figures again: 97.33% recall, no wrong link, 93 in review; 98.33% after review; dedupe 96.81%.
- Between the two runs only times and identifiers of a run differ. Every score is equal in all its digits.
- 92 to 110 s and 3.0 to 3.1 GB of memory (without the page cache), with 4 processors.

Not covered: the FHIR servers and gateways, their validation, the slot drill, Airflow and the dashboard. PostgreSQL's
locale was C.UTF-8.

### E2a, the rebuild from the public source (2026-12-27)

The first rebuild gave the same bytes twice, and **other data than the official JAR**: 569,749 records, 558 patients
instead of 556, and other claims, amounts and diagnoses. **E2a is not accepted**, and is kept as it is.

The official distribution has additional simulation resources that the public source does not have. An earlier
reading of the file missed them. Two diagnostic runs, one that takes them out of the official JAR and one that
adds them to the rebuild, show that they are the whole difference: nothing else of the official JAR counts for
what this project uses. They are functional inputs of the simulation, whatever their format.

### E2b, the rebuild with those resources (2026-12-27)

`pdr-synthea-4.0.0-rebuild.2.jar` is the first rebuild plus exactly those resources, taken from the official JAR and
checked one by one (`spikes/synthea/rebuild/official_resources.py`). It is for local comparison only: neither the
JAR nor the resources are in this repository or will be published, and their origin and terms are not settled.

| Compared with E1 | Result |
|---|---|
| Files | 23 of 24 with the same bytes, in two runs |
| `Patient` | its 556 records differ only in the version of the generator in the narrative, checked in each |
| Tables of the pipeline | 246 of 246 equal, with no rounding |
| dbt | the same nodes and results, before and after the changes |

**E2b is accepted for what this project uses**: FHIR R4 in NDJSON, these settings, one thread. The two JARs are not
equivalent as a whole.

### The exporter that fails in the rebuild

One of upstream's 628 tests fails in the second rebuild: `BB2RIFExporterTest`. It exports claims in RIF, the format of a
CMS sandbox, and for a home health stay it draws a code from `export/hha_pps_case_mix_codes.csv`.

- **The table is not public.** Upstream's `.gitignore` names it with the other code maps, and it is in neither the tag nor
  the main branch. The official JAR has it. Nothing here replaces it.
- **It is not one of the simulation resources**, but they are why the test fails now: with them the test's 20 people have
  other stays, and one is in the years that use that table. The first rebuild lacks the table too; nobody needed it.
- **It has no effect on this project.** The exporter only starts with `exporter.bfd.export`, which is off. With the
  **49 classes of the RIF exporter taken out** of the JAR, the generator gave the same 24 files, byte by byte.

The test stays as it is, failing, as evidence.

### What generates the data, and what computes with it (decided, 2026-12-28)

The official JAR is accepted as the **external generator of the experimental inputs**, and only in isolation. It is not part of the computational baseline.

| | Generation | Computational baseline |
|---|---|---|
| Program | Synthea v4.0.0, the official JAR, and its Java | DuckDB, dbt, Splink, PostgreSQL, the gateways and the rest of the solution |
| When | before, once per run, in a container without network | after, on the files |
| What crosses | 24 NDJSON files, compared byte by byte with `scripts/synthea_dataset.json` | nothing goes back |
| What is approved | the use, not the program. It is not distributed, nor is the rebuild | each component, by the contract |

**What the separation does not do.** The generator's libraries, their known defects and the missing proof of its build stay in the inventory and in the reports, as the
generator's own. A finding is not closed because the program is outside. What can be said is narrower: the files are the same as the reviewed ones, so a changed generator would be noticed
in them; and it cannot be said that the generator is free of defects.

## 2. Isolation for E1 and the test of the new engine

| | E1: official Synthea, UTC | Engine 2.0.x (13.1) |
|---|---|---|
| Working copy | a separate clone, outside this one | another one |
| Historical data | not mounted | not mounted; a copy of the E1 files, read-only |
| Output | a new directory, given by `SYNTHEA_OUTPUT_DIR` | a new data directory |
| Catalog | none | its own Compose project and volume, a new DuckLake catalog in format 1.0 |
| Network | none (`--network none`); the JAR is copied in and its digest checked | an internal network, with only the databases |
| User and system | unprivileged, read-only root, no capabilities, no new privileges | the same |
| Limits | 4 CPUs, 8 GB, 10 GB of disk | 8 CPUs, 16 GB, 30 GB of disk |
| Credentials | none: empty environment and home | only those of the test databases |

The limits are starting values. In this WSL environment, the Docker disk is on the Windows drive:
its free space is checked first.

`spikes/synthea/isolated_run.sh` runs the generator as in the first column, with `bwrap` instead of
Docker: no network, no view of the project's data, only its output writable. It has been tested up to
the JAR, with a file that is not one.

**Order for the engine. Each step stops the next.** `spikes/engine/check_engine.py` does steps 2 to 5,
and a first measurement of time and memory. Its answers on 1.5.6 are the reference: two runs differ
only in time and memory. One of them is worth knowing: after a commit that DuckLake refuses, 1.5.6 does not
let go of a catalog kept in a file until the process ends. The project's catalog is in PostgreSQL and is
not reopened in the same process.

1. **Before installing:** digests, signatures and attestations of the exact files, for this
   architecture. What was shown for one architecture is not used for another.
2. **Extensions:** the files already verified go into a local directory, and are loaded from there.
   (The project's code called `INSTALL` then; since round 13 the extensions are inside its own build of DuckDB.) The run needs the local
   directory as its repository, and `autoinstall_known_extensions` and `autoload_known_extensions`
   set to false.
3. **Do those settings work?** With no network and an empty extension directory: a query that needs a
   missing extension has to fail with an error that names it, and leave no file. Then, with only the
   expected ones, `duckdb_extensions()` has to list exactly those. The same check with the settings
   on shows that the test can tell the difference.
4. **Time zones:** the same timestamps with and without zone, `current_timestamp` and
   `to_timestamp`, on both engines, with the session in UTC and in another zone.
5. **Catalog:** create, write, read, close and reopen; the format is still 1.0; a commit that fails
   loses no referenced file. The two engines never open the same catalog.
6. **Pipeline:** the same dbt nodes, types and results as E2, and the identity decisions compared
   one by one.

## 3. The CI

Before: one job, every step after the other; the
last run of `main` took 39 minutes, and the median of 14 runs was about 32.

| Job | What it does |
|---|---|
| `inputs` | what comes from outside, and the isolation tried with harmless stand-ins (section 7) |
| `synthea`, `campaign` | the generated data, once; the evidence of the scale campaign |
| `scope` | says whether the change needs everything |
| `offline` | every check without servers or data, with those of this phase and the planted defects of the contract |
| `data` | lakehouse, slot drill, publication, audits, Patient Access, CDC, incremental publish |
| `provider-api` | Provider Access, Payer-to-Payer, API security, validation of their messages |
| `prior-auth` | prior authorization, failures, validation of their messages |
| `validation` | HL7 validator on the samples of gold |
| `closing` | reports of all, traceability, quality history, dashboard |
| `pipeline` | the one result: the check to require, if `main` is protected |

- **Each job builds its own state from the same seeds.** Only reports and the lakehouse of `data` go to
  `closing`, as artifacts of the same run. A missing report is an error. Each archive starts with the list of
  its files and their digests, the commit and the run: one that is cut short, changed, of another run, or
  that has a file the job does not hand over is refused whole.
- **A change of documentation, of the contract or of offline tests runs only `offline`.** Code is listed file
  by file, each with the offline target that tests it, and a test checks that the job runs that target. A new
  file is not on the list, and runs everything. Runs of `main` and runs started by hand are always
  complete and are no longer cancelled by a newer one.
- **`pipeline` knows which jobs there are.** One that is missing from what it waits for, that was cancelled or
  skipped against the scope, or that ran against it, is a failure; so is a scope it does not understand.
- **In a draft pull request the heavy jobs are held**, those that run third-party servers and
  generators. `pipeline` fails until the draft is marked ready for review, which starts them: opening
  a pull request does not run them by itself, and nothing passes without them. The scale benchmark
  starts only at that moment, too: every run of it, even one that skips its jobs, enters the quality
  history's archive, which only grows.
- **Actions are pinned by commit**, with the version in a comment, in all six workflows; no checkout keeps the token.
- **No path filter on the triggers**, so the result is always reported.
- **Two slow parts were fixed:** the insertion of the history's metrics, one by one, which grew with
  the history (28 s to 0.1 s locally, for 27 thousand rows); and the audits of the two servers, now at the
  same time.

**Measured, in the first complete run on GitHub** (2026-12-28, by hand, `d8a973d`,
[run 52198611803](https://github.com/matheusjo83/payer-data-readiness/actions/runs/52198611803)). One run is one measurement.

| | One job (`main`) | Now |
|---|---|---|
| Time | 39.3 min the last, 21 to 39 in 13 runs | **26.1 min**, without the last steps of `closing` (below) |
| Machine time | the same 39.3 min | 69.1 min |

The longest way is `synthea` (2.4 min), `provider-api` (20.9) and `closing` (2.1). In `provider-api`, 7.6 min are the preparation
and 5.9 the validator, which loads packages: the same packages took it a third of the time in the job without FHIR servers running.
The estimate was 17 to 22 minutes: it was too low. **The goal of 20 is not reached.**

**Why the validator is slow (2026-12-28, measured here).** For each definition of the terminology packages it goes through all of those it
has loaded, in one thread: what counts is the speed of the memory. Without any server it was slow here too, so the servers
are at most a part of it. The order of the guides and the collector's pauses do not matter. With large pages of memory and the parallel collector the
same 32 packages loaded in 49.7 s instead of 68.4 s (one pair of runs at the same time). The CI now uses both, and stops the
servers before the validator, once their checks are over.

| Job | Result |
|---|---|
| `scope`, `offline`, `inputs`, `synthea` | passed |
| `data` | passed: 143 of 143 API checks, both audits, CDC, the second publication, the restart |
| `provider-api` | passed: 175 of 175, security 112 of 112, messages valid |
| `validation` | passed: 2,304 samples, none with an error |
| `prior-auth` | 107 of 107 and the 12 failure checks passed; **the validation failed**, in 1 of 10 messages |
| `campaign` | failed, as expected: no evidence for this commit |
| `closing` | failed at the traceability matrix, 50 of 51, for the same message. **The snapshot, the history and the dashboard did not run** |
| `pipeline` | failed: the three above, and the check of the codes |

**The message:** the published index of one FHIR package, the Subscriptions Backport, is empty. With network the validator had
made its own. The package was there, and it did not see its definitions. The index is now left out if it does not list the package's
files. **The correction ran with the validator on 2026-12-28:** the package gives 24 definitions instead of 1, and the 10 messages have no error.

**A second defect, found before it could show:** the last check of `closing` compares the history with the runs on GitHub, and the new CI ran it
without network and token. It would have failed. It now has both, read-only, like the step that collects the history. The rest of `closing` was
rehearsed with the files that the jobs of this run had handed over.

The scan, the collection and the evaluation of the contract run once per frozen commit, not on every push.

## 4. DuckDB 2.0.1 on its own (2026-12-27)

`spikes/engine/check_engine.py` ran on 1.5.6 and on 2.0.1 in the sandbox, with new databases and
catalogs, the extensions given as files, and no network. It covers the settings, time zones, Arrow both ways, the
project's lambdas, the blocking analysis, the two Splink models on people made for the test, and DuckLake
with its catalog in a file and in PostgreSQL 16.

**Every result of a query is equal in both**, the content of the Splink tables (to six decimals) and of the
DuckLake tables included. What changed, and what E3 needs:

| 2.0.1 | For E3 |
|---|---|
| A result of `execute()` read with `fetchone()` stays open, and `sql()` or `register()` on the same connection then fails. `execute()`, `commit()` and a cursor work. | `count_pairs` failed and now reads the whole result, which works on both. So do all the scripts now; `make ci-test` finds a new use. |
| DuckLake creates new catalogs in format 1.1. A catalog cannot go back. | `DUCKLAKE_VERSION '1.0'` when a catalog is created: tested. A catalog of ours is opened only as a copy. |
| Each connection opens `async_threads` for files, four per processor, which `threads` does not limit. | A budget, below. Four writers at once had passed the sandbox's limit of 512 tasks and could not connect. |
| `lambda_syntax` no longer exists. | Nothing: only the offline test of the lambdas sets it, and only where it exists. |
| A process can open a catalog again after a commit that was refused. | An improvement. |

**Threads.** Measured in a process, on 20 processors. The number is 1 + databases × (`threads` − 1 + `async_threads`);
1.5.6 has no `async_threads`, and there PyArrow and NumPy add 19 when imported.

| `threads` | `async_threads` | Databases open | 1.5.6 | 2.0.1 |
|---|---|---|---|---|
| default (20) | default (80) | 1 | 39 | 100 |
| 4 | default (80) | 1 | 23 | 84 |
| 4 | default (80) | 4 | 32 | 333 |
| 4 | 16 | 1 | | 20 |
| 4 | 16 | 4 | | 77 |

The AWS extension adds 10. The budget of E1, E2 and E3: 4 processors, `threads` 4, `async_threads` 16 (what a machine of 4
would have), 3 GB for each connection, 8 GB and 1,024 tasks for the whole. E1 used 100 tasks at the most.
These are figures of one machine, not of a cloud.

Time and memory on this small workload were about the same. This does not cover the pipeline, dbt-duckdb,
larger data, arm64, or the provenance of the binaries, for which nothing changed.

## 5. DuckDB 2.0.1 on the pipeline (E3, 2026-12-27)

The same pipeline, limits and code as E1, with DuckDB 2.0.1, PyArrow 26.0.1 and the extensions given as files. **E3a**
reads the frozen files of E1, so only the engine changes; **E3b** those of E2b. A new catalog each time, in format 1.0.

- Every step passed, and dbt gave the same 402 nodes and results, the 6 warnings included.
- **238 of 246 tables are equal**, E3a to E1 and E3b to E2b. The other 8 have Splink's scores, which differ after the 14th digit
  (1.8e-14 in the weight and 3.1e-15 in the probability, at the most).
- **No identity decision changes.** The score nearest to a threshold is 0.0047 away, about 10¹² times the difference. Three
  cardholders have two best candidates with the same score, exactly and in both engines: the member ID decides.
- The sequence number of a change (`_lsn`) also varies between two runs of one engine: it is PostgreSQL's position.
- SQL on FHIR: the same report, 133 of 133 of the shareable tests. The DuckDB queries of the FHIR scripts, run without
  servers on what both runs left, give the same answers. Transactions, conflicts, time zones and Arrow: as in section 4.

**Why the scores differ.** Two causes of rounding, found by elimination:

1. A `GROUP BY` or a join gives its rows in another order, and a sum of `DOUBLE` depends on the order.
2. 1.5.6 converts a decimal literal of 16 or more digits to a `DOUBLE` that is often not the nearest one (1,061 of 4,000 with
   17 digits). 2.0.1 always gives the nearest. Splink writes its parameters as such literals.

With every intermediate table sorted and the literals written as `DOUBLE`, **all scores are equal in every bit**. Either
change alone is not enough. The models keep their code: this was a diagnosis.

**Time and memory**, two runs of each, alternated, one at a time, with the budget of section 4:

| | 1.5.6 | 2.0.1 |
|---|---|---|
| Whole pipeline | 93 and 88 s | 91 and 89 s |
| dbt build | 27 and 26 s | 22 and 23 s |
| Memory, without the page cache | 3.0 and 3.1 GB | 2.5 and 2.5 GB |
| Conformance suite | 2 s, 93 MB | 10 s, 2.5 GB |

Too few runs, and too small a volume, to claim a gain. The conformance suite is that of before the correction below.

### The memory of nested `repeat`

- **Where:** three `repeat` elements of SQL on FHIR, one inside another, a case of the official suite. The compiler wrote
  each of the 10 levels as a lambda inside the last.
- **When:** while the engine binds the query, before the optimizer: `DESCRIBE` alone takes it, `memory_limit` does not hold
  it, and 1.5.6 takes 2 MB. In 2.0.1 each level of nesting takes twice as much: 155 MB for 6 levels, 608 MB
  for 8, 2.4 GB for 10.
- **Reach:** no view of the project uses `repeat`. Its 6 views have at most 4 lambdas nested, and take up to 10 MB. The FHIR
  servers use PostgreSQL, not DuckDB.
- **Official correction:** none in a release: 2.0.1 is the last one. The builds of 2.0.2 in development still have it, and those of
  2.1.0 do not (11 MB).
- **Ours:** the compiler now goes down the levels with one fold (`list_reduce`), so the nesting does not grow with them.
  The rows and their order are the same on both engines, in 57 comparisons with the suite's cases and random trees (10,748
  rows). In 2.0.1 the case takes 23 MB, and the whole suite 0.1 GB instead of 2.5; its report is the same, byte by byte.

The memory of a process still has to be limited from outside, as in the sandbox and in the CI, since the engine's own limit
does not cover this phase.

**Recommendation: go to 2.0.1 when the FHIR servers have been run on it, not before.** It gives the same decisions, reads
decimals right, and the one regression found has a correction here. 1.5.6 stays the control. A 2.1 is not needed for this.

### A lost answer to a `COMMIT` (2026-12-28)

`spikes/engine/lost_commit.py`, with a disposable PostgreSQL and local files: the connection to the catalog is cut before the database gets the
`COMMIT`, or after it has committed and before its answer comes back. **1.5.6 and 2.0.1 do the same:**

| Cut | The writer is told | A new connection finds |
|---|---|---|
| before | the commit failed | nothing of the write: true, and it can be done again |
| after | **the same error** | **a snapshot that names files that are gone.** DuckLake took the commit for a failure and deleted them. The table cannot be read |

- It is loud, not silent: every read of the table fails. But doing the write again does not repair it.
- **What repairs it:** the table is made again from the snapshot before the write (`AT (VERSION => …)`), whose files are whole, and the write is done again. It gave
  the exact rows, twice, on both engines. A key in the snapshot's message (`set_commit_message`) tells the two cases apart.
- **In this project** (from its code, not tried) the loads and dbt replace whole tables, so running them again repairs them. The change tables of the CDC are the exception: their position is
  committed with them, so a later sync goes on after the lost changes. There a new snapshot is needed (`python ingestion/cdc_legacy.py snapshot`).
- It is not a difference between the engines, so it does not decide between them. It matters more where the catalog is far away, as in a cloud. The pipeline does not
  detect it by itself yet: that is an improvement to be decided. On S3 it was not tried.

### With the FHIR servers, and the pins (2026-12-28)

`spikes/engine/with_servers.sh`, on the commit that pins DuckDB 2.0.1 and PyArrow 26.0.1: the project's own services, images by digest, a new catalog in format 1.0, and
everything that uses DuckDB in the sandbox, in UTC, with 4 threads, 16 for files and 3 GB. The 18 steps passed, in 18.5 minutes on this machine.

| Check | Result |
|---|---|
| Publication, first and incremental, and a restart of HAPI | passed, the same totals after the restart |
| Audit of references, both servers, before and after | passed |
| Patient Access / Provider Access and Payer-to-Payer / security | 143 of 143 / 175 of 175 / 112 of 112 |
| Prior authorization / failures | 107 of 107 / 12 of 12 |
| CDC and its reconciliation; repeatable change batch; SQL on FHIR | passed |
| 77 tables of silver and gold | the names, columns, types and numbers of rows of E1 and E3a. Between two of these runs, the content is equal but for times, load identifiers and log positions |

- The content of the 77 tables was not compared again with 1.5.6: that was done in E3, for 246 tables.
- Two runs before it were not valid, for faults of the test's own set-up: the sandbox did not have Docker's address, so two checks could not kill a container. The checks were not changed.
- **A limit:** the lock files leave dbt's native parser out. An installation from `requirements.txt`, as a local one does, still brings it, and the project does not use it. The Airflow image did too, [until it was corrected](#airflows-image-2026-12-28).

**Not shown:** S3, 10 and 30 times the volume, ARM64. The pins are a candidate's, not an approval.

## 6. dbt and its native parser

dbt 1.12 depends on `dbt-core-experimental-parser`, whose source package downloads a native program of
174 MB when it is installed. **Decided (2026-12-28): stay on 1.12, and leave the program out.**

| | 1.12 | 1.11.17, the last line without the download |
|---|---|---|
| Support | active until 2027-07 | ended for this line on 2026-12-18 |
| Python 3.14 | works | does not load: its `mashumaro` fails |
| dbt-duckdb 1.11.0 | accepts it | accepts it |
| Proof of who built the package on PyPI | none | none |

- The parser is used only with `--use-v2-parser`, which the project does not set. Without the program
  installed, 1.12.5 parsed the project and built all of it, 402 nodes, in the sandbox (2026-12-27).
- The last versions of the parser published as wheels are alphas, outside what dbt-core asks for. So an offline
  installation has to skip this dependency, and install every other package from a list with digests.
- If the parser is ever wanted: its wheel, obtained and checked beforehand, with its own entry in the inventory.

## 7. The first complete CI, and the scale campaigns

**The campaign (1x, 10x, 30x) is run by hand, once, on the candidate.** No event starts it. The job `campaign` of the CI then
asks for its evidence (`scripts/campaign_gate.py`), and the run fails without it:

- a run of the benchmark started by hand, in which every job passed, with its files whole;
- the three factors, of that commit, with the standard seeds, volumes and names, and no other ref's pipeline;
- the packages of `requirements.lock`, the canonical Synthea files, this commit's dbt rules;
- each of these recorded by the run itself. What is missing or unknown is a failure, and no option skips it.

It counts for another commit only if every file that differs is on the CI's list of files the pipeline does not
read. So prose does not repeat a campaign, and any other change does.

### Preparation with network, work without it

Each job has two parts. In the first it brings in what it needs, and in the second it has no way out.

| What comes in | How it is accepted |
|---|---|
| Python packages, also inside our images | lock files, by digest, and nothing else |
| Images | by digest. Ours are built from files by digest, and never while the job works |
| DuckDB's extensions, HL7 validator, 54 FHIR packages, ICD-10-CM, SQL on FHIR tests | `scripts/ci_inputs.json`, by digest, also when they come from a cache |
| NDC directory | the FDA replaces it every day and keeps no old ones. The digest and date of a reviewed one are recorded; another is taken as an **update** if it is later, with other content, the same files and columns, and a number of packages within 5%. Anything else is an **unexpected change**, and stops the run. One copy per run |
| Synthea's data | generated once per run, with one thread, in a container without network; compared with `scripts/synthea_dataset.json` |
| Files of another job | by the digest that job gave as its output, then file by file |

`data/ci_inputs/manifest.json` has the source, version and digest of each, and goes with the reports.

| Then | How it is shown, on the runner itself |
|---|---|
| The steps that work on data reach only the runner and Docker's networks, with limits (`scripts/ci_offline.sh`) | each step first tries three addresses outside, and does not start if one answers |
| The containers cannot reach the outside: a firewall, and an internal network for HAPI | harmless stand-ins with the real networks, mounts and limits try it before any service starts (`scripts/ci_isolation.py probe`) |
| No capabilities, no new privileges, limits of memory, processes and processors, ports only on the loopback address, no Docker socket, no credentials | the same stand-ins; then the containers themselves, created and not yet started |
| The validator has no network at all, but for its questions about codes (below) | its container |
| Storage | the gateways can write 64 MB in memory; for the others, the job stops the containers if the disk is almost full |

The job `inputs` does all this, without the real services, in every run, drafts included.

**The codes.** The validator used to ask tx.fhir.org about each code. In the first complete run it had no network, and did not check them.

*Without any server* was looked at first. ICD-10-CM and NDC are public, and the lakehouse checks every one of their codes. CPT, LOINC, SNOMED CT, the
NUBC codes and X12 are licensed: a copy of ours would need those licences, and an update for each release. A server of our own has the same
problem. So the validator asks the official server through `scripts/tx_proxy.py`, and nothing else can:

| Rule | How |
|---|---|
| One destination | `tx.fhir.org`, fixed in the program, with its certificate verified. Redirects are not followed. On a runner the program's scope reaches only that server's addresses |
| No general proxy | it listens on a socket that only the validator's container is given; an address, another path or another method is refused |
| Only questions about codes | each request is written again from lists of operations, parameters and forms of value. Another resource, an identifier, narrative or free text is refused or left out, and so are the validator's own headers |
| No silent gap | no answer, a refusal or an error of the server is recorded, and **the validation fails**. It is never counted as valid |
| What was checked | `terminology_coverage`, in each summary: questions, answers, and codes by system. Apart, as **not checked**: codes of systems the server does not have (X12, NUBC), and `not_in_fragment`, those of CPT that are not in the small part of it that the server has, for which it answers "true" with a warning |

It is tried in each job before it is used, with a code that exists and one that does not; `scripts/test_tx_proxy.py` tries the refusals offline. The
job `pipeline` accepts no other server.

**The five guides through it (2026-12-28, one run here):** 2,318 resources and messages, none with an error; 158 questions, all answered, none refused, in 266 s. An
earlier run had refused 8, about value sets that the validator makes itself and names by a UUID: they are allowed now, by that form only. **Not checked:** 38 of
the 42 questions about CPT, and the 27 about systems the server does not have. On a runner: [the second complete run](#the-second-complete-run-2026-12-28).
 What is left: the public server can be down, and then the CI is red; and a code or its display text
that came from a real record would leave with the question. The data here is synthetic.

**Known limits:** a step can still look a name up, through the runner's resolver; the steps can use Docker, which is
outside their scope; Java comes from the runner's action, by version and not by digest; everything is for x86-64. On a
development machine there is no firewall, and in WSL the gateways do have a way out: the stand-ins show it.

**Sequence** (in detail, with the merges and the criteria: [approval](phase-13-approval.md))**:** the draft with the light jobs; a complete CI by hand on the frozen commit, which ends red for the missing
campaign and shows everything else; the campaign, once; the CI again; and only then ready for review.

### The second complete run (2026-12-28)

Run 52409358842, by hand, on `5210050`, the frozen candidate with DuckDB 2.0.1. **Every functional job passed, `closing` whole for the first time.** Two jobs are red, as
expected: `campaign`, because there is no campaign of this content, and `pipeline`, because of it.

| | |
|---|---|
| Patient Access, Provider Access with Payer-to-Payer, security, prior authorization, failures | 143, 175, 112, 107 and 12, all passed |
| Traceability | 51 of 51 requirements |
| Quality snapshot, history and dashboard | 71 of 71 checks |
| Validation, five guides | 2,318 resources and messages, no error. 22 known errors, with their reasons, in the Payer-to-Payer messages |
| Questions about codes, in three runs of the validator | 175, all answered, none refused. **Not checked: 39 about CPT and 28 about systems the server does not have**, counting those asked in two runs twice |

| Job | First run | Second run |
|---|---|---|
| provider-api, the longest way | 20.9 min | 17.2 min |
| ... of which the Provider Access check / the validator | 375 s / 352 s | 334 s / 159 s |
| data | 15.6 | 10.9 |
| prior-auth | 13.4 | 13.1 |
| validation | 8.8 | 7.9 |
| closing | 2.1, stopped | 3.1, whole |
| **Whole run / machine time** | **26.1 / 69.1 min** | **23.6 / 60.9 min** |

No job waited more than 3 s, and the most memory used was 7.9 GB. It is one run of each, on machines that differ: the load of the claims took 77 s in one job and 128 s in another
of the same run, so not all of the difference is ours. The goal of 20 minutes is not reached.

### Questions and codes

The 175 are *requests* of three runs of the validator. They are not codes, nor all of them questions about one:

| | Samples of three guides | Prior authorization | Payer-to-Payer | Total |
|---|---:|---:|---:|---:|
| Requests, all answered | 136 | 35 | 4 | **175** |
| ... without a code in them (the server's description, definitions) | 4 | 11 | 3 | 18 |
| Questions about a code | 132 | 24 | 1 | **157** |
| ... confirmed | 75 | 15 | 0 | **90** |
| ... CPT, not in the server's part of it: *not checked* | 36 | 3 | 0 | **39** |
| ... of a system that the server does not have: *not checked* | 21 | 6 | 1 | **28** |
| ... answered as wrong | 0 | 0 | 0 | **0** |

The validator asks for one code several times, with other parameters. Each distinct code was asked again on its own, once:

| Distinct codes | In the resources | Confirmed | Not checked |
|---|---:|---:|---:|
| CPT | 10 | 1 | **9** (four questions each in the samples: 36, and one of them three times more in prior authorization) |
| Systems the server does not have: NUBC revenue 6, NCPDP 4, X12 9, this project's own 1 | 20 | 0 | **20** |

So **29 distinct codes are not checked** by anybody outside this project. After a first refusal the validator does not ask about the other codes of an X12 system, which the 28 do not show.
None of the 29 is counted as valid: the summaries have them apart (`terminology_unverified`).

**The server was available, and its coverage is partial.** All 175 requests were answered, which says that the server worked. It confirmed 90 of the 157 questions about a
code; the other 67 are about code systems that it does not have, or has in part. An answer of that kind is no validation, and a run without errors does not mean that every code was checked.

**The 22 known errors** are one defect of HRex 1.1.0, once for each of the 22 members of the match request. The guide requires `Consent.policy.uri` to be one of two addresses of its
page (`#regular`, 21 members; `#sensitive`, 1), and the validator looks for a definition there and finds none. The guide's own examples fail in the same way. The
exception accepts only that message, in that element, with those two addresses; any other error fails the run.

**Accepted** when no request was unavailable, refused or a server error; no code was answered as wrong; the codes that are not checked are listed by system; and there is no error but the known
one. `scripts/ci_jobs.py` and `fhir/validate.py` apply it.

### Protection of `main` (proposal, not applied)

| Rule of the ruleset | Value |
|---|---|
| Target | `main`, with nobody on the bypass list |
| Pull request | required, with 0 approvals: there is one maintainer, who cannot approve their own. Conversations resolved |
| Required check | `pipeline`, of GitHub Actions only, on a branch that is up to date |
| Force push, deletion | forbidden |
| Merge | by hand, with a merge commit: the hashes of the commits are in the evidence. No automatic merge |

A draft cannot pass, as its `pipeline` fails. **Dependent branches:** the second pull request goes into the branch of the first. The rule is only
for `main`, so what counts is the last step: the first one is merged last, with everything in it, or the second one changes its base
to `main` after the first is merged. Changing the base starts no run, so one more commit, or closing and opening it, is needed for a
new `pipeline`. Nothing goes to `main` on a check that ran on another base.

### Inventory and static scan (2026-12-28)

Of everything the candidate runs, on this computer and without network: the packages of the lock, four images, and what is compiled into DuckDB, its two extensions, PyArrow, NumPy,
cryptography, PyYAML and the Rust packages. Grype 0.124.0 with the database of the same day and the KEV catalogue 2026.12.28; its four canaries were found first.
**This is not an evaluation by the contract:** no finding was classified there, and nothing is approved. The reports are kept apart from this repository.

| Findings (package and advisory) | Critical before | Critical now | KEV before | KEV now | Unknown severity now |
|---|---:|---:|---:|---:|---:|
| Python packages of the pipeline | 1 | 0 | 0 | 0 | 0 |
| Gateways' image | 2 | 2 | 0 | 0 | 0 |
| Dashboard's image | 14 | 2 | 0 | 0 | 0 |
| FHIR servers' image | 25 | 5 | 1 | 0 | 0 |
| Legacy database's image | 12 | 12 | 0 | 0 | 0 |
| Compiled into the packages and extensions | 4 | 3 | 1 | 1 | 0 |

What was left is 13 distinct critical ones, one of them KEV. By what they needed then ([what was found about each](#9-the-13-critical-findings-2026-12-28)):

| | Distinct | What is missing |
|---|---:|---|
| Corrected in the source that was compiled, but with the old version number (the KEV) | 1 | a record that the version is not affected, with that evidence |
| In a function that is not in the binary, by its symbols | 1 | a record that the component is absent |
| In programs of the base images that nothing here starts, or in a use that does not exist here | 6 | an individual decision for each, or an image without them |
| Without a corrected version, and not yet analysed | 4 | analysis, or the authors' correction. **Inconclusive: they block** |
| Corrected by the authors, but not yet in the extension | 1 | a new version of the extension, or a rebuild. **Inconclusive: it blocks** |

- **How it was corrected.** The dashboard moved to newer packages, and one that it never loads was removed. The FHIR servers run on an image of ours: HAPI's, by digest,
  with the embedded web server and two system libraries replaced, also by digest (`fhir/hapi/`). HAPI's own newer image was scanned too, and had more findings.
- **Coverage is by reading, not by the scanner alone.** One package had a library that neither the scanner nor the package's own SBOM names; it was found by listing the files. DuckDB's and PyArrow's
  libraries are known from their source at the release and from texts in the binaries, so their confidence is medium.
- **Airflow is outside.** Its image has 35 distinct critical findings and two KEV, nearly all in the base. It is an optional profile that neither the CI nor the campaign starts. The slim image of 3.4.1 has
  6 and none, but not the database provider that this project needs. Until that is solved it cannot be in the baseline.

### Airflow's image (2026-12-28)

It installed `requirements.txt` and resolved the rest by itself, which brought dbt's second parser, a native program without proof. It now installs `requirements.lock`, by digest and without
resolving anything. Checked in the built image, without network: its environment has the 65 packages of the lock and `pip`, and nothing else; no file of the parser is there; dbt reads the
project's 396 nodes. **Not checked:** that Airflow itself loads the DAGs. The three manual workflows that did the same now use the lock.
The image is not part of the campaign, but its files are outside the CI's light list, so by the gate's rule the change asks for a campaign of the new commit.

## 8. Programs of others without proof of their build

Of the 93 Python packages in the three lock files, 51 have a publication attestation on PyPI: it says which repository's workflow
published the file. **None has an attestation of its build.** No attestation was found for the HL7 validator, Synthea's JAR or DuckDB's
extensions, which DuckDB signs. The `python` and `postgres` images carry a build statement for each platform; HAPI's has attestation
manifests, without a readable build statement. Nothing of this was found to be wrong: it is what cannot be shown.

SBSCL, the one library in Synthea's source that comes as a file, is the file of its authors' release 1.5.0, by digest. That says where it comes from,
and not whether it has known defects: no scanner knows it by a coordinate. **In a whole
generation with this project's settings, none of its classes was loaded.**

| Alternative | What it gives | What it costs | Where it fits |
|---|---|---|---|
| 1. Keep blocking | nothing unproven is approved | no program without a build attestation can be in the approved baseline, which today is nearly all of them | the state now |
| 2. Rebuild it ourselves, twice, offline | who built it, and from what source | days for each, again for each version; a rebuild may differ from the official one, as Synthea's did | few, small, and with a lock of their own |
| 3. An official alternative with a build statement | proof by its authors | a change of program or version, with its own comparison | images, first of all; dbt's dependencies as they publish one |
| 4. A specific policy | a rule for this case: for example, an authenticated publication, a digest fixed after a review, no network and no credentials when it runs, and a date to review it | a risk that is accepted and written down, for each program | the rest, **only if the user approves it** |

**Alternative 4 was adopted on 2026-12-28**, with 2 for three packages. In detail, with levels and conditions: [the policy](provenance-policy-proposal.md).

**The recommendation then:** 3 where it exists, 2 only for what decides the data, and a proposal of 4 for the others. The additional simulation resources of Synthea need no policy while the **official JAR** stays the generator: the rebuild is
then only a comparison, and is not distributed.

## 9. The 13 critical findings (2026-12-28)

The images were made again and scanned with the same database and catalogue. The scanner still reports the 13, because it compares version numbers; nothing new
appeared. Each one was looked into on its own, with the authors' notice and the file that runs here. **These are findings of fact with evidence, ready for a decision. The decision in the
contract is the user's, and none was recorded.** Which is which, with the identifiers, is in the private evidence.

| State | Distinct | What | What shows it |
|---|---:|---|---|
| **Corrected** | 1 | PostgreSQL's image: a library of Debian without the correction | built here with the authors' correction. The library's own tests give the same with and without it, and its interface is Debian's |
| **Component absent** | 10 | four in the FHIR servers, whose classes were taken out; two in a module of Perl, taken out of PostgreSQL's image and never in the gateways' and the dashboard's; three in Go's library, in a program of PostgreSQL's image; one in the PostgreSQL extension | the files or functions are not there, by the list of the package, the symbols of the binary or an attempt to load them. A build of the FHIR image stops if anything else names a class taken out |
| **Version shown not to be affected** | 1 | the KEV: DuckDB's copy of a compression library, with the old version number | the source at the commit the published file names has the correction, **and the machine code of the installed file returns the error code that only the correction has**. DuckDB 1.5.6 does not |
| **Shown not to apply** | 1 | the PostgreSQL extension: a function of its cryptographic library | all eight calls in the binary were read. None is made in the way that the defect needs, and no address of the function is taken |
| **Inconclusive** | 0 | | |
| **Applies, and blocks** | 0 | | |

- **"Not used" was not taken as "not affected".** For the last one, what counts is that the calls that exist cannot reach the condition, and not that nobody was seen to make them.
- The user decides whether each piece of evidence is enough. Until then the contract blocks all 13.
- **The control engine of the campaign, DuckDB 1.5.6, does have the KEV.** It is not in the baseline: see [its isolation](phase-13-approval.md#isolation-of-the-control-engine).
- **High findings are many and were not reviewed one by one**: 90 in what is compiled into the packages and the extension (68 of them in the extension), and between 55 and 149 in each image, most of them Debian's. The contract asks for a decision or an exception for each, so this is work
  before an approval. Medium and low ones are only recorded.

## 10. The FHIR servers' image, and what stays outside (2026-12-28)

HAPI's image modified here is a candidate for the baseline, under the same rules as everything else.

| | |
|---|---|
| Recipe | `fhir/hapi/Dockerfile` and `replace_libraries.py`, tested offline |
| Base | `hapiproject/hapi:v8.12.0-2`, by digest. Its build statement names a run of the authors' repository, and is not signed |
| What changes | Tomcat's three libraries (10.1.63), two Debian libraries, and unused classes out of three of Spring's libraries. Nothing else in the package changes, and an unused agent is an empty file |
| Licences | HAPI, Tomcat and Spring: Apache-2.0. The Debian libraries: MIT, and libpng's own. The image says that it was modified |
| Inventory | the whole list that the scanner makes of the image, in two formats, kept with the private evidence |
| Limit | the image's own digest changes at each build, because the package manager writes times. What is compared is the files |

[`security/baseline.json`](../security/baseline.json) lists what is in the baseline and what is left out, and a test compares it with Compose, the lock files and the workflows.
**Airflow is out**: 35 distinct critical findings and two KEV in its base image, no provenance, and nobody has checked that it loads the DAGs. No workflow builds or starts it, no
service of the baseline depends on it, and it starts only by its own profile. Its code and its image recipe stay, and still build.

## 11. The images and packages of round 13 (2026-12-29)

One batch of corrections that change the content, made and tested here before another complete CI and the scale campaign.

| | Before | Now |
|---|---|---|
| PostgreSQL's image | the official one with changes, 665 MB | built from source on a base with only the C library, 50 MB. No package manager, Perl, OpenSSL, ICU or XML library |
| Gateway | the official Python image, 223 MB | the same base and an attested CPython, 100 MB |
| Dashboard | 1.05 GB | the same base, 650 MB |
| FHIR servers | HAPI's image, 1.81 GB | HAPI's package on an attested image of Java, 1.1 GB, without the test page, the page of the OpenAPI description and the server of tools |
| DuckDB | the published package, and two extensions downloaded | one package built here, with the extensions inside |

- **Existing volumes of PostgreSQL keep working.** The data, the order of 60,000 mixed strings and the replication slot are the same, and the earlier image reads the volume back. PostgreSQL warns that the C library's
  collation version changed (2.41 to 2.44); once per database, `REINDEX DATABASE name` and `ALTER DATABASE name REFRESH COLLATION VERSION` end the warning.
- **Java 27 is not a release with long support.** The Java base with a signed statement and without open high findings has it. The free images of that publisher have only the latest version, so the base must be renewed at least
  every six months. The publisher says that old digests stay available, without a formal guarantee, and it does not correct them. The alternative, Java 21 with long support, had 21 high findings on the day it was looked at (28 December).
- **PyArrow 27 is above the limit that Streamlit declares** (below 27). The dashboard's 43 series show the same as before with it.
- **The scanner knows less about the new base:** its publisher lists only what it corrected. So the base's libraries were compared also by their upstream versions, and that comparison is
  what the report of high findings counts.
- **The scanner does not open compiled JavaScript.** The dashboard's is compared by Streamlit's published list of versions, and the report counts it. The FHIR servers no longer serve any page of a browser.

## 12. The report, the scope and PyArrow (2026-12-29)

**The static report** (`make dq-report`) replaces the dashboard as the way results are shown. The dashboard stays, optional and experimental.

| Compared, on the 228 archived runs | Result |
|---|---|
| Series and scale benchmarks | 43 and 15, the same in both |
| Charts, and values behind them | 1,496 and 11,872: no difference |
| Headline numbers | no difference |
| Two generations of the page | the same bytes |
| What the page asks of the network | nothing: no script, and a policy in the page that forbids it |
| Size and time | 4.5 MB (0.4 MB compressed), about 1 s |

The CI makes it in each run, checks every value against gold and each chart of two series against what the dashboard draws, and keeps it in the artifact `reports`.

**The scope** is in [`security/baseline.json`](../security/baseline.json): baseline, optional, experimental and left out. What each check of the CI belongs to is in the [approval document](phase-13-approval.md#what-blocks-what).

**PyArrow, made by others.** The whole pipeline ran twice without network, on the same data, with the same code and packages: once with the published PyArrow 27.0.0, and once with the one that conda-forge builds from source, with its own compiler and its own libraries.

| | Result |
|---|---|
| Tables, before and after a batch of changes | 246: 137 equal row by row, 48 (the raw FHIR input) counted, and 61 that differ only in times and identifiers of a run |
| Identity decisions, and Splink's scores | equal |
| dbt's results | the same 402, 53 and 402 |
| Against the run of round 10, with other builds of DuckDB and PyArrow | the same: 185 and 61 |

- **Limit:** conda-forge had not built 27.0.0 yet. Its version is 26.0.1, so two things changed at once, the builder and the version. Equal results show that neither matters to this pipeline. They do not show that the published file is what its source gives.
- **Seen from inside each run:** only the local interface, no route to three outside addresses, no name resolved, no capability, no credential file, and nothing writable but its own output.
- **What it embeds is loaded.** One of the embedded libraries with open findings is also compiled into PyArrow's main library, which the pipeline loads. So an answer for them cannot say that the library is not there: only that nothing here opens a connection through it.

**The pipeline's Python** was the machine's: GitHub's build, for which no statement of origin is published, with an older expat than the images' and the system's OpenSSL. No level of the contract but P4 fits it, and P4 is never part of an approved
baseline. The workflows now bring the CPython of the project's images, by the same digest (`python_base/runner.sh`), whose build is attested. The whole pipeline gives the same tables with both.

**The token of GitHub and the computation are apart.** Two steps of the closing job loaded DuckDB and PyArrow with network and a read-only token. `make dq-fetch` now brings what they read, with Python's own library alone, and they run like the
others, without network or token. The steps that load PyArrow do not have Docker either, which could start a container with any network: none of them uses it.
The probe of the isolation runs in a process that has PyArrow loaded, in the same shell. **So does the scale benchmark now**, step by step ([how, and how it is tried](phase-13-approval.md#isolation-of-what-computes-in-both)).

**PyArrow 27.0.0 of two builders:** the published file and Arch Linux's signed package, on the same Python with everything else equal. Of 246 tables, counted before and after the changes, 137 are equal row by row and 61 differ only in times and
identifiers of the run. The other 48 (24 tables, twice) are the raw FHIR input, first only counted; then their 609,078 rows were compared by content, and they too differ only in the time and the identifier of the load. It shows the same results for this pipeline, and not that the published file was built from its source.

**The complete CI on `4b1d81e`** ([run 52629171391](https://github.com/matheusjo83/payer-data-readiness/actions/runs/52629171391), 33 minutes) **stopped at the job `inputs`**, so no functional job ran. A step still asked DuckDB to install its two extensions, which this project's
build has inside; it tried to download them where there is no way out. The step now checks that they are inside, and a test reads the CI's steps for it.

| Shown on GitHub before that | |
|---|---|
| The twelve packages | equal to the local ones. Ten, with DuckDB, were built in this run and again in the pull request's; two came from the cache of an earlier run, checked by digest |
| Installed files, in Python and in the images | every one is the file that was built |
| Images on the new bases | built, and started. Their own digests change at each build |
| Isolation of the containers | every rule holds |

**Tried here after the correction:** the slot drill, conformance, the lakehouse handed from one job to another (123 tables, the same after it is restored) and the scale benchmark's readings, all with the new images.
