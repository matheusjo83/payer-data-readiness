# Working in Payer Data Readiness

- Use [the backlog](docs/backlog.md) as the planning source. Read [the handoff](docs/collaboration/HANDOFF.md) and [the work log](docs/collaboration/WORK_LOG.md) before resuming.
- Keep code, technical documentation and commits in English. Use exclusively synthetic experimental data.
- Preserve existing work, the v3.9.0 tag and main. Work on the approved development branch. No destructive operations, AWS operations, changes to the AWS repository, C3 unblocking, merge into main, or remote publication without the applicable approval. No 10× or 30× runs during the first Phase 12 delivery.
- Preserve accepted ADRs, historical results, test thresholds and security controls. Follow the backlog's design approval and evidence rules. Record commands, actual outcomes, limitations and pending decisions in the work log. Compare CI step times against main when corresponding CI evidence exists.
- Inspect the Docker project, mounts and host ports before a local test. Isolate experimental Compose services, databases and generated files from the existing environment. Leave existing containers, images, volumes and data intact.
- Before handoff, update the backlog status and record the exact branch, tests, evidence and next action in the collaboration files.
