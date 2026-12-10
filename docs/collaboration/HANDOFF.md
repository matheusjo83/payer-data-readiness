# Development handoff

## Starting point

- The Phase 11 release is v3.9.0 (`7920c4d`). Its archived baseline is CI run 48221228417.
- Work is on local branch `phase-12`, based on that tag. Use `git log main..HEAD` and the [work log](WORK_LOG.md) to identify the current changes and the test evidence.
- The [backlog](../backlog.md#phase-12--target-v3100-fhir-referential-integrity-and-conformance-regression) owns scope, dependencies and acceptance. Only item 12.1 has design approval. See [AGENTS.md](../../AGENTS.md) for operational boundaries.

## Implementation map

- `dbt/macros/fhir_reference_contract.sql` contains the destination inventory and shared DuckDB SQL. The dbt singular test uses dbt refs. The preflight uses exactly the models and search parameters that the publisher is about to send.
- `fhir/reference_integrity.py` renders the same SQL and writes destination reports. `fhir/publish.py` verifies all selected destinations before writes, then uses the checked connections and parameters for publication. The incremental check and current scale publisher use the same preflight. A workflow pinned to a historical pipeline without the preflight keeps that pipeline's behavior.
- `fhir/check_reference_profiles.py` checks the mapping's profile declarations and Reference elements against local snapshots from pinned packages. `make fhir-reference-test` runs the offline fixtures. See [the technical guide](../fhir-reference-integrity.md) for reproduction and coverage semantics.

## Verification status

Item 12.1 is complete locally. The initial and incremental synthetic 1× builds passed,
the Patient Access API passed 143/143 checks, and the existing incremental publication
and persistence check passed 11/11. The CI workflow is configured and awaits its first
run. The 10× and 30× campaign remains item 12.4. The local evidence is in
`data/phase12-1x-evidence/` and the measured results are in the work log.

The isolated Compose working copy lives at `/tmp/pdr-phase12-0jqufutu`. Its service and
volume names begin with `pdr-phase12-` or `pdr-phase12_`. Use the copied override in the
evidence directory to reconstruct the isolated project if the temporary working copy
is gone. The existing `pdr-eval84` resources are separate.

## Next action

Prepare the design for item 12.2. Compare a paginated administrative read with bulk extraction from each HAPI, including how to detect incomplete traversal, distinguish published data from resources created by APIs, and retain the repository's gateway and authorization boundaries. Use item 12.1 reports as expected-side evidence. Seek design approval before implementation.
