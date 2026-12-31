# Development handoff

## Current state: Phase 13

- Branch `phase-13`, from `659ffa0` (v3.10.0), frozen at `0c84db5`: draft pull request 53. Its light CI passed, and
  `pipeline` is red on purpose. Nothing else goes to it without a new decision.
- Branch `phase-13-integration`, from `0c84db5`, for the second draft pull request, **into `phase-13`**: E1 to E3, the
  rebuild of Synthea and the CI that works without network. It replaces an earlier local branch.
- The [backlog](../backlog.md#phase-13--candidate-v3110-security-baseline) has the scope, the acceptance
  and the state of each item. The [work log](WORK_LOG.md) has what was run and what was not. The contract
  is in [ADR 0013](../adr/0013-security-contract.md), the next runs and the CI in the
  [plan](../phase-13-plan.md).
- The review of the first implementation (R01 to R05) is answered: all five findings were reproduced,
  fixed and tested. So are those of the second review (R06 to R10): see the work log.
- Open the pull request as a **draft**: only the offline checks run, and `pipeline` fails on purpose.
  Marking it ready for review runs everything, with the scale benchmark at 1x, 10x and 30x.
- Tests: `make ci-test reset-test sql-lambda-test synthea-timezone-test security-contract-test` (about 15 s),
  all offline, and `make security-contract-mutations` (4.5 minutes on 20 processors). All are in the job `offline` of the CI.
- What was compared, how, and what was not: [equivalence matrix](../equivalence.md).
- Evidence is in the user's local evidence directory, outside the repository.

Local branch `storage-management`, from `c6ae145`: a report of local files, a check of the room and a clean-up by name. It is apart from Phase 13 on
purpose, and does not block it.

### Next, each with its own approval

- **Newest, 2026-12-30, round 24:** `8c081ab` is **not to be released**: a complete look at what each file has inside found old browser libraries with critical findings in dbt-core and Splink. Its evidence stays as it is and does not pass to the new candidate.
  The new one is on `phase-13-candidate`: dbt-core and Splink are built here without the files for a browser or for Java, the engine has OpenSSL 3.5 LTS, and contract 3.4.0 reads each file by itself instead of trusting the inventory.
  Run whole in the [local context](../local-sandbox.md) and compared with `8c081ab` on the same inputs ([work log](WORK_LOG.md)). Authorized, once each and in this order: one push to `phase-13-integration`, a complete CI, the control and then the candidate campaign, and a CI that reads their evidence.
  Nothing is signed. Signatures, approval of the digest, protection of `main`, merges, tag and release are the user's.
  **Use this system's own Docker engine only.** Docker Desktop takes the socket when it starts, and is reserved for other work: check `docker info` first.
- **2026-12-30, after the runs of round 20:** `8c081ab` has its complete CI, both scale campaigns ([result](../phase-13-approval.md#result-of-the-two-campaigns-of-the-new-candidate-2026-12-30)) and a complete CI all green that reads their evidence (52756749634).
  The first complete run stopped in one job, because the public terminology server did not answer, and only the failed jobs were run again. All the runs that were authorized are used. Commits after `8c081ab` are documents only and are not pushed.
  What is left is the user's: identities, decisions, exceptions, the P3 approval and the digest of the result. They have a date, and the scan and the KEV list have to be of the day.
  The engine has a series of OpenSSL whose support ended ([backlog](../backlog.md#found-along-the-way)).
  Round 21 read the findings of PyArrow's OpenSSL one by one, in the file. Next: the user's approval, block by block, and then v3.11.1.
- **2026-12-30, round 20:** the user chose the new candidate. It is frozen on `phase-13-candidate` and goes to `phase-13-integration` in one push, without force. Authorized, once each and in this order: a complete CI, the control and then the
  candidate campaign, and a CI that reads their evidence. Both campaigns name the same NDC directory (`ndc_sha256`), and the [rule for the number shown in the review queue](../phase-13-approval.md#tolerances) was written before them.
  `CITATION.cff` has no release date on purpose: it is optional, and is set when the date is known, which is a change that the CI does not count as light. Signatures, approval of the digest, protection of `main`, merges, tag and release are the user's.
- **2026-12-30, round 19: branch `phase-13-candidate`,** from the documents of round 18. It was then a *new candidate, not a frozen one*: it changes files that ask for a complete CI and both scale campaigns.
  The [local context](../local-sandbox.md) starts from the repository (`make local-sandbox`), its Python has nothing of a distribution any more, and contract 3.3.0 reads what ran. The databases have the profile in Compose, and the CI and the campaign compare their images' content.
  `fc6d630` stays as it is, with its CI and its campaigns, until the user decides.
- **2026-12-29, round 18, local and not pushed:** contract 3.2.0, which ties each decision to an architecture, a context and, if it rests on one, a condition that is enforced; and [the local context](../local-sandbox.md), defined and run whole.
  Only light files changed: the frozen SHA and its campaign still count. The program that starts that context, and its profile, are in the private evidence: putting them here asks for a new candidate ([backlog](../backlog.md#found-along-the-way)).
- **Round 17:** the candidate is `fc6d6302bb73bbcdeaa1c2f5057b9533cb4c9411`, with a complete CI all green (run 52654980286) and both scale campaigns done, with [one accepted deviation](../phase-13-approval.md#result-of-the-two-campaigns-2026-12-29).
  What is left is for the user: the identities, the decisions, the exceptions, PyArrow at level P3 and the digest of the final result. Later commits here are documents only and are not pushed. The scale evidence on GitHub expires on 2027-03-30.
- **Newest, 2026-12-29, round 14:** the static report, the scope (FHIR servers and dashboard apart, as experimental) and the comparison of PyArrow ([what and why](../phase-13-plan.md#12-the-report-the-scope-and-pyarrow-2026-12-29)).
  Nothing that computes changed since `2aa4b2f`. Then the images' Python and the isolation of whatever computes, in the CI and in the scale campaign
  (rounds 15 and 16). **The user authorized one push, one complete CI, and, if it is green but for the campaign, the control, the candidate and the CI that reads their evidence.**
  Before that, the authorized push and complete CI were used on `4b1d81e`: the CI stopped at `inputs`, for a step that is corrected here and **not pushed**. Two
  more commits, also **not pushed**, replace the runner's Python by the images' and take the network from the steps that compute.
  All of it goes in one push, on one frozen commit.
- **Round 13:** one local batch of corrections that change the content is done and committed on `phase-13-integration`: images on attested bases, PostgreSQL and twelve
  packages built from source ([what and why](../phase-13-plan.md#11-the-images-and-packages-of-round-13-2026-12-29), [levels](../provenance-policy-proposal.md#round-13-fewer-that-depend-on-p3-2026-12-29)), contract 3.1.0.
  That content was frozen at `2aa4b2f`.
- The first `make wheels` takes about 25 minutes and 10 GB of memory, for DuckDB. After that the files are checked and reused.
- Before that, the [complete CI on `b049564`](https://github.com/matheusjo83/payer-data-readiness/actions/runs/52468784259) passed every functional job. It is of the earlier content.

Priorities the user set for the next session (2026-12-27), in this order:

1. **Done here, not on GitHub:** the codes are checked by tx.fhir.org through `scripts/tx_proxy.py` ([plan](../phase-13-plan.md#preparation-with-network-work-without-it)).
2. **Done here:** the correction of the Subscriptions Backport package (`b7e6da0`) ran with the validator.
3. **Done, but for an earlier content:** the second complete CI ([result](../phase-13-plan.md#the-second-complete-run-2026-12-28)), on `5210050`. The candidate changed in round 10 and needs another one. Only `campaign` and `pipeline` are red, as expected. The [first one](../phase-13-plan.md#3-the-ci) passed every functional
   check that ran and stopped at one message, for that package.
4. The longest way of the CI: 23.6 minutes, for a goal of 20.
5. **Done here:** the FHIR servers with DuckDB 2.0.1, all checks passed ([plan](../phase-13-plan.md#with-the-fhir-servers-and-the-pins-2026-12-28)), and the versions are pinned as
   a candidate. `spikes/engine/with_servers.sh` needs this system's own Docker engine, and Docker Desktop not started while it runs: Desktop takes the socket.
6. **Adopted and implemented:** the [provenance policy](../provenance-policy-proposal.md), levels P1 to P4 (contract 3.4.0). No artifact is approved, and `trust.json` is empty.
7. The scale campaign is [prepared](../phase-13-approval.md#the-control-and-the-candidate): a control with DuckDB 1.5.6 and then the candidate. Neither was started.
8. **Done here:** fourteen packages are built from source (`make wheels`, [how](../../security/rebuilds/README.md)). `data/wheels` has to exist before the lock is installed or an image is built;
   `make fhir-up` and the CI do it by themselves. Airflow is outside the baseline (`security/baseline.json`).
9. Open, for the user: the critical items that are left (four in the FHIR servers' package and the known exploited one, all with evidence bound to the final files); exceptions for the high findings without a corrected version;
   the identities for `trust.json`; the approval of PyArrow at level P3. They stop the approval, not the push, the CI or the campaign.

Decisions for the user: those of point 9; whether to protect `main`, which today requires no check.

What stays as it is until the user decides otherwise: the policy adopted is applied as written; the equivalence
with other environments is **NOT SHOWN EQUIVALENT**; the historical data and evidence are not touched; no
push, pull request, merge or publication; no cloud.

## Phase 12 (closed, released as v3.10.0)

### Starting point

- The Phase 11 release is v3.9.0 (`7920c4d`). Its archived baseline is CI run 48221228417.
- Work is on local branch `phase-12`, based on that tag. Use `git log main..HEAD` and the [work log](WORK_LOG.md) to identify the current changes and the test evidence.
- The [backlog](../backlog.md#phase-12--target-v3100-fhir-referential-integrity-and-conformance-regression) owns scope, dependencies and acceptance. Items 12.1 through 12.4 were authorized. See [AGENTS.md](../../AGENTS.md) for operational boundaries.

### Implementation map

- `dbt/macros/fhir_reference_contract.sql` contains the destination inventory and shared DuckDB SQL. The dbt singular test uses dbt refs. The preflight uses exactly the models and search parameters that the publisher is about to send.
- `fhir/reference_integrity.py` renders the same SQL and writes destination reports. `fhir/publish.py` verifies all selected destinations before writes, then uses the checked connections and parameters for publication. The incremental check and current scale publisher use the same preflight. A workflow pinned to a historical pipeline without the preflight keeps that pipeline's behavior.
- `fhir/check_reference_profiles.py` checks the mapping's profile declarations and Reference elements against local snapshots from pinned packages. `make fhir-reference-test` runs the offline fixtures. See [the technical guide](../fhir-reference-integrity.md) for reproduction and coverage semantics.

- `fhir/reference_audit.py` audits the payloads returned by both SMART gateways using the shared SQL contract and a read-only gold identity inventory. Run it with `make fhir-reference-audit` after publication and with `make fhir-reference-audit-test` for offline verification.

### Verification status

Item 12.4 completed the local FHIR scale campaign. Both audits and no-op replay passed at
1×, 10× and 30×. The 30× retry used one dbt worker and a 50% DuckDB buffer limit for dbt
after the first attempt exhausted its limit. HAPI publication and audit settings matched
the smaller runs. Evidence is under `data/phase12-12.4-evidence/`. The campaign workspaces
under `data/phase12-scale-work/` and their isolated Compose volumes were retained.

Item 12.3 passed a fresh synthetic 1× campaign in the separate `pdr-phase12-123` project.
Both controlled defects were detected, restoration was verified, and the replay made
no writes. Evidence is in `data/phase12-12.3-evidence/`. The project uses the temporary
copy `/tmp/pdr-phase12-12.3` and keeps its own volumes. Use a new disposable baseline for
a repeat campaign.

Item 12.2 passed on both HAPI destinations using the retained synthetic 1× publication.
Reports and checksums are in `data/phase12-12.2-evidence/`. The Compose project was stopped
after verification, and its state was retained. Restart only that isolated project when
reusing the stack. No new change batch was applied during item 12.2.

Item 12.1 is complete locally. The initial and incremental synthetic 1× builds passed,
the Patient Access API passed 143/143 checks, and the existing incremental publication
and persistence check passed 11/11. The CI workflow is configured and awaits its first
run. The local evidence is in
`data/phase12-1x-evidence/` and the measured results are in the work log.

The isolated Compose working copy lives at `/tmp/pdr-phase12-0jqufutu`. Its service and
volume names begin with `pdr-phase12-` or `pdr-phase12_`. Use the copied override in the
evidence directory to reconstruct the isolated project if the temporary working copy
is gone. The existing `pdr-eval84` resources are separate.

### Item 12.5

On 2026-12-10 the user had the first 12.5 attempt stopped and restarted from scratch. That
attempt is kept on local branch `phase-12-codex-12.5-backup` (commit `6943968`). Its
uncommitted documentation is in the stash "Codex 12.5 uncommitted docs". Its local evidence
is in `data/phase12-12.5-evidence-codex-backup/`. Its isolated stack `pdr-phase12-125`
(`/tmp/pdr-phase12-125`) was stopped with its volumes kept.

User decisions: CI audits both HAPIs after the initial publish and again after the
incremental publish and HAPI restart. Any non-passing audit blocks CI. Identity gates stay
observational. Pushing `phase-12` and opening one draft PR for Phase 12 is approved. Merge
and the v3.10.0 release are not.

Implementation: `.github/workflows/ci.yml` (two audit steps and the uploaded reports),
`Makefile` (`FHIR_AUDIT_DIR`, `fhir-reference-history-test`),
`scripts/quality_history.py` (`reference_audit_metrics`), `scripts/quality_check.py`,
`dashboard/app.py`, `scripts/test_reference_history.py`. The guide's "CI gates and quality
history" section describes the behavior.

### Local environment

On 2026-12-10 the Compose projects and volumes of items 12.1 to 12.5 and of older experiments
were removed with user approval (see the work log). The evidence packages remain. A repeat
campaign starts from a new isolated project.
