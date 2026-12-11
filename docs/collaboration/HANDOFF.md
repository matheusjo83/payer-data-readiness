# Development handoff

## Starting point

- The Phase 11 release is v3.9.0 (`7920c4d`). Its archived baseline is CI run 48221228417.
- Work is on local branch `phase-12`, based on that tag. Use `git log main..HEAD` and the [work log](WORK_LOG.md) to identify the current changes and the test evidence.
- The [backlog](../backlog.md#phase-12--target-v3100-fhir-referential-integrity-and-conformance-regression) owns scope, dependencies and acceptance. Items 12.1 through 12.4 were authorized. See [AGENTS.md](../../AGENTS.md) for operational boundaries.

## Implementation map

- `dbt/macros/fhir_reference_contract.sql` contains the destination inventory and shared DuckDB SQL. The dbt singular test uses dbt refs. The preflight uses exactly the models and search parameters that the publisher is about to send.
- `fhir/reference_integrity.py` renders the same SQL and writes destination reports. `fhir/publish.py` verifies all selected destinations before writes, then uses the checked connections and parameters for publication. The incremental check and current scale publisher use the same preflight. A workflow pinned to a historical pipeline without the preflight keeps that pipeline's behavior.
- `fhir/check_reference_profiles.py` checks the mapping's profile declarations and Reference elements against local snapshots from pinned packages. `make fhir-reference-test` runs the offline fixtures. See [the technical guide](../fhir-reference-integrity.md) for reproduction and coverage semantics.

- `fhir/reference_audit.py` audits the payloads returned by both SMART gateways using the shared SQL contract and a read-only gold identity inventory. Run it with `make fhir-reference-audit` after publication and with `make fhir-reference-audit-test` for offline verification.

## Verification status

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

## Next action

Prepare the design for item 12.5. Map the Phase 12 audit and publication fields to the
existing CI reports and append-only quality history. Separate reference integrity outcomes
from the observational identity gates, and nominate a 1× CI budget using the local
campaign as a reference. Keep the 10× and 30× experiments opt-in, compare corresponding CI
timings against main after approval for remote execution, and keep the single Phase 12 PR plan.
