# Proposal: official programs without proof of their build

**Status: adopted by the user on 2026-12-28, P3 with its five conditions, and implemented** in the contract 3.0.0 (now 3.2.0)
([ADR 0013](adr/0013-security-contract.md#four-levels-of-provenance)). What came of it is in [round 11](#round-11-the-policy-in-force-2026-12-28). The rest is the
proposal as it was, with the counts of that day. **Adopting the policy approved no artifact.**

## The question

The contract accepts an artifact only with a signed attestation of its *build*. Of the 93 Python packages in the three lock files none has one, nor does the
HL7 validator, Synthea's JAR or DuckDB's extensions ([what was found](phase-13-plan.md#8-programs-of-others-without-proof-of-their-build)).
As it is, no baseline that uses them can be approved. The rule is right about what is shown; what is missing is a way to decide on what cannot be.

## Six questions, not one

| Question | Shown by | Not shown by |
|---|---|---|
| **Integrity:** is it the file that was reviewed? | its digest, checked where it is used | — |
| **Authenticity:** is it the file its authors give? | their signature, or the digest in a second official place | a digest that we computed |
| **Authenticated publication:** which identity published it? | a publication attestation of a trusted publisher (PyPI), or a signature | the name of the project's page |
| **Build provenance:** from which source, and how, was it made? | an attestation of the build; a rebuild with the same content; a file-by-file comparison with the source, if nothing is compiled | a publication attestation: it names the workflow that *uploaded* the file |
| **Contents:** which libraries are in it? | an SBOM checked against the file | the list of its declared dependencies |
| **Known defects:** does something in it have one that applies? | a scan that covers all the contents, and individual decisions | a scanner that does not recognise the file, or a library that was not loaded in a run |

One answer never stands in for another. What remains without an answer is the **residual risk**, and is written down.

## Proposed levels

The level describes what is shown. It does not approve anything.

| Level | What it needs | What remains |
|---|---|---|
| **P1, build shown** | the contract's rule today | the builder itself |
| **P2, source shown** | pure Python, scripts or data: every file of the package is equal to the one in the authors' source at a named revision, and what is generated is explained; or a rebuild of ours with equal content | the source itself |
| **P3, publisher shown** | an attestation or signature, verified in the evaluation, of an identity listed in `trust.json` | that the file was built from that source |
| **P4, only identified** | the digest, and one official place | who built it, and from what |

**P1 and P2** would satisfy the provenance rule. **P3** would do so only with *all* the conditions below. **P4 stays blocked**: it has to be replaced, rebuilt, or raised to
P2 or P3.

### Conditions for P3

For each artifact, by name, version, platform and digest. One record is one file, and there is no pattern, group or default.

1. The identity (issuer, repository, workflow or key) is in `trust.json`, by review, and is verified again in each evaluation.
2. The contents are inventoried, libraries compiled into it included. An unidentified one blocks, as now.
3. It runs without network, credentials or write access beyond its task, and the CI shows it on the runner.
4. Its results are compared with an independent reference: for an engine or a generator, table by table.
5. The record states why neither P1 nor P2 is possible, the residual risk, the person who accepts it and a date: 90 days, or the next version if earlier. **It is never renewed by itself:** when the date
   passes the artifact is blocked, and a new record needs a new evaluation and a new decision by a person.

### What each level would permit

"Run" is on a computer of the project or in the CI, without network. "Distribute" is to give the file to others, inside an image or a release; the
repository distributes none of these today, only their digests, and everybody downloads them from their authors.

| Level | Run in an authorized, isolated experiment | Be part of an approved baseline | Be distributed by the project |
|---|---|---|---|
| **P1** | yes | yes | yes, if its licence allows it |
| **P2** | yes | yes | yes, if its licence allows it |
| **P3** | yes | only with the five conditions, for as long as the record lasts | no: named by digest and place, and not copied |
| **P4** | yes, each one authorized | no | no |

### What does not change

- A **critical** vulnerability that applies blocks. An **unknown** one that is inconclusive blocks. One **known to be exploited** (KEV) blocks at any severity, as today.
- No level of provenance releases a finding, and no finding is released because the code was not loaded in a run. This includes SBSCL in Synthea's JAR: what was
  observed there is complementary evidence, and does not by itself show that a defect does not apply.
- An expired, generic or mismatched record does not count.

## What it would mean here

Counts from the public records read on 2026-12-28, by distinct package, version and file. *Possible* is what the evidence could support; no evaluation has been made.

| Artifacts | Today | Possible level | Work |
|---|---|---|---|
| 37 pure Python packages with a publication attestation | blocked | P3; P2 with the comparison below | the 51 identities reviewed once; verification automated |
| 14 packages with native code and a publication attestation (DuckDB, NumPy, cryptography…) | blocked | P3 | the same, and the inventory of what is compiled in |
| 34 pure Python packages without attestation (dbt-core, splink, sqlglot…) | blocked | P2 | one program: compare each file with the source at the version's tag. Some tags will be missing or differ, and stay P4 |
| 8 packages with native code and no attestation: cffi, pandas, protobuf, psycopg-binary, pyarrow, pydantic-core, PyYAML, watchdog | blocked, P4 | the hard part | see below |
| DuckDB's extensions | blocked | P3: DuckDB verifies its own signature when it loads them | the key's identity in `trust.json`; their contents |
| HL7 validator, official Synthea JAR | blocked, P4 | validator: validates and is not in the solution. Synthea: only authorized, isolated experiments | a decision on the role of each; no approval as the definitive generator |
| `python`, `postgres` images | blocked | P1, if the build statement is signed by an identity that can be verified | verification |
| HAPI image | blocked | P3 or P4: no readable build statement was found | ask upstream; or an image of ours from its public release |

### The eight with native code

| Alternative | Effort | Upkeep | Reproducible | Security |
|---|---|---|---|---|
| A later version that has an attestation | low | low | by digest | raises it to P3; look for it at each update |
| Do without it | low for `watchdog` (the dashboard's reload) and PyYAML's C part; psycopg can use the system's `libpq` | low | yes | the best: less to trust |
| Build it from the authors' source, offline, twice | cffi, PyYAML, watchdog: hours. psycopg, pydantic-core, protobuf: a day or so each. pandas: more. pyarrow: days | again for each version | to be shown for each | P2; we become the ones who must follow its fixes |
| Take a distribution's build (Debian, conda-forge) | medium: other versions, other compatibility | medium | by its own records | another publisher, with its own evidence |
| Keep it blocked | none | none | — | no baseline with it |

The effort is an estimate, not a measurement. The local rebuild of Synthea is the one case that was measured: it differed from the official file, and it is not to be distributed.

## With P3, without P3, and as today

By distinct package of the three lock files, 93 in all, with DuckDB 2.0.1 and PyArrow 26.0.1. **Could**, not does: no evaluation has been made, and each number is the most that
the evidence can give.

| | Today's rule | P1 and P2 only | P1, P2 and P3 |
|---|---|---|---|
| Pure Python (71) | 0 | up to 71, each compared file by file | up to 71; 37 of them without waiting for the comparison |
| Native code with a publication attestation (14, with DuckDB) | 0 | 0, but for a rebuild of ours | up to 14 |
| Native code without it (8, with PyArrow) | 0 | 0, but for a rebuild of ours | 0, but for a rebuild or another version |
| **Total** | **0** | **up to 71** | **up to 85** |
| DuckDB's two extensions | blocked | blocked | possible, with DuckDB's signature |
| An approved baseline | impossible | impossible without building DuckDB, its extensions, NumPy and 20 other packages | possible, once the eight are solved |

So taking P3 out does not make the baseline safer by itself: it makes it one that we build, with the upkeep that this means. Leaving it in accepts a known residual risk, by name and
for 90 days at the most: that the file of a verified publisher was not made from the source it names.

**The eight stay blocked in every alternative.** One has moved: the current `pandas` is published with an attestation, but the version pinned here is not, and the dashboard's
Streamlit asks for an older line. For the other seven the latest version has none either (2026-12-28).

| | Role | Level | What it means |
|---|---|---|---|
| Synthea, official JAR | makes the experimental input, only in isolation. It is not in the pipeline, and its output is checked by digest | P4 | does not run in the baseline and is not distributed. Its known defects stay recorded as its own: being outside does not release them |
| DuckDB 2.0.1 | the engine | P3 | with an independent reference: every table compared with 1.5.6 |
| DuckDB's extensions | the catalog and PostgreSQL | P3 | signature verified when loaded; the contents still have to be inventoried |

### Effect on the criteria for v3.11.0

| Criterion | Today's rule | P1 and P2 | P1, P2 and P3 |
|---|---|---|---|
| The contract evaluated, provenance by the rule that was adopted | cannot be met | only after building the native packages | can be met, once the eight are solved |
| The approval that names the result's digest | cannot be asked for | after that | after that |
| The other seven | no effect | a rebuild is another program: the comparison, the CI and the campaign again | no effect |

## Round 10: what was done about the eight, and a simulated evaluation (2026-12-28)

**A simulation, not an evaluation:** the rule in force is unchanged, nothing was approved, and `trust.json` is still empty. The three lock files now have 87 distinct
packages; the counts further up are of the 93 of before.

| Package | What was found | Now |
|---|---|---|
| watchdog | only the dashboard's reload of its own files used it | **removed**; the reload is off |
| psycopg-binary | psycopg has an implementation in Python that uses the system's `libpq` | **removed**; `libpq` is the runner's, the Airflow image's own, and the database image's for the gateways |
| protobuf | its authors publish the same version without native code | **replaced** by it. Its 41 written files are equal to the source; 13 are generated by the build |
| pandas | versions from 3.0 have a publication attestation; the dashboard's Streamlit did not accept them | **moved** to 3.1.2, with Streamlit 1.68.0. Pillow, which the dashboard never loads, was **removed** |
| pyarrow | the attestation is of the *release*, not of the build, with Apache's signature too: both were verified on this file | stays; P3 at most |
| cffi | rebuilt from the authors' source, offline, twice: equal byte for byte, and tokens are signed and verified with it | blocked until our file has a place |
| PyYAML | its native part is optional. Without it dbt reads the project the same, and no slower in one measurement | blocked until a file without that part has a place |
| pydantic-core | dbt needs it. Neither this version nor the latest has an attestation; it is Rust, with 103 libraries | blocked. A rebuild is the only way: about a day, an estimate |

| Level that the evidence could support | Packages |
|---|---|
| P2: every file equal to the authors' source at the version's tag, or a difference in a comment that was read | 53 |
| P2 after the files made by the build are explained | 12, of which 8 could be P3 without it |
| P3: publication or release shown, with the five conditions | 17 |
| P4: cffi, PyYAML, pydantic-core, and two without native code: daff, which is translated by a compiler, and pydeck, whose tag was not found | 5 |

The comparison was made with a local program that only reads the archives. It is not part of the contract yet.

## Round 11: the policy in force (2026-12-28)

The packages that had no proof:

| Package | Now | Level that the evidence supports |
|---|---|---|
| cffi | built here from the authors' source, without network. Equal byte for byte in several builds | P2 |
| PyYAML | the same, without its optional native part | P2 |
| pydantic-core | the same, with Rust and 88 libraries, all by digest. It took 2 minutes, not the day that was estimated. The compiled code is equal in two directories | P2 |
| daff | dbt loads it, so it stays. Its one file was made again from the source with the same compiler: equal, but for the three lines that the authors' own recipe adds | P2 |
| pydeck | only Streamlit's maps use it, and the dashboard has none. **Removed**: the dashboard shows the same | — |

For the 86 packages of the three lock files, by the contract's own program (`sources.py`) or by the record of who published them:

| Level that the evidence supports | Packages | Which |
|---|---:|---|
| P1 | 0 | no package has an attestation of its build |
| P2 | 67 | 48 with every file in the source; 16 with one to 13 files explained one by one; 3 built here |
| P3 | 19 | 14 with native code (DuckDB, PyArrow, pandas, NumPy, cryptography and others); 5 without, whose source was not found at a tag or has hundreds of generated files |
| P4 | 0 | — |

Among the 16: files with the version number that the packaging program writes, two comments, protobuf's definitions, made again from the source with the compiler of the
previous correction version and equal in meaning, and a table of time zones, made again from IANA's own archive with the same answers.

What is not a Python package:

| | Level that the evidence supports | Why |
|---|---|---|
| DuckDB's two extensions | P3 | the signature of DuckDB's own key was verified on the files. The contract has a check for it |
| Tomcat's three libraries, two of Debian, wal2json | P4 now, P3 possible | taken by digest from their official places. They have signatures of their authors or archives, and the contract does not check that kind yet |
| libxml2, in PostgreSQL's image | P2 | built here twice from Debian's source with one more correction: equal byte for byte |
| Base images: `postgres`, `python`, HAPI's | **P4** | each has a build statement, and nobody signed it. **This blocks an approved baseline** |

**In the evaluation, everything is still P4:** a level needs the identity in `trust.json`, which is empty until the user reviews them.

## Round 13: fewer that depend on P3 (2026-12-29)

P3 asks for runs without network, so what serves on the network cannot use it. The work of this round was to move packages and images to P1 and P2.

| Level that the evidence supports | Packages before | Packages now |
|---|---:|---:|
| P1 | 0 | 0 |
| P2 | 67 | 79 |
| P3 | 19 | 4 |
| P4 | 0 | 0 |

There are 83 now and were 86, because the environments share more versions. Nine more are built here, and the three others that moved equal their source, one of them with one file explained.

| What is not a Python package | Before | Now | Why |
|---|---|---|---|
| Base images | P4 | **P1 possible** | the C library's base and the Java base have a statement of their build, signed by the workflow that made them. The contract's own program verified it, for the image and for its x86-64 part, and refused another repository |
| CPython in the gateways and the dashboard | part of a P4 image | **P1 possible** | its builder attests the build. Verified by the same program |
| PostgreSQL and wal2json | P4 | **P2** | built here from their authors' source |
| DuckDB's two extensions | P3 | **P2** | inside the DuckDB built here |
| Tomcat's three libraries | P4 | **P2** | rebuilt without network, equal byte for byte |
| Two Debian libraries in the FHIR image | P4 | gone | the new base has its own |
| HAPI's own package | not counted apart | **P2 for its own part** | see [the rebuilds](../security/rebuilds/README.md#proofs-of-what-others-built) |
| The other libraries inside HAPI's package | not counted apart | **publisher only** | Maven Central has their authors' signatures and no proof of the build |

**What still depends on P3, and whether it can have it:**

| | Where | Can P3 apply? |
|---|---|---|
| PyArrow | the pipeline, without network | possibly: it is the only one. It needs the complete inventory, a recorded run without network and answers for its open findings |
| PyArrow, pandas, NumPy, Streamlit | the dashboard, which serves on the network | **no** |
| The libraries inside HAPI's package | the FHIR servers, which serve on the network | **no** |

**Ways to separate them, as they were put to the user.** What was chosen is [below](#round-14-what-the-baseline-needs-of-p3-2026-12-29):

1. **Dashboard:** the offline pipeline writes a static report with the same figures, and the page that serves it has no Python package. The dashboard would stay as an optional tool outside the baseline.
2. **FHIR servers:** build the libraries of HAPI's package from source (hundreds), keep the servers out of the baseline as `pending`, or run the published data through a smaller server of the project's own.
3. **PyArrow in the pipeline:** keep it with P3, or build it from source, which takes hours and dozens of libraries.

**In the evaluation, everything is still P4**, because `trust.json` is empty until the user reviews the identities.

## Round 14: what the baseline needs of P3 (2026-12-29)

The user chose to keep the FHIR servers and the dashboard apart, as experimental and waiting for approval, and to show the results in a static page. [`security/baseline.json`](../security/baseline.json) has the three parts.
This changes what the baseline is made of. It approves nothing, and takes nothing out of the inventory.

| Package with only its publisher's word | Pipeline | Dashboard | What it means |
|---|---|---|---|
| PyArrow | **needed**: Splink asks for it, and three programs of the project use it | needed | the only P3 of the baseline |
| pandas, NumPy, Streamlit | not in the lock, not installed, and imported by no program: a test looks | needed | they wait with the dashboard. In the pipeline's packages they are named only as optional extras |

The gateways have none. What P3 asks for PyArrow, and what there is:

| Condition | State |
|---|---|
| Identity of the publisher | the release's statement by GitHub and the project's own signature, both verified. **No identity is accepted until the user puts it in `trust.json`** |
| Complete inventory, with what is embedded | made, and scanned |
| A recorded run without network or credentials | the whole pipeline, seen from inside: no route, no name resolved, no credential, no capability, and only its output writable |
| An independent comparison | the same run with PyArrow built by others, from source, on another toolchain: [what it shows and what it does not](phase-13-plan.md#12-the-report-the-scope-and-pyarrow-2026-12-29) |
| Why not P1 or P2 | its publisher does not attest the build, and building it here takes dozens of libraries |
| A person who accepts it, for at most 90 days, and until the next version | **open** |

*Supported by the evidence* and *approved* are different things: in the contract's evaluation PyArrow is still P4.

## Recommendation

1. Adopt the levels, with P1 and P2 as enough and P3 under its conditions. A new version of the contract, with a negative control for each condition.
2. Write the file-by-file comparison for pure Python first: it covers 34 blocked packages and raises 37 others.
3. For the eight: look for a later attested version, remove what can be removed, and only then rebuild. `pyarrow` and `pandas` decide how long this takes.
4. The validator and the generator get a role that is not part of the solution, only if the user agrees; the policy is not relaxed to make them pass.

**Decision for the user:** adopt P1 to P4 as written, adopt them without P3, or keep the present rule.
