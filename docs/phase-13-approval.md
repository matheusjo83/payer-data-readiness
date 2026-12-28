# Phase 13: what is left, in what order, and what decides

**Prepared, not executed.** Nothing here has been started, and each step has its own approval.

## What blocks what

The *computational baseline* is the data pipeline, the FHIR interfaces and their checks, on one set of versions.

| Pending | Blocks the baseline | Why |
|---|---|---|
| A complete CI with every functional job and the check of the codes green | **yes** | it is the joint validation |
| The scale campaign at 1x, 10x and 30x, on the candidate | **yes** | the release rule asks for it, and memory and time change with the engine |
| Which generator and which engine the baseline has | **yes** | everything after it is measured on them |
| The rule for programs without proof of their build ([proposal](provenance-policy-proposal.md)) | **yes** | with the present rule nothing can be approved |
| Inventory, scan and individual decisions of the baseline, with that rule | **yes** | the contract has only been run on a pilot |
| Protection of `main` | no: it blocks the *merge* | it changes who can merge, and not what is computed |
| CI under 20 minutes | no | an improvement |
| A terminology server of our own | no | the restricted proxy does the job; it would only remove the dependency |
| dbt's native parser; the RIF exporter of the rebuild | no | not used |
| Dashboard | no, while it is kept apart as a `candidate` with evidence | it reads results and does not compute them |
| ARM64 | no | only a cloud that uses it needs it |
| S3 and a lost answer to a `COMMIT` there | no for this repository; **yes for a lakehouse on S3** | see the last section |

## Order

1. Decide the engine and the generator, and the provenance rule. Then pin them in one commit.
2. Freeze the candidate: `phase-13-integration` at one SHA. After this, only files on the CI's light list may change.
3. A complete CI by hand on that SHA. Only `campaign` and `pipeline` may be red.
4. The scale campaign on the same SHA, once.
5. A complete CI again: all green, `campaign` included.
6. The contract on the same SHA: inventory, scan, KEV snapshot less than 24 hours old, provenance and controls. A person approves the result's digest.
7. Protection of `main`, then the merges, then the release.

A change in anything the pipeline reads goes back to step 2.

## The scale campaign

- Start `scale.yml` by hand on the candidate's branch with `scales: 1 10 30`, a `stage` name and **every other input at its default**: another seed, set of names or
  pipeline ref is refused by the gate.
- Before: the SHA of the branch is the candidate's, and no other run of that ref is going, because a second one cancels the first.
- Each factor has a job of its own with a limit of 6 hours. 30x takes hours, and it is the one that can run out of memory. A factor that fails is investigated; the
  campaign counts only if all of its jobs passed in one run.
- Artifacts expire. The package `scale-evidence` is downloaded the same day and checked with `make evidence-verify` and `scripts/campaign_gate.py DIR SHA`.
- With a new engine the same campaign on the old one is the reference: the published 1x, 10x and 30x figures are of other data (another time zone), so they are not one.
- Every run enters the quality history, which only grows. There should be no trial runs.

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
- [ ] Every code question answered: none unavailable or refused. Codes of systems the server does not have are listed as not checked
- [ ] The [matrix](equivalence.md) with no row under *Not shown* that the baseline depends on; identity decisions equal; score differences reported and explained
- [ ] The scale campaign complete, compared with a control on the same data
- [ ] The contract evaluated on that SHA: no critical that applies, no inconclusive unknown, no KEV match, provenance by the rule that was adopted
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
