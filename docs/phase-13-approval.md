# Phase 13: what is left, in what order, and what decides

**Prepared, not executed.** Nothing here has been started, and each step has its own approval.

## What blocks what

The *computational baseline* is the data pipeline on one set of versions, up to the FHIR resources in gold, their reference contract and the static report ([`security/baseline.json`](../security/baseline.json)).
The FHIR servers (HAPI) and the dashboard are **experimental, waiting for a security approval**; the project's own gateways are optional, held to the same rules, and need those servers. Airflow is left out.

**Being experimental takes no check away.** The complete CI still has to be green with these, and a failure in one stops the candidate:

| Checked in the CI | Part of | What it shows of the baseline |
|---|---|---|
| CDC, dbt and its tests, SQL on FHIR, terminology, the reference contract, the HL7 validation of samples from gold, traceability, the history and the report | baseline | itself |
| Publication, API, security, prior authorization and Payer-to-Payer checks, and the reference audit of what the servers give back | experimental servers, through the optional gateways | that gold's resources work in a real server: interoperability is still tested, with a server that is not approved |
| The dashboard against gold and against the report | experimental | that the page that replaced it shows the same |

| Pending | Blocks the baseline | Why |
|---|---|---|
| A complete CI with every functional job and the check of the codes green | **yes** | it is the joint validation |
| The scale campaign at 1x, 10x and 30x, on the candidate | **yes** | the release rule asks for it, and memory and time change with the engine |
| Which generator and which engine the baseline has | **yes** | everything after it is measured on them |
| ~~The rule for programs without proof of their build~~ ([adopted](provenance-policy-proposal.md)) | no longer | contract 3.0.0 has it |
| The identities of what is trusted, and the approval of what stays at level P3: PyArrow in the pipeline, the only one that can have it | **yes** | the policy asks for a person's decision on each |
| ~~The three base images, whose build statement nobody signed~~ | no longer | replaced by two whose build is attested |
| The libraries inside HAPI's package, and four packages of the dashboard: only their publishers vouch for them, and they serve on the network | no longer: they are apart, as experimental. **They stop the approval of those services, and of the solution as a whole** | P3 does not cover them ([what was chosen](provenance-policy-proposal.md#round-14-what-the-baseline-needs-of-p3-2026-12-29)) |
| Inventory, scan and individual decisions of the baseline, with that rule | **yes** | the contract has only been run on a pilot |
| Protection of `main` | no: it blocks the *merge* | it changes who can merge, and not what is computed |
| CI under 20 minutes | no | an improvement |
| A terminology server of our own | no | the restricted proxy does the job; it would only remove the dependency |
| dbt's native parser; the RIF exporter of the rebuild | no | not used |
| The findings of the FHIR servers | no, while they are apart: they stop the approval of those servers | nothing in the pipeline needs them |
| ARM64 | no | only a cloud that uses it needs it |
| S3 and a lost answer to a `COMMIT` there | no for this repository; **yes for a lakehouse on S3** | see the last section |

## Order

1. *Done:* the engine, the generator and the provenance rule are decided, and pinned.
2. Freeze the candidate: `phase-13-integration` at one SHA. After this, only files on the CI's light list may change.
3. A complete CI by hand on that SHA. Only `campaign` and `pipeline` may be red.
4. The scale campaign on the same SHA, once.
5. A complete CI again: all green, `campaign` included.
6. The contract on the same SHA: inventory, scan, KEV snapshot less than 24 hours old, provenance and controls. A person approves the result's digest.
7. Protection of `main`, then the merges, then the release.

A change in anything the pipeline reads goes back to step 2.

## The scale campaign

- Start `scale.yml` by hand on the candidate's branch with `scales: 1 10 30`, a `stage` name, the `ndc_sha256` that both campaigns use, and **every other input at its default**: another seed, set of names or
  pipeline ref is refused by the gate.
