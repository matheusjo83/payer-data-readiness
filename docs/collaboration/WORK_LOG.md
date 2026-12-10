# Work log

## 2026-12-10 — Phase 12, first delivery

- Recovered the prior Claude session and release records. PRs #50 and #51 closed Phase 11.
  `main`, `origin/main` and `v3.9.0` agreed at `7920c4d`, and the worktree and stash were
  clean. The remote listed `main` and `quality-history`. The baseline archived CI run is
  48221228417. No Phase 12 changes or active GitHub Actions run were found.
- After approval, created local branch `phase-12`. Commit `92d497f` implements the shared
  contract, dbt and publication checks, profile verification, offline fixtures and CI wiring.
- Docker Desktop initially selected `desktop-linux`, but its named pipe was missing. WSL listed
  Ubuntu and docker-desktop running; its Unix socket then appeared. The sandbox could list
  contexts and could reach the daemon only with elevated execution. The two old fixed-name
  catalog and legacy containers were stopped. Used project `pdr-phase12`, generated container
  names, new project-scoped volumes, loopback ports and a separate working copy
  (`/tmp/pdr-phase12-0jqufutu`). The old containers and data were preserved.
- Ran the synthetic base dataset with legacy and PBM seed 42, reference date 2026-09-28 and
  cached Synthea and terminology inputs. Ran a synthetic incremental batch of 200 events with
  seed 42 and the same reference date. Exact commands and inputs are documented in
  [the technical guide](../fhir-reference-integrity.md) and the local evidence manifest.
- The offline fixture suite passed four test methods, including the controlled negative
  subcases and full, incremental, CLI and scale publisher preflight checks. The local HL7
  cache verified 21 destination/model/profile combinations. The existing validator accounting
  self-test passed 8/8.
- The initial and incremental dbt builds each returned 396 passes, six configured warnings and
  no errors. The final isolated reference test passed. Its own dbt timing was 2.68 seconds,
  with approximately 3.75 GiB peak resident memory for the measured dbt process. This is a
  local observation without a same-run baseline comparison.
- The initial HAPI load sent 42,525 Patient Access and 42,957 Provider Access resources including
  five SearchParameters per server. The Patient Access API check passed 143/143, including
  Bulk Export equality against gold. The initial publication report has the earlier contract
  query hash, before the bounded path projection. The final contract was exercised by the
  subsequent dbt checks and incremental publication.
- The existing incremental integration check passed 11/11. Patient Access sent 177 resources,
  Provider Access sent 282, and each deleted 10. The replay sent and deleted zero on both.
  The checks read 15 and 25 changed resources, read five deleted IDs per server, and confirmed
  stable resource counts after the two isolated HAPI services restarted.
- With the final contract, the incremental preflight observed these four coverage dimensions.
  Payer-to-payer revocation Consent had zero rows in this dataset. Its logical reference was
  exercised by the offline fixture.

  | Destination | Resource types | Observed model/path pairs | Resource instances | Reference instances |
  |---|---:|---:|---:|---:|
  | Patient Access | 5 | 10 | 42,601 | 139,080 |
  | Provider Access | 7 | 19 | 43,037 | 188,986 |

- Full local evidence is under `data/phase12-1x-evidence/`. Verify it from that directory with
  `sha256sum -c SHA256SUMS`. Its manifest records cached input hashes; the directory also
  contains the isolated override, rerun commands, profile snapshot report and publication reports.
  It contains no SMART keys or token material.
- GitHub Actions execution, the CI step-time comparison with main and validation at 10× and 30×
  remain pending. Local memory and time establish the 1× observation only. Independent HAPI
  referential validation is queued for item 12.2.
- Stopped only the isolated `pdr-phase12` services after verification. Its volumes, images and
  data were retained. Verified all 26 evidence files against their SHA-256 manifest.

## 2026-12-10 — Phase 12, item 12.2

- Authorized to proceed on the same local `phase-12` branch, with one PR still planned for the
  phase. Commit `f16f202` adds the standalone HAPI audit, its tests and offline CI wiring.
- Chose paginated administrative REST searches over Bulk Export because the existing Provider
  Access gateway intentionally restricts generic Bulk Export. Used the existing SMART clients
  with read/search scope and left gateway policy unchanged. Captured the gold identity inventory
  read-only and staged actual HAPI payloads on disk for the shared reference rules.
- `make fhir-reference-audit-test` passed 4 test methods. Cases covered incomplete and looping
  pagination, changing totals, wrong resource type, disallowed links and redirects, API-created
  groups, missing and duplicate identities, and a dangling reference in a server payload even
  though expected identities and counts matched. The Phase 12.1 fixture suite, verification of
  21 profile combinations and the existing validator accounting self-test (8/8) passed.
- Started the retained synthetic stack using the isolated `pdr-phase12` Compose project and
  audited the already published 1× snapshot from item 12.1. No new change batch or server-side
  defects were applied. Both destinations passed with zero missing, unexpected or duplicate
  identities and no reference failures.

  | Destination | Types | Pages | Matched resources | Model/path pairs | References | Time |
  |---|---:|---:|---:|---:|---:|---:|
  | Patient Access | 5 | 87 | 42,601 | 10 | 139,080 | 40.44 s |
  | Provider Access | 7 | 89 | 43,037 | 19 | 188,986 | 35.02 s |

- The process took 75.65 seconds wall time and peaked at 2,503,676 KiB RSS for both sequential
  audits. The reports, timing log and input provenance are in `data/phase12-12.2-evidence/`.
  All four evidence files passed `sha256sum -c SHA256SUMS`. The isolated services were stopped
  after verification, with volumes, images and data retained.
- The live audit requires quiescent data and verifies referential validity and identity coverage.
  It cannot establish that a changed reference still points to the intended target if the new
  target is also valid. CI remote execution and the incremental and scale campaigns remain
  pending.
