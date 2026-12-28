# Synthea v4.0.0, rebuilt with updated libraries

**Unofficial, for local use in this project. Not published, not used by the pipeline, not approved by the
security contract.** The result is `pdr-synthea-4.0.0-rebuild.1.jar`. Its manifest and the version text in
the generated records say what it is.

```bash
R=spikes/synthea/rebuild/rebuild.sh; WORK=$HOME/synthea-rebuild
$R prepare $WORK      # with network, through a proxy that lets three hosts through; about 2 minutes
$R build $WORK a & $R build $WORK b & wait      # without network; about 1 minute
cmp $WORK/build-{a,b}/*.jar
$R test $WORK         # upstream's suite, without network; about 9 minutes and 8 GB
```

## Inputs

| | |
|---|---|
| Source | tag `v4.0.0`, commit `0185c09ea9d10a822c6f5f3ef9bdcbcbe960c813`, tree `3560f3c0…`; the commit is not signed |
| Patch | `synthea-4.0.0.patch`, and three copies of a test file that the source already has for US Core 4 |
| JDK | Temurin 17.0.21.1+2, by digest; its signature was verified when this was written |
| Gradle | 9.2.1, by the digest Gradle publishes. The wrapper is not run; its JAR has the published digest |
| Dependencies | `gradle.lockfile` (versions) and `verification-metadata.xml` (SHA-256 of every file, POMs too) |

## The patch

Read line by line, not taken as it was. From upstream's open
[pull request 1712](https://github.com/synthetichealth/synthea/pull/1712) (commit `869182a0`): HAPI FHIR 8.12.1,
SnakeYAML 2.7, XStream, BeanUtils, JSON Smart, the source changes they need, and the changes of its
tests. One conflict with the tag was solved by hand. Two of those test changes accept more than before: a
message about Blue Button extensions in STU3, and a concept with one valid code out of several.

Ours: FreeMarker 2.3.35, commons-text 1.10.0, json-path 2.9.0, Guava 33.7.2, Jackson 2.22.4, Log4j 2.25.6,
OGNL 3.4.13, OpenTelemetry 1.67.0; one version of OkHttp (5.3.2) where the proposal leaves two in
one JAR; no snapshot repository; no time, machine or `git describe` in the result.

## Result (2026-12-27)

| | |
|---|---|
| Two builds at the same time, each in its own new directory | equal: `1a5b94aeb8555dfadc47841d934cbccf47beb40c1d215023e5c368dec9654ed1` |
| Upstream's suite | 628 tests, none failed, 6 skipped by upstream |
| Project classes also in the official JAR | 380 of 386 with the same bytes; the other 6 are those the patch changes |
| Components | 170: 40 direct, 129 transitive, 1 file (SBSCL). A scanner sees 135 of them in the JAR |
| Scan | done locally. SBSCL has no coordinate that a scanner can look up |

A scan without findings is not an approval: most evaluations are inferred ([ADR 0013](../../../docs/adr/0013-security-contract.md)).

## What it is not

- **Not a replacement of the official JAR: it generates other data.** The official distribution has additional
  simulation resources that the public source does not have ([plan](../../../docs/phase-13-plan.md#e2a-the-rebuild-from-the-public-source-2026-12-27)).
- **The second rebuild has them, and is only for local comparison.** `rebuild.sh resources` takes them from the
  official JAR, checked by digest, and `REVISION=2` builds `pdr-synthea-4.0.0-rebuild.2.jar`: the first rebuild plus
  those files, and nothing else. Neither it nor the resources are published. Who wrote them and under which terms was
  not established.
  Two builds were equal: `1f9aae13bdb5185bf826906806d85084f3eba11280e2d0aeb6bb16053783059f`.
- **One upstream test fails in the second rebuild:** `BB2RIFExporterTest.testBB2Export`, 1 of 628. That exporter draws a
  code from a table under `export/` that the public source does not have either, and with other simulated people it reaches it.
  This project does not use that format (RIF). The test is left as it is, and failing: [cause and effect](../../../docs/phase-13-plan.md#the-exporter-that-fails-in-the-rebuild).
- **Its provenance is that of a build of ours**, on one machine, without attestation. The source commit is not
  signed; the dependencies have the digests seen on the first download, not verified signatures.

## Licences

Synthea is Apache 2.0: the licence and the notice stay in the JAR, and the patch states the changes. For
local use nothing else is needed. Distribution would need more: the terms of the LGPL libraries
(SBSCL, JSBML, JFreeChart, BioJava) in a single JAR, of those under CDDL, MPL and EPL, of jakarta-regexp, whose POM
states none, and of the terminologies in the modules (SNOMED CT, LOINC, RxNorm).
