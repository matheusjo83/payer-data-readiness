# ADR 0013: A security contract for the baseline, independent of the cloud

- **Status:** accepted as the initial design (2026-12-24); revised on 2026-12-27 (contract 2.0.0) and on 2026-12-28 (contract 3.0.0: the four levels of provenance, adopted by the user), and on 2026-12-29 (contract 3.1.0: two more kinds of publisher's statement are read; no rule changed; and contract 3.2.0: a decision or an exception holds for one architecture and one context, and a condition that a decision rests on has to be enforced; stricter in every point), and on 2026-12-30 (contract 3.3.0: what ran is read from the launcher's record, a statement ends if the severity gets worse, and the worst severity known counts; stricter in every point; and contract 3.4.0: the content of each file is read again and compared with its inventory, and what each source was asked and answered is in the documents; stricter in every point); not in operation: it is not a CI gate yet
- **Date:** 2026-12-24
- **Decided by:** Matheus Julio de Oliveira (the policy and the scope); the design below was prepared by Claude Code
- **Implements:** item 13.3 of the [backlog](../backlog.md#phase-13--candidate-v3110-security-baseline), its first part
- **Code:** [`security/contract/`](../../security/contract/): `contract.schema.json`, `policy.py`, `collect.py`, `scan.py`, `sources.py`, `verify.py`, `versions.py`, `observe.py`, `marks.json`, `trust.json`, `fixtures/` and their tests

## Context

The project pins its direct dependencies and checks what the pipeline computes. It does not say
what a release contains (transitive, embedded and downloaded components), which vulnerabilities
were looked for and with which database, or why a finding was judged not to matter. A package
scanner alone does not answer this: it lists packages, not the libraries compiled into them, and an
artifact in which it recognizes nothing looks the same as one with no findings.

The same baseline is used in more than one cloud, so the rules must not depend on one provider.

## Decision

A set of JSON documents, one schema and one program. The documents describe facts; the program
applies the rules. Clouds share the schema, the rules and the test cases, not workflow code.

| Document | Content |
|---|---|
| `inventory` | each artifact: digest, origin, version, architecture, role; its CycloneDX SBOM, tied to the digest; its components (direct, transitive, embedded, static; distributed, installed or downloaded automatically), how each was identified, with what confidence, and whether the scanner covers it; the gaps |
| `content` | for each artifact, what was found in the file and to which component each thing belongs, or why to none; for one file, one inventory and one observation |
| `scans` | scanner, version and configuration; its database (version, date, source, digest, proof of the update); which SBOM it read; how many components it identified, and for which ones its database has data; the findings; for each other source of advisories, which components it was asked about, every answer, and what was set aside with its reason |
| `kev` | the snapshot of the catalog of known exploited vulnerabilities, with its digest |
| `provenance` | integrity, signature, attestation (and what it states: a build, a publication or a release), issuer, source revision and build process, each with its own state |
| `decisions` | one vulnerability, component, version, digest, architecture and context at a time: classification, evidence, author, expiry; the condition it rests on, if any; the version that ends it when a newer one is published |
| `exceptions` | the same, limited to named executions, with owner, approver and expiry; always ended by a newer version |
| `p3_approvals` | a person's approval of one file of level P3, for one architecture and one context, with an end |
| `executions` | how an artifact ran in each context: network, credentials, what it could write; and, for a decision with a condition, the image by its content, its architecture and its configuration |
| `publications` | the latest version published of each, and when that was looked up |
| `evidence` | what each statement rests on, its digest, and whether it was sanitized |
| `controls` | the negative controls executed with these rules, and their outcome |
| `result` | the consolidated result, for programs |
| `approval` | a person's approval of one result |

Apart from these, and never next to them, `trust.json` has the identities expected of each artifact:
by version and architecture, with the level each one is for. It is changed only by review, like the rules.

### Four levels of provenance

| Level | What is shown | How it is found out, in each evaluation | Can be in the baseline |
|---|---|---|---|
| **P1** | the build | `verify.py`: an attestation of the build, signed by the expected identity | yes |
| **P2** | the source | `sources.py`: every file is in the source archive at the expected digest, or is explained by path and digest; or the file is what this project's own recipe gives ([`security/rebuilds/`](../../security/rebuilds/)) | yes |
| **P3** | only the publisher | `verify.py`: an attestation of the publication or of the release, or the publisher's signature of the file | only with the five conditions |
| **P4** | nothing | — | no: only isolated experiments, each one authorized |

**The five conditions of P3**, all at once:

1. The identity expected in `trust.json` is verified in the evaluation.
2. The inventory is complete, with what is compiled in, and agrees with what the file says ([below](#an-inventory-is-compared-with-the-file)). The approval names its digest: another inventory needs another approval.
3. Every recorded run in that context had no network, no credentials and wrote only what its task needs, and there is at least one. A run with network does not count, and blocks.
4. Its results were compared with an independent reference: table by table, for what computes or generates data.
5. A person approved that file, saying why neither P1 nor P2 is possible and what risk remains. It lasts 90 days at the most, or until a newer version is published.

- **It is not renewed by itself.** The evidence has to be from the 30 days before the approval, so a new one needs new evidence.
- **It holds in one context.** `--context` names where the evaluation holds: a CI, an account of a cloud. Nothing passes from one to another, and the final approval names it too.
- **The publisher's statements that are read:** PyPI's attestation of a publication, GitHub's attestation of an immutable release in its two formats, DuckDB's signature
  of an extension, and an OpenPGP signature next to the file, by the one key in `trust.json`. All of them show who published, and never the build. A key that expired or was revoked, a weak
  digest, another file, repository, release or architecture are refused, each with its own test.
- **No level releases a finding.** A critical one that applies, a KEV, an unknown one or an incomplete inventory block at every level.
- **The program approves nothing.** The policy is in force; no artifact has been approved, and `trust.json` names nobody.

### Three separate steps

1. **Structure:** the documents follow the schema. Valid documents say nothing about security.
2. **Policy:** each artifact is found *eligible* or not, with the reasons.
3. **Approval:** a person approves one result. The program checks that the approval names that
   result's digest and only eligible artifacts. It never approves.

### Rules

| Case | Result |
|---|---|
| Known to be exploited, any severity | blocks. No exception. Released only by evidence that the affected code is absent, or that the version is not affected |
| Critical | blocks, unless an individual decision shows that the component is absent, the version is not affected or the vulnerability is not applicable |
| Unknown severity | blocks, with the same way out |
| High | blocks until reviewed: a decision, or an exception for a named execution |
| Medium, Low | recorded |
| "Reduced exposure", "accepted risk" | recorded; release nothing |
| Inventory incomplete, a component of unknown presence or version, or one nobody checked | blocks the artifact |
| The file was not read in the evaluation, has a name or a file that the inventory does not explain, or a component that nothing in it shows | blocks |
| An answer of a source of advisories that is neither a finding nor set aside with a reason | blocks |
| Scan missing, failed, of another SBOM, or that identified nothing | blocks: it is not zero findings |
| Scan, database, KEV snapshot or controls older than 24 hours | blocks |
| Provenance absent, inconclusive or invalid | blocks (P4) |
| Only the publisher is shown (P3) | blocks without the five conditions |
| Expired, generic, for more than 90 days, or for another digest, version, architecture or context | the decision or exception does not count |
| Critical or unknown, "not applicable", with no condition that is enforced | the decision does not count |
| An image known only by an index of several architectures | not a valid inventory |
| Missing or unreadable document, or an unexpected error | not eligible, non-zero exit code |

- **Severity, known exploitation and applicability are three fields.** One never stands in for another.
- **"Not loaded in a run" and "the scanner reported nothing" are accepted as evidence only next to
  other evidence.** Alone they release nothing.
- **A digest shows integrity, not who built the file.** With only a digest, provenance is *absent*.
- **What a document says of its own provenance is a statement.** If it is consistent, the state is
  *declared*, which blocks. *Verified* needs two things the documents cannot give: the expected identity,
  from `trust.json` (a file inside the evaluated directory is refused), and the attestation checked
  again during the evaluation (`verify.py`, with `gh attestation verify`), whose answer is read from the
  signed certificate. The result says apart whether the documents are *consistent as declared*.
- **The signature of the artifact and that of the attestation are two fields.** An artifact without a
  signature of its own can be verified by a signed attestation of its build. An absent or
  inconclusive signature of the attestation never passes, nor an inconclusive one of the artifact.
- **Distribution is not build.** A signature, or an attestation that a file was published or belongs
  to a release, shows who distributed it. Provenance is *verified* only with an attestation of the
  build, with its process and source revision, for P1. Taken for a build, a publication is *inconclusive*; as what it is, it can be P3.
- **Roles.** A `required` artifact blocks the baseline. A `candidate` (the dashboard, until 2026-12-29; it is now `pending`, with the FHIR servers) blocks it too,
  unless there is evidence that it is isolated and left out. A `pending` one is registered, is never
  eligible, and keeps `solution_eligible` false: the baseline can be eligible without the whole
  solution being so. An `experiment` is never eligible either, and blocks if it is not shown to be isolated. What is
  isolated and left out cannot be approved.
- **The controls run with every evaluation.** Each changes a clean synthetic case in one way and has
  to be refused for the stated reason. If one is not refused, or if the clean case is refused, no
  artifact is eligible. A record of controls found in the input is replaced.
- **No rule names a product, version or vulnerability.** An earlier release is refused, if it is, by
  what its inventory and findings show.

### A decision that rests on a condition

An affected code that is there and is not reached is released only by something that prevents it, not by a test in which it did not happen. Such a decision names:

- **the condition**, from a closed list. There is one: `no-new-threads`;
- **the configuration that enforces it**, by digest. The evaluation reads its content (`--configurations`) and decides by it: a name proves nothing. For
  `no-new-threads` it is a container's syscall profile that refuses everything but what it names, for x86-64 only, without `clone3`, and with `clone` only
  if one comparison excludes the thread flag;
- **the images it holds for**, by the digest of their content.

It counts only if *every* recorded use of the artifact in that context is by one of those images, on that architecture and with that configuration, and
each image has at least one. One more image that uses the artifact in the same context makes the decision count for none.

**What ran is read, not declared** (3.3.0). The launcher of a context writes each container it started, with what Docker says it applied, and the evaluation reads that record
(`--runs`). A condition has to hold in every container of every run that was read, and level P3 and an exception whose premise is isolation need every one of them closed.
Without a record, or with one of another launcher, older than 30 days, of a run that did not end, or that is not understood, none of these counts.

**A decision and an exception name the severity they were given for.** If it is worse later, they no longer count. And the severity of a finding is the worse of the scanner's own word and
that of the public database it relates to it: a distribution's lower one does not make the same code less severe in one image than in another.

### An inventory is compared with the file

(3.4.0) That an inventory is complete used to be a statement by whoever wrote it, and nothing in the evaluation compared it with the artifact. A list made from build files can leave
out what those files do not name. Now:

- **`observe.py` reads the artifact's own bytes** and never the inventory: metadata of packages, embedded SBOMs, lists of vendored packages, installed packages of an image, banners of
  JavaScript, properties of Java archives, paths of Rust libraries and, in machine code, texts that only one library leaves (`marks.json`). It also lists every file that has to be explained by
  other means: machine code, Java, JavaScript, archives and folders of vendored code or data.
- **The `content` document answers for each of them**, with components or with a reason, and evidence. `policy.py` makes the observation again, from the files given in `--artifacts`, and refuses a
  record for another file, inventory or observation; a name that is not in the inventory; another version; a file nobody explains; a component said to be absent that is there; and a
  component to which nothing in the file is tied.
- **What is known of a component has separate answers:** that it is there; its version; how sure that is; which sources were asked about it; whether they have data for it; and what they
  answered. A component listed in a scanner's report was not evaluated by it if the database has nothing about that product (`components_with_data`).
- **A copy without a version is identified by its content** (`copy`): the digest of its files in the source, and the nearest release, if one is known. It never takes the version of what contains
  it. No scanner can evaluate it, so another source has to have been asked, and a decision about it names that digest.
- **The identifier has to be the component's:** the package URL has its name and version. Asking about another name gives an empty answer that looks like a good one.

This does not show that an inventory is complete. A library without a mark, linked into a file that somebody explained without it, goes unseen.

### From reports to documents

`collect.py` turns Grype and Trivy reports, a KEV snapshot and advisories by library into
`inventory`, `scans` and `kev`, plus a coverage report. It is offline and reproducible, and decides
nothing.

- **Every file has a declared digest, and every report belongs to one artifact digest, architecture
  and SBOM.** A mismatch stops the collection. An architecture never uses the report of another.
- **Coverage is worked out, not declared, and has stages.** *Identified*: the scanner lists the
  component with its version. *Queried*: its database has data for that kind of package. *Evaluated*: the
  scan ended well. A scanner that lists only its matches leaves it *inconclusive*. For a library the
  scanner does not recognise, advisories that name it are compared with its version, if their source is
  declared complete for it. A component found only by its CPE needs another check too. Every report
  that is not complete says why; an empty inventory is never complete.
- **How the evaluation is known is reported apart.** No scanner lists the packages it compared with its
  data. So a component without findings is evaluated by *inference*: the scanner has data for that kind of
  package, its list has the component, the run ended well. It is *shown* only by a finding of its own,
  or by a complete answer about the library from a source of advisories. `coverage.json` gives this
  for each component, with what the report leaves open. An inferred evaluation still counts for the
  policy: no scanner offers more.
- **The database has to have the source for that kind of package**, if the report lists its sources, as
  Grype's does. A source that is missing, or a distribution not known here, is inconclusive.
- **Two copies of one library need two entries.** An entry that gives the place or the SBOM reference
  covers that copy. Entries that do not are enough only if there are as many as copies. Otherwise the
  copies are inconclusive, and block.
- **A package of a Linux distribution counts as queried only if it names the distribution and its source
  package.** Without them the scanner finds nothing and does not fail.
- **Two components with the same name are not the same component.** Ecosystem, namespace, version, SBOM
  entry and place tell them apart. If several still fit a finding, all of them get it, and the
  report says so.
- **Versions are compared by the rules of their own ecosystem** (`versions.py`): Python packages, dotted
  numbers, and OpenSSL's letters. Anything else is inconclusive, and counts as affected.
- **Comparing CVE numbers with the KEV catalog covers only what was found.** It says nothing about
  a library nobody identified, so that library blocks by itself.
- A severity that is not recognised is unknown.
- A local path or a credential in the documents stops the collection. So does a report with findings
  suppressed by the scanner's own settings: decisions are taken in the contract, with evidence.

### Running the scanner

`scan.py` runs Grype on the SBOMs of the inventory, never on the artifacts, without network, with an
empty environment and a read-only view of what it needs. Before that, it scans four components with known
findings, one for each way of looking (Python, Java, a distribution package, CPE). If one of them finds
nothing, there is no scan. In the pilot this caught a way of looking that found nothing.

### Tests of the tests

`mutation_check.py` plants the defects of `fixtures/mutations.json`, one at a time, in a copy and runs
the tests there. It reports the gross rate, and an adjusted one only for survivors whose
equivalence is explained in that file. A program that does not load is not a detection.

## Alternatives

- **The scanner's exit code as the gate.** Simple, and blind to what the scanner does not identify.
- **A policy engine (OPA/Rego) or VEX documents.** VEX covers the decisions but not coverage,
  freshness or provenance; an engine adds a tool to install and secure for rules that fit in one
  file. The decisions can be exported as VEX later.
- **Rules inside each cloud's workflow.** They would diverge, and could not be tested offline.

## Consequences

- An artifact with one unread embedded library is not eligible. That is intended, and it means that
  inventory work comes before scanning.
- Official packages without a signature or attestation are not eligible, unless they equal their source or this
  project builds them.
- `jsonschema` is needed; it already comes with dbt.

## Limits

- A component that nothing in the file names, and that whoever explained the file did not know of, is not noticed. The marks find the libraries that are in the list, and no others. Which file of an image is of which artifact was assigned by hand.
- The verifier's answer is as good as the program and the trusted keys it uses, which the evaluation
  does not check. The scanner's digest is checked against the one given by whoever runs it.
- The time of the KEV snapshot and what the evidence says are stated by the documents. Evidence has a
  digest, but the file behind it is not opened.
- Who approved is a name, not an authenticated identity.
- `publications` is a statement with evidence: the program does not look for new versions.
- The record of a run is as good as the machine that wrote it: it is not signed, and whoever can write it can invent it. A use outside the launcher is not noticed, and is not in the context either.
- GitHub signs the statement of every release with the same certificate. The repository is taken from the signed text, not from the certificate.
- A program that serves on the network cannot meet the conditions of P3. It needs P1 or P2, or it stays out.
- Versions of Maven, RPM and Debian packages are not ordered here: for those, only the scanner
  decides, and advisories by library stay inconclusive.
- One real artifact has been read, for two architectures, as a pilot. No release of the project has been
  evaluated, `trust.json` names no identity yet (a test says so: an identity changes that test too), and the evaluation is not a CI gate.
