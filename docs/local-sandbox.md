# The local context of the baseline: `local-sandbox`

The [contract](adr/0013-security-contract.md) evaluates the baseline for one context at a time. `local-sandbox` is this one, and nothing else: one machine, x86-64, the
pipeline from the ingestion to the static report, on synthetic data. A run that lacks any point below is not in it.

**It is not `docker compose up`, nor the CI, nor the scale campaign.** Those reach Docker's networks, and their databases run with Docker's default profile.
They validate what is computed, and are no approval ([what they show](phase-13-approval.md#what-the-ci-and-the-campaigns-show)). No approval given for `local-sandbox` passes to them, to the optional gateways, to the experimental services, or to a cloud.

## Run it from a clean copy

x86-64, Docker with Compose, Python 3.12, a whole JDK 17 in `JAVA_HOME` (as Temurin's: that of a Linux distribution keeps files in `/etc`, which the generator's container does not see), 12 GB of memory and 40 GB of disk. The first `make wheels` takes about 20 minutes; the rest, about 10.

```bash
make wheels                  # the packages this project builds from source, checked by digest
python -m venv .venv && . .venv/bin/activate      # for the two programs that bring the inputs; the pipeline does not use it
pip install --no-deps --require-hashes --find-links data/wheels/index.html -r requirements.lock
make synthea-isolated        # the synthetic population
python scripts/ci_inputs.py fetch terminology conformance ndc
make local-sandbox           # builds the three images, compares their content, runs everything in data/local_sandbox
```

`local_sandbox/run.py` is the only way to start it. It runs what is committed. The report is in `data/local_sandbox/data/quality_report.html`, and what ran is in `run.json`.

**It refuses to start, or stops,** if:

- the machine is not x86-64;
- the syscall profile is missing, is not the expected file, or its content lets a thread be created;
- the content of an image is not the expected one (`local_sandbox/expected.json`);
- Docker's own record of a container has another profile, a capability, a network, a port, a device, no limit of memory, or a system that can be written. This is read after the container is created and before it starts;
- a second thread *is* created: it is tried in each database (`pgbench -j 2`) and in the pipeline;
- the pipeline sees an interface that is not `lo`, reaches an address, resolves a name, finds a credential, or can write where it should not;
- another container is in the same network namespace.

**What the contract does with it.** `policy.py evaluate --runs DIR` reads `run.json` itself. A decision that rests on the condition counts only if every container of the run had an
image it names, with the profile's content. What the documents say of a run is not enough, and a container that they leave out makes the decision count for none.
Whoever can write that file can invent it: it shows what ran to who trusts the machine, and is not a signed statement. A run without the launcher is not `local-sandbox`.

## What it is made of

| | Source database | Catalog | Pipeline |
|---|---|---|---|
| Image, by its content | `211608f5df1b22840a0f51a5c029743d0c7b9f0fcdfd21277f897718e83a1378` | `201016d5964d62e5941fb4e919df53170bc0079666c47fc820bee6c3a71fad49` | `d250fc8fab654a4fb85c457a13d372bbad992e1b606aa012631cd7e046989464` |
| Base | a minimal one with the C and C++ libraries, by the digest of its amd64 manifest; its build is attested | the same | the same |
| Network | one namespace for the three, with only `lo`. No way out, no names, no port published | the same | the same |
| Capabilities, new privileges | none, none | none, none | none, none |
| File system | read-only | read-only | read-only |
| Can write | its data and its socket, in memory | the same | its output directory, the copy of the data and `/tmp` |
| Syscall profile | [`local_sandbox/seccomp.json`](../local_sandbox/seccomp.json) | the same | the same |
| Credentials | those of the two throwaway databases | the same | none given. No token, key or access to Docker |
| Limits | 3 GB, 2 processors, 512 processes | the same | 5.5 GB, 2 processors, 256 processes, 15 minutes each step |

What enters is the synthetic data, by digest, and the code systems. All of it is NDJSON, JSON, CSV and text, some of it zipped (with PDF files that no step opens). None is XML.

## No new threads

The kernel refuses a second thread in the three containers: decisions about the C library rest on it, so it cannot be only something that was observed.

The profile is the default of Docker Engine 29.1.3 (`profiles/seccomp/default.json`, SHA-256 `01536f1d`…) with three changes, each one stricter:

1. `archMap` has only `SCMP_ARCH_X86_64`, with no other architecture under it: no calls of 32 bits.
2. The rules for `CAP_SYS_ADMIN` and the variant of `clone` for s390 are out.
3. `clone` is allowed only if `flags & 0x7E030000` is 0. The default compares with `0x7E020000`; the bit that is added is `CLONE_THREAD`. `clone3` still answers `ENOSYS`,
   as in the default, because a profile cannot read its flags. So the C library uses `clone`, and is refused.

Written with `json.dumps(profile, indent=2)` and a line break, its SHA-256 is `753a4d64bcf29f6d4b2ae81f27e05da70ae90ae0e5f732bb3c42a1124f69e424`. It is given with `--security-opt seccomp=FILE`.
**What the evaluation trusts is the content:** `security/contract/verify.py` reads the file and says whether it leaves a way to create a thread.

The databases have the same profile in `docker-compose.yml`, in the CI and in the campaign, where `scripts/ci_isolation.py` checks it. PostgreSQL works with processes and loses nothing.

**The pipeline works with threads elsewhere, and with one here.** `local_sandbox/sitecustomize.py`, which only this image has, is all that makes the difference; no program of the project changed:

| What had threads | Here |
|---|---|
| DuckDB's workers and its asynchronous reads and writes | `threads=1` and `async_threads=0`: the engine does the work in the thread that calls it |
| DuckDB reading Parquet ahead | off (`disable_parquet_prefetching`). With one thread and this on, a recursive query that reads Parquet in its recursive part waits for ever, with or without the profile |
| the thread of DuckDB's PostgreSQL extension that closes idle connections | off, by its own setting |
| dbt's pool, and Python's `ThreadPoolExecutor` | each task runs when it is given, with a connection of its own |
| dbt's fast reader of templates, which starts a pool | off, by dbt's own setting: it reads them in full. For the references of the unit tests, which have no setting, a reader of one `ref` or `source` call |

## The digest of an image's content

The identifier of an image changes with the hour of its build. The digest used here covers what matters for security, and nothing else:

- of each path: kind, mode with setuid, setgid and sticky, owner and group, target of the link, extended attributes, and SHA-256 of the content;
- of the image: user, environment, entry point, command, directory, volumes, ports, stop signal, architecture.

It leaves out times, the division in layers and the history. Two builds from nothing gave other identifiers and the same digests. Neither image has a file with setuid or setgid, or with a capability.

**In the CI and in the campaign** `scripts/ci_images.sh` compares the two databases' images with the expected content, after it builds them, and stops if another came out.

## The system under Python

Until 2026-12-29 the pipeline's Python used the libraries of a Linux distribution: 15 packages that were not in the inventory. **None of them is here now.** Python, the packages, libpq
and the C and C++ libraries are all of artifacts of the inventory, and every file of the three images belongs to one of them. One input of the databases' images still comes from a distribution: the
definitions of the `en_US` locale, from Debian's package `locales`, by digest. What is left of them in the image is 12 files of data, with no code. In the CI and in the campaign Python still uses the runner's system.

## Whole run on 2026-12-30, from a clean copy

The 23 steps ended well, in about four minutes with the images' check, with the three containers under the profile. The 246 tables were compared with those of the run of 2026-12-29, which had
several threads and the libraries of a distribution: 183 are equal in every row and column, and in 53 only times, durations, log positions and identifiers of the run differ. The other ten hold the FDA's NDC
directory, its date and digest, and the counts of its load, before and after the changes: the publisher replaces it on working days, and the clean copy brought a newer one (1,436 more packages). `scripts/ci_inputs.py` takes a newer one only within
rules, and says which it took. No other table changed. dbt's results were the same: 402, 53 and 402.

**That the ten come only from the directory was shown, not assumed.** Another run of this context, with the same programs and the directory of 2026-12-29's run, was compared with that run: in the ten tables, as in all the others, only times,
durations, log positions and identifiers of the run differ, and dbt's results are the same. The earlier run had up to 105 threads and this context has one, so it also shows that no result is lost for lack of threads.

**It says nothing about speed or memory elsewhere.** `dbt build` takes 49 seconds here and 20 with threads. The scale campaign measures the pipeline with threads, and not this context.