- Before: the SHA of the branch is the candidate's, and no other run of that ref is going, because a second one cancels the first.
- Each factor has a job of its own with a limit of 6 hours. 30x takes hours, and it is the one that can run out of memory. A factor that fails is investigated; the
  campaign counts only if all of its jobs passed in one run.
- Artifacts expire. The package `scale-evidence` is downloaded the same day and checked with `make evidence-verify` and `scripts/campaign_gate.py DIR SHA`.
- Every run enters the quality history, which only grows, the control's too. There should be no trial runs.

### The control and the candidate

| | Candidate | Control |
|---|---|---|
| Commit | the frozen SHA | the same |
| Inputs of `scale.yml` | `scales: 1 10 30`, `stage: candidate`, `ndc_sha256` | the same, with `stage: control` and `control: true` |
| Difference | none | DuckDB 1.5.6, and the extensions that belong to it, in place of 2.0.1 (`scripts/scale_control.lock`) |
| Counts for the gate | yes | no: it refuses another version than the lock's |

- **Equal by construction:** the code, dbt's rules, the seeds, the canonical Synthea files, UTC, the change batch and the limits (70% of the memory for DuckDB, on
  `ubuntu-24.04` with 4 processors). Each package records them, and both have to show the same `dataset.fingerprint` and `rules_version` at each factor.
- **The runner's processor is not ours to choose.** With one engine and one code, the full build at 30x took from 206 to 307 s in three campaigns, on three models.
- **The history is not a control.** One of the 24 Synthea files of the campaigns of v3.10.0 differs from the canonical one. They give durations, not results.
- The two runs are of the same branch, so one starts **after the other ends**: a second one cancels the first. The control goes first: if it does not end, the harness is
  wrong, and the candidate has not been spent.

- **Tried here at 1x** (2026-12-28), in the sandbox, with the candidate's code and packages and only the engine changed. Both ran whole, before and after a change batch: 238 of 246 tables
  are equal, and dbt's 402 results the same. The other 8 differ in Splink's scores, by 2e-14 at the most, and in no decision. So the control is feasible, and shows what to expect.

| | Each campaign | Both |
|---|---:|---:|
| Jobs | 3 factors and 2 short ones | 10 |
| Machine time, as the last one | 43 min (1x 10, 10x 13, 30x 18 and the package) | about 90 min |
| Whole run | about 20 min | about 40 min |
| If a comparison of time has to be repeated | | 90 min more, once |

| Risk | What is known | What is done |
|---|---|---|
| Memory at 30x | peak of 9.0 to 9.9 GB with 1.5.6, on 16 GB. 2.0.1 has more threads for files | the limit of DuckDB stays; the lowest free memory is recorded |
| Disk | 2 GB of Parquet and 1 GB of database at 30x; the runner has 14 GB or more | recorded at each step |
| The code systems change by the day | the NDC directory, of which the FDA keeps no old copy | both runs name the same digest (`ndc_sha256`): with another directory the run stops before it measures. The file stays with the run for 90 days |
| A download fails | everything is fetched before the first step, and nothing after | the job fails before it measures; it is run again whole, and never in part |

**Stop, and do not repeat without a cause found:** a job that ends for lack of memory or passes 60 minutes; free memory under 1 GB; a failure other than the two known quality
gates at 10x and 30x; a fingerprint or rules that differ between the two.

**Accepted** when, at each factor:

1. every job passed in one run, `make evidence-verify` holds, and `scripts/campaign_gate.py DIR SHA` accepts the candidate and refuses the control;
2. data, rules and row counts are the same in both, the current state equals PostgreSQL's, and what is compared is within the [tolerances](#tolerances);
3. the same quality gates pass and fail in both;
4. the peak memory of the full build is at most 12 GB, and at most 25% above the control's;
5. the full build takes at most 1.5 times the control's. Between 1.2 and 1.5 it is reported; above 1.5 both are repeated once, and the medians decide.

### Tolerances

