# Phase 13: design of the next steps

Plans, except section 3. No run described in sections 1 and 2 has been made, and each needs its own approval
([backlog](backlog.md#phase-13--candidate-v3110-security-baseline)).

## 1. Rebuild of Synthea v4.0.0 (13.2, run E2)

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
(`CarePlan`, `AllergyIntolerance`) are first measured with the official JAR run twice. A difference
only in the form of the JSON is reported as such; one of content stops the work.
`scripts/compare_synthea.py` makes this comparison and has been checked on the existing dataset against
itself (611,144 records, about two seconds).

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
   The project's code calls `INSTALL`, which would look for them on the network: the run needs the local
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

Implemented on the branch, **not yet run on GitHub**. Before: one job, every step after the other; the
last run of `main` took 39 minutes, and the median of 14 runs was about 32.

| Job | What it does |
|---|---|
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
- **Actions are pinned by commit**, with the version in a comment, in the CI, the scale benchmark and the shared
  action; no checkout keeps the token. The other workflows follow when they change: touching
  them would start them.
- **No path filter on the triggers**, so the result is always reported.
- **Two slow parts were fixed:** the insertion of the history's metrics, one by one, which grew with
  the history (28 s to 0.1 s locally, for 27 thousand rows); and the audits of the two servers, now at the
  same time.

**Estimate, from the times of the steps in earlier runs:** 17 to 19 minutes for a complete run, 20 to 22 in
a slow one such as the last; 2 to 3 for documentation. The
validator loads the same packages, for about three minutes, in each of the three jobs that use it. The price is about 80% more machine time, on a
public repository where it is not charged. The first run on GitHub replaces these numbers.

The scan, the collection and the evaluation of the contract run once per frozen commit, not on every push.
