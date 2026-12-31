# Working in Payer Data Readiness

- Use [the backlog](docs/backlog.md) as the planning source. Read [the handoff](docs/collaboration/HANDOFF.md) and [the work log](docs/collaboration/WORK_LOG.md) before resuming.
- Keep code, technical documentation and commits in English. Use exclusively synthetic experimental data.
- Preserve existing work, the release tags and main. Work on the approved development branch. No destructive operations, AWS operations, changes to the AWS repository, C3 unblocking, merge into main, or remote publication without the applicable approval. The current phase is [Phase 13](docs/backlog.md#phase-13--candidate-v3110-security-baseline), on local branch `phase-13`: local commits only, and no push, pull request, tag, release, or issue or comment in another project until the user approves it. No 10× or 30× runs in this phase without approval.
- Preserve accepted ADRs, historical results, test thresholds and security controls. Follow the backlog's design approval and evidence rules. Record commands, actual outcomes, limitations and pending decisions in the work log. Compare CI step times against main when corresponding CI evidence exists.
- Inspect the Docker project, mounts and host ports before a local test. Isolate experimental Compose services, databases and generated files from the existing environment. Leave existing containers, images, volumes and data intact.
- The repository is public. Write about security in neutral terms: no list of vulnerabilities by component, no inventory that helps an attacker, no credentials or local paths. Keep such evidence outside the repository.
- Do not run a component with pending findings, or download, install or load a candidate version, without the approval of that step. DuckDB 1.5 and 2.0 never open the same DuckLake catalog.
- `make synthea` never replaces existing data and `make reset` deletes only the names listed in `scripts/reset_data.sh`. Do not work around either: generate experimental data in a new directory (`SYNTHEA_OUTPUT_DIR`) or a separate working copy.
- Before handoff, update the backlog status and record the exact branch, tests, evidence and next action in the collaboration files.