| What | Accepted difference | Why |
|---|---|---|
| Counts, money, dates, codes, text, states | **none** | they are integers, decimals and text: the engine has no reason to differ |
| Identity decisions: links, clusters, review pairs, duplicates | **none, one by one** | they are what the scores are for. Compared as sets of pairs, not as totals |
| dbt's results, gates included | **none** | the same 402 at 1x |
| Splink's probabilities, weights and the parameters it estimates | **1e-9**, absolute, or relative above 1 | they are sums of doubles whose order depends on threads. A sum of *n* terms differs by up to about *n* × 2.2e-16: some millions of pairs at 30x give 1e-9. At 1x the greatest was 2e-14 |
| Distance from a score to a threshold of a decision | must be **more than 1e-9** | otherwise the tolerance could hide a decision that changed. A closer one is listed and read |
| Times of loading, run identifiers, positions in the log | not compared | they are of the run and not of the data |

**Also asked by the user (2026-12-29):** no change in any identity decision and none in the pairs selected, one by one; the greatest numerical difference is recorded for each column
and factor, also when it is within the tolerance; and the report says why 1e-9 is accepted when the greatest difference at 1x was 2e-14: the limit is what the number of terms at 30x allows, not what is
expected. A difference above 1e-12 is explained in the report even if it is accepted.

A difference above a tolerance is not accepted by widening it. Its cause is found, or the campaign is not accepted.

**The number shown in the review queue: a rule set on 2026-12-30, before the campaigns of the new candidate ran.** The user accepts a difference of at most 0.0001 in `identity_review_queue.match_probability`, and in no other column, if all of this is shown, occurrence by occurrence:

