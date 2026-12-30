# The local context of the baseline: `local-sandbox`

The [contract](adr/0013-security-contract.md) evaluates the baseline for one context at a time. `local-sandbox` is this one, and nothing else: one machine, x86-64, the
pipeline from the ingestion to the static report, on synthetic data. A run that lacks any point below is not in it.

**It is not `docker compose up`, nor the CI, nor the scale campaign.** Those reach Docker's networks, and their databases run with Docker's default profile.
They validate what is computed. No approval given for `local-sandbox` passes to them, to the optional gateways, to the experimental services, or to a cloud.

## What it is made of

| | Source database | Catalog | Pipeline |
|---|---|---|---|
| Image, by its content | `211608f5df1b22840a0f51a5c029743d0c7b9f0fcdfd21277f897718e83a1378` | `201016d5964d62e5941fb4e919df53170bc0079666c47fc820bee6c3a71fad49` | the published Python image, by digest, only as a file system; Python and the packages are the baseline's, mounted read-only |
| Network | one namespace for the three, with only `lo`. No way out, no names, no port published | the same | the same |
| Capabilities, new privileges | none, none | none, none | none, none |
| File system | read-only | read-only | read-only |
| Can write | its data and its socket, in memory | the same | its output directory and `/tmp` |
| Syscall profile | [below](#no-new-threads-in-postgresql) | the same | Docker's default |
| Credentials | those of the two throwaway databases | the same | the same. No token, key or access to Docker |
| Limits | 3 GB, 2 processors, 512 processes | the same | 5.5 GB, 5 processors, 1,024 processes |

What enters is the synthetic data, by digest, and the code systems. All of it is NDJSON, JSON, CSV and text, some of it zipped (with PDF files that no step opens). None is XML.

## No new threads in PostgreSQL

PostgreSQL works with processes. Here the kernel holds it to that: a decision about a library of its images rests on it, so it cannot be only something that was observed.

The profile is the default of Docker Engine 29.1.3 (`profiles/seccomp/default.json`, SHA-256 `01536f1d`…) with three changes, each one stricter:

1. `archMap` has only `SCMP_ARCH_X86_64`, with no other architecture under it: no calls of 32 bits.
2. The rules for `CAP_SYS_ADMIN` and the variant of `clone` for s390 are out.
3. `clone` is allowed only if `flags & 0x7E030000` is 0. The default compares with `0x7E020000`; the bit that is added is `CLONE_THREAD`. `clone3` still answers `ENOSYS`,
   as in the default, because a profile cannot read its flags. So the C library uses `clone`, and is refused.

Written with `json.dumps(profile, indent=2)` and a line break, its SHA-256 is `753a4d64bcf29f6d4b2ae81f27e05da70ae90ae0e5f732bb3c42a1124f69e424`. It is given with `--security-opt seccomp=FILE`.
**What the evaluation trusts is the content:** `security/contract/verify.py` reads the file and says whether it leaves a way to create a thread.

**Each start tries it before the pipeline begins:** Docker's record of each container has to have this same profile, and in each one `pgbench` has to work with one
thread and fail with two (`could not create thread: Operation not permitted`). Otherwise the pipeline is not started.

## The digest of an image's content

The identifier of an image changes with the hour of its build. The digest used here covers what matters for security, and nothing else:

- of each path: kind, mode with setuid, setgid and sticky, owner and group, target of the link, extended attributes, and SHA-256 of the content;
- of the image: user, environment, entry point, command, directory, volumes, ports, stop signal, architecture.

It leaves out times, the division in layers and the history. Two builds from nothing gave other identifiers and the same digests. Neither image has a file with setuid or setgid, or with a capability.

**Limit:** it was taken from the images of this context. Those of the twelve jobs of the CI and of the campaigns were not kept: what ties them to these is the recipe, whose files are
compared by digest when they are built. That they were equal byte by byte is not shown.

## The system under Python is not evaluated

The pipeline's Python and its packages are in the inventory. What they load from the system is not: the C and C++ libraries, PostgreSQL's client library, and what that one needs
(OpenSSL, Kerberos, LDAP, SASL, compression). Here it is 15 packages of the Linux distribution of the published Python image. In the CI it is the runner's system.

- **An evaluation of the baseline says nothing about them.** The scanner has findings of High severity for some, none of them known to be exploited, and nobody has decided on them.
- **The restriction on threads is PostgreSQL's only.** Python creates threads, so nothing decided about the C library of PostgreSQL's images holds for the one that Python uses.
- To accept the system as part of the platform, like the kernel, or to bring it into the inventory, is a decision for the user.

## Whole run on 2026-12-29

All 17 steps of the pipeline ended well in 77 seconds, with both images under the profile. Of the 1,579 looks at the processes of the two databases, none found one with two
threads. The 246 tables were compared with the earlier isolated run, which had used the PostgreSQL of a Linux distribution instead of the project's images:

| | Tables |
|---|---:|
| equal, every row and column | 137 |
| raw FHIR copies, 609,078 rows: equal but for the time and identifier of the load | 48 |
| different only in times, identifiers and log positions of a run | 61 |

dbt's results were the same: 402, 53 and 402.

## What is not here

The program that starts this context and the profile's file are kept with the private evidence. In the repository they would be part of the candidate, which is frozen; they are in the
[backlog](backlog.md#found-along-the-way). Until then this page is their definition.
