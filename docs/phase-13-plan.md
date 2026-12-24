# Phase 13: design of the next steps

Plans only. Nothing here has run, and each step needs its own approval
([backlog](backlog.md#phase-13--candidate-v3110-security-baseline)).

## 1. Rebuild of Synthea v4.0.0 (13.2, run E2)

### What the source and the official file show

- The tag `v4.0.0` is commit `0185c09ea9d10a822c6f5f3ef9bdcbcbe960c813`. The official JAR says, in its
  manifest, that it was built from the commit before (`v3.4.0-18-ga07a65555`), on a developer's
  machine. The two commits differ in one line, the version in `build.gradle`. So the code is the same,
  but the JAR has no attestation, and a rebuild from the tag cannot equal it byte by byte.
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
not needed for FHIR R4. Neither is merged: the changes are read and applied as a patch of ours, kept in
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

**Order for the engine. Each step stops the next.**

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

## 3. The new tests in CI

Proposal, to be made when the branch is reviewed. No new workflow.

- **In the existing job, next to the FHIR reference fixtures**, before any service starts:
  `sql-lambda-test`, `synthea-timezone-test` and `security-contract-test`. Together they take about
  8 seconds on the development machine. They have no network or data, so they can also run first and fail early.
- **By impact:** `security-contract-mutations` (about 50 seconds with 18 processes, longer on a CI
  machine) only when `security/contract/` changes.
- **Once per frozen commit:** the scan, the collection and the evaluation. Not on every push.
- `make synthea` in CI starts from a clean checkout, so the new protection does not affect it. A
  self-hosted machine that kept `data/` would be refused, which is intended.
