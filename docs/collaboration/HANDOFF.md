# Development handoff

## Current state: Phase 13

- Branch `phase-13`, **local only**, from `659ffa0` (v3.10.0). Use `git log main..phase-13`. Nothing was
  pushed; the user reviews the texts first, because the repository is public.
- The [backlog](../backlog.md#phase-13--candidate-v3110-security-baseline) has the scope, the
  acceptance and the experimental matrix E0 to E3. The [work log](WORK_LOG.md) has what was run and
  what was not. The contract is in [ADR 0013](../adr/0013-security-contract.md).
- Done: the SQL and benchmark change of 13.1; UTC generation that never replaces data (13.2); the
  contract, its collection of reports and its planted defects (13.3); a static inventory and the
  provenance of the candidates (kept outside the repository, in the user's local evidence); and
  the [plan](../phase-13-plan.md) of the rebuild, the isolated runs and the CI integration.
- Tests: `make sql-lambda-test synthea-timezone-test security-contract-test` (about 8 s), all offline,
  and `make security-contract-mutations` (about a minute). They are not in the CI workflow.

### Next session, in the user's order of priority

The implementation of 2026-12-24 is closed. The user is having the changes reviewed: wait for the
result of that review. Each item below still needs its own approval.

1. A pilot of a scanner on a real artifact, read with `collect.py`.
2. E1, isolated as in the [plan](../phase-13-plan.md#2-isolation-for-e1-and-the-test-of-the-new-engine), in a separate copy.
3. A minimal, isolated test of DuckDB 2.0.1.
4. The binary that a dependency of dbt downloads during installation: what it is, where it comes
   from, and how to pin and inventory it.
5. An additional native library found only in the arm64 package of psycopg: classify it (details in the
   user's local evidence).
6. The controlled rebuild of Synthea.
7. The engine test on the pipeline (13.1), and the comparison with E2.
8. The new offline tests in CI, without a new workflow.

What stays as it is until the user decides otherwise: the provenance rule is not relaxed, so no
official binary without an attestation of its build is eligible; the equivalence with other environments
is **NOT SHOWN EQUIVALENT**; the historical data and evidence are not touched; no push, pull request,
merge or publication; no cloud.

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