- the cause is the double rounding already explained [below](#result-of-the-two-campaigns-2026-12-29), from 6 to 4 decimals, and the scores behind it are within 1e-9;
- no pair, decision or reason differs, no threshold is crossed, and precision and recall are equal;
- no later calculation decides anything with the rounded number;
- each occurrence is listed, and no other kind of difference comes with it.

It is a rule for a number that is shown. The limit for the scores stays 1e-9, the gate and the results of the earlier campaigns are not changed, and it does not pass to AWS, GCP or Azure. Any other difference goes to the user.

### Limits

| | Limit | Then |
|---|---|---|
| Peak memory of the full build | 12 GB of the runner's 16, and 25% above the control | not accepted |
| Free memory | 1 GB | stop |
| One factor, whole job | 60 minutes (the last one took 18 at 30x) | stop |
| Full build against the control | 1.2 times: reported. 1.5 times: both repeated once, and the medians decide | above 1.5 after that: not accepted |
| Repetitions | one, and only for time | a third needs the user |

### Isolation of what computes, in both

Until round 16 the campaign computed with network, and downloaded the code systems in a timed step. An approval of PyArrow at level P3 asks for a process without network, so it could not cover the campaign. Now:

- **Preparation, with network:** the code systems once for the three factors, and from the cache of the week for the second campaign; packages, images, generator and extensions, all by digest or by the rules of the NDC directory.
- **Then every step of the benchmark, timed or not, runs in `scripts/ci_offline.sh`:** no network but the databases', no Docker, no sudo, no credential, limits of memory and processes, and it writes only in `data/` and in dbt's output, not in the inputs.
- **It is tried in the job itself, before the first step**, by a process with PyArrow loaded. If it does not hold, nothing runs. What it said is in the evidence, and the gate refuses a campaign without it (`limits.isolation`).
- `scripts/scale_benchmark.py` stays outside, because it starts containers and steps. It loads neither DuckDB nor PyArrow, and fails if it finds them loaded. Names can still be looked up through the runner's resolver, as in the CI.
- Time and memory are taken inside, without what the isolation takes to be made. Processor time is measured too.

**What is compared is in the evidence:** at the end, fingerprints of every table, and the tables of the identity decisions whole. `scripts/scale_tables.py compare` puts two runs side by side.

Tried here at 1x with both engines (2026-12-29), whole and isolated: no decision differs, and the greatest difference of a score is 1.1e-14.

### Result of the two campaigns (2026-12-29)

On `fc6d6302bb73bbcdeaa1c2f5057b9533cb4c9411`: control [52646539372](https://github.com/matheusjo83/payer-data-readiness/actions/runs/52646539372) and candidate
[52650684275](https://github.com/matheusjo83/payer-data-readiness/actions/runs/52650684275), whole and isolated at 1x, 10x and 30x. The gate refuses the control and accepts the candidate.

**By the criteria as they were written before, the comparison did not pass.** One column is above 1e-9: the probability shown in `gold.identity_review_queue`, in one row of 2,681 at 10x and six of 19,087 at 30x.
Everything else is within the criteria: no identity decision, pair, status, reason, precision or recall differs, nor any of dbt's results. The scores behind differ by 9.3e-14 at the most.

**Cause, reproduced on both engines:** the probability is rounded to 6 decimals in `pbm_duplicate_pairs` and then to 4 in the queue. The first rounding makes exact decimal ties, and the two versions of `round()` settle a tie of a `DOUBLE` differently.

| Factor | Pair | Shown, 1.5.6 | Shown, 2.0.1 | At 6 decimals, both | Score, 1.5.6 | Score, 2.0.1 |
|---|---|---:|---:|---:|---:|---:|
| 10x | `RX000012456`, `RX000033154` | 0.8603 | 0.8602 | 0.86025 | 0.8602499918147134 | 0.8602499918147226 |
| 30x | `RX000001956`, `RX000060521` | 0.9893 | 0.9892 | 0.98925 | 0.9892504125010749 | 0.9892504125010751 |
| 30x | `RX000008988`, `RX000045937` | 0.9893 | 0.9892 | 0.98925 | 0.9892504125010749 | 0.9892504125010751 |
| 30x | `RX000021287`, `RX000025380` | 0.9893 | 0.9892 | 0.98925 | 0.9892504125010749 | 0.9892504125010751 |
| 30x | `RX000025938`, `RX000099443` | 0.9995 | 0.9994 | 0.99945 | 0.9994496118073972 | 0.9994496118073972 |
| 30x | `RX000040098`, `RX000058108` | 0.9893 | 0.9892 | 0.98925 | 0.9892504125010749 | 0.9892504125010751 |
| 30x | `RX000091334`, `RX000101370` | 0.6758 | 0.6757 | 0.67575 | 0.6757502312920084 | 0.6757502312920084 |

**Accepted by the user on 2026-12-29 as one specific deviation, found after the experiment ran:**

- it is these seven occurrences, on this commit, and nothing else: it is no tolerance, and another difference of the same kind needs its own decision;
- the result by the original criterion stays *not passed*, and the criteria are not changed: the limit for the scores is still 1e-9;
- no program of the project decides anything with the number that is shown;
- it does not pass to AWS, GCP or Azure.

The double rounding goes to the [backlog](backlog.md#found-along-the-way). The model was not changed.

**The times do not compare the engines:** the two campaigns had different processors, and the step that makes the data, which does not use DuckDB, was also about 25% faster in the second one at 10x and 30x.

### Result of the two campaigns of the new candidate (2026-12-30)

**Of a candidate that was replaced.** Later on the same day `8c081ab` was found to have old browser libraries inside two packages, and is not to be released. What follows stays as the record of its runs. It is no evidence of the candidate after it, which needs its own.

On `8c081aba5894241b25cbaef0af970f28a9e61e52`: control [52747467254](https://github.com/matheusjo83/payer-data-readiness/actions/runs/52747467254) and candidate
[52751918331](https://github.com/matheusjo83/payer-data-readiness/actions/runs/52751918331), whole and isolated, with the same NDC directory. The gate refuses the control and accepts the candidate. **Within the criteria.**

| Control → candidate | 1x | 10x | 30x |
|---|---:|---:|---:|
| Full build (s) | 32 → 28 | 138 → 111 | 348 → 373 |
| Against the control, first and second build | 0.88, 0.92 | 0.80, 0.81 | 1.07, 1.10 |
| Peak memory of the build (MB) | 3,082 → 2,922 | 5,648 → 6,204 | 9,982 → 10,672 |

- Rows, candidate pairs, decisions, reasons, dbt's 402 results, precision and recall are equal at each factor. The greatest difference of a score is 9.3e-14.
- The seven roundings of the table above came back, and no other. Each one was checked against the [rule set before the campaigns](#tolerances), by a program written before them.
- The same quality gates fail in both: linkage at 10x, linkage and deduplication at 30x.
- **One setting was not the same number:** the limit of DuckDB is 70% of the machine's memory. The control's 1x got a machine of 15.3 GB, and the others have 15.6, so it was 10,991 MB and not 11,188. The peak there was 3,082 MB. The comparing program asked for the same number and said *not accepted* for it;
  the criteria ask for the same share, and that is what was applied. The program's answer is kept.
- The processors were different at every factor. At 30x the candidate was 7% slower here and 15% faster in the campaign before: the times do not say which engine is faster.

**Accepted by the user on 2026-12-30, after the runs:** the memory limit of the control's 1x. The written rule is 70% of the machine's memory, and both numbers are that: 10,991 of 15,701 MB, and 11,188 of 15,983 MB. The peaks, about 3,000 MB, are far from both. The comparing
script asked for equal numbers, which the rule does not, and its answer (*not accepted*, for that line) stays in the evidence as it was. The seven roundings in the review queue are accepted by the rule set before the runs.

### What the CI and the campaigns show

They are experimental validation: that the candidate computes what it should, at three sizes. **They are not a security approval, and not a level P3 one.** What each question has as an answer, for the campaigns on `fc6d630`:

| Question | Answer |
|---|---|
| Valid for the gate? | yes, for that commit and those with only light files after it. The gate says which files changed, and not that the experiment represents something else |
| Were the results right? | yes, but for the seven accepted roundings. The programs of the pipeline did not change since |
| Do they have the local context's isolation? | no. The steps had no internet and were tried against it, but reached Docker's networks; Python used the runner's system libraries, and the databases did not have the thread restriction |
| Do time and memory represent the local context? | no. They had four threads. The local context has one, and its `dbt build` takes about two and a half times as long at 1x |
| Do they pass to another context, or to a cloud? | no |

A new candidate needs its own CI and campaigns: that the results are expected to be the same does not replace them.

**What the isolation is, in the contract's words.** The steps of the CI and of the campaign have no internet, but they reach Docker's networks, where the databases are. The contract calls that `named-services`, and level P3 asks for `none`.
So they validate the candidate, and are not a context in which PyArrow can be approved. The context that can is [the local one](local-sandbox.md), where the databases run inside the same isolation as the pipeline.
The policy does not forbid those runs: it does not let them stand for an approval, and nothing given for the local context passes to them.

### Isolation of the control engine

DuckDB 1.5.6 has a known exploited vulnerability in the library that reads one kind of compressed file. It is in the control for its results, and nowhere else.

- It comes from its own list, `scripts/scale_control.lock`, by digest, and only if `control` is asked for. No image, lock file of the baseline or other workflow has it: a test looks.
- It runs on a GitHub machine that is thrown away, with read permission on this repository and no secret of the project's.
- **The files of that kind that it reads were written by the same run**, from synthetic data, and none is compressed in that way. What comes from outside is the code systems, which are zipped text.
- The gate refuses its package as evidence of the candidate, and nothing that it writes is used by another run, but for the quality history, marked as the control.
- In the contract it is an `experiment`: never eligible, and it blocks if its isolation is not shown.
- Its steps have the same isolation as the candidate's (below). Its extensions, which the published package does not have inside, are brought before, by digest (`scripts/ci_inputs.json`).

### What ties the evidence to the candidate

The package counts for one commit if all of these are the candidate's: the full SHA; the digests of `requirements.lock`, so also of the fourteen packages built here; the versions of the engine, which has its extensions inside, and of the catalog; the fingerprint of the data at each factor; the version of the rules; and one run number for the three factors. `scripts/campaign_gate.py DIR SHA` checks them.
The control has the same SHA and differs only in the engine's version.

**What a change does to it.** Any file outside the CI's light list (Markdown and the pictures of `docs/`) asks for a new campaign, by the gate's rule. The content that was
to change before it, the images and the packages built from source, changed in round 13, and the report and the scope in round 14.

## Protection of `main`

The rules are in the [plan](phase-13-plan.md#protection-of-main-proposal-not-applied). To apply them safely:

1. Create the ruleset as *evaluate* if the account's plan has it; otherwise directly, after step 5.
2. The required check is `pipeline` with GitHub Actions as its source. Its name exists only after a run on GitHub, and it has.
3. Test it with a harmless draft: it must not be mergeable.
4. To undo it: the ruleset is disabled, not deleted, so that its history stays.

## Merging pull requests 53 and 54

54 (`phase-13-integration`) goes into 53 (`phase-13`), and 53 goes into `main`.

| Step | Check |
|---|---|
| 1. Tag-free record of both SHAs and of `main`, in the evidence | the three are those that were approved |
| 2. 54 ready for review; its `pipeline` green | the complete CI runs on the merge with `phase-13` |
| 3. Merge 54 into `phase-13` with a **merge commit** | the tree of `phase-13` is identical to that of the candidate (`git diff` is empty) |
| 4. 53 ready for review; its `pipeline` green | it now has everything. The campaign still counts: no file differs |
| 5. Merge 53 into `main` with a **merge commit** | the tree is again identical, if `main` has not moved |
| 6. The complete run of `main` is green | it starts by itself |
| 7. Tag and release | only then, with their own approval |

Never a squash or a rebase: the evidence names commits, and those hashes have to stay reachable from `main`. If `main` moves in between, it is merged into
`phase-13`, and what that changes decides whether the campaign still counts.

### Keeping the evidence between merges

- Artifacts of the CI expire. The reports of the runs of steps 3, 4 and 5 of the order are downloaded, with the run's number, SHA and `SHA256SUMS`, before any merge.
- Evidence is never edited: a correction is a new directory that names the old one.
- The branches are kept until the release is verified. `phase-13` stays at `0c84db5` until step 3.
- What is private stays in the local evidence directory. The repository only has neutral conclusions.

## Criteria for v3.11.0

- [ ] One frozen SHA, with the versions and digests of everything that is used
- [ ] Complete CI green on it, `campaign` and the codes included, and again on `main` after the merge
- [ ] The FHIR servers and the dashboard presented as experimental wherever the release names them, unless they are approved by then
- [ ] Every code question answered ([criteria](phase-13-plan.md#questions-and-codes)): none unavailable or refused. Codes of systems the server does not have are listed as not checked
- [ ] The [matrix](equivalence.md) with no row under *Not shown* that the baseline depends on; identity decisions equal; score differences reported and explained
- [ ] The scale campaign complete, compared with a control on the same data
- [ ] The contract evaluated on that SHA: no critical that applies, no inconclusive unknown, no KEV match, provenance by the levels P1 to P4
- [ ] An approval by the user that names the result's digest
- [ ] Changelog, limits and licences reviewed. No official or rebuilt JAR is distributed
- [ ] The state changes from NOT SHOWN EQUIVALENT only then, by the user

## Taking up the campaigns in AWS and GCP

Both start from the *approved* baseline, never from a branch.

| Criterion | AWS | GCP |
|---|---|---|
| The baseline's SHA, data digests, thresholds and expected results | taken as they are | the same |
| Engine and catalog | DuckDB and DuckLake at the versions approved, catalog 1.0 | the same |
| Object storage | S3: write, conflict, and a lost answer to a `COMMIT`, on a disposable bucket | the same for GCS, with its own extension |
| Architecture | if ARM64 is used: its own digests, inventory, scan and comparison | the same |
| Contract | the same schema, rules and controls; its own artifacts and identities | the same |
| Budget, credentials and cleaning up | approved for that campaign, with a limit and an end | the same |

A cloud that shows different results is a finding about that cloud, and does not change the baseline's thresholds.
