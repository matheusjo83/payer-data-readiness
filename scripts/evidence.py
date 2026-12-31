"""Evidence packages: one common format for every experimental run.

A package is a directory that says what ran, on what, with which inputs, what it
measured, and how to run it again, with the SHA-256 of every file in it:

    manifest.json   the run's facts, each with where it comes from (below)
    results/        the raw results (dbt's run results, the benchmark's report,
                    the candidate pairs, the CDC reconciliation) and the summary
                    (the run's quality snapshot)
    logs/           the logs, with secrets removed (tokens, passwords, keys)
    REPRODUCE.md    the commands that run it again
    LIMITATIONS.md  what the package does not establish
    SHA256SUMS      the SHA-256 of every other file (`sha256sum -c` reads it)

Each fact in the manifest carries its provenance, so that nothing is presented as
measured when it was not:

    recorded             written down by the run itself, while it ran
    from_logs            read afterwards from the run's logs on GitHub
    derived_from_commit  what the code at the run's commit implies (a default, a
                         pinned version), not observed during the run
    not_recorded         unknown: the run did not record it and nothing else
                         establishes it (the value is null, never reconstructed)

The scale benchmark (scripts/scale_benchmark.py) writes one package per scale
factor, data/scale/<scenario>/evidence/. The scale benchmark workflow's last job
gathers its run's packages into one campaign package with the jobs' logs and the
comparison. A run from before the packages existed gets one from its archived
artifacts and its logs (`from-run`), with the provenance of each fact saying what
it could and could not be established from.

    verify    check packages: SHA256SUMS lists exactly the files present, with
              their hashes, and the manifest has the fields of its kind, each with
              a known provenance
    compare   per stage (a campaign stage, see docs/backlog.md), the median and
              range of each step's time and memory over its runs; within a stage,
              the facts that should be equal and are not (dataset, parameters,
              versions, runner) are listed
    campaign  gather the packages of one run of the workflow into a campaign
              package, adding the jobs' logs
    from-run  build packages for an earlier scale benchmark run from the archive
              branch (or GitHub's artifacts) and its job logs, while GitHub still
              keeps them
    selftest  the rules above, on temporary packages

Usage (from the repository root):
    python scripts/evidence.py verify data/scale/1x/evidence
    python scripts/evidence.py compare data/evidence/*/
    python scripts/evidence.py from-run 43761757360 --stage historical-baseline
"""

import argparse
import hashlib
import io
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

FORMAT = "payer-data-readiness evidence package 1"
SUMS = "SHA256SUMS"
MANIFEST = "manifest.json"
PROVENANCE = ("recorded", "from_logs", "derived_from_commit", "not_recorded")
# The facts every scale benchmark package states (with a value, or not_recorded).
SCALE_FIELDS = [
    "git.commit", "git.release", "git.dirty", "git.pipeline_commit",
    "run.source", "run.event", "run.ci_run_id", "run.ci_run_attempt", "run.ci_job", "run.started_at",
    "runner.os", "runner.kernel", "runner.cpu_model", "runner.cpus", "runner.memory_gb",
    "runner.image", "runner.image_version",
    "limits.duckdb_memory_limit", "limits.duckdb_threads", "limits.watchdog_min_available_mb",
    "versions.python", "versions.packages", "versions.docker", "versions.containers",
    "versions.postgres", "versions.java", "versions.synthea",
    "parameters.factor", "parameters.volumes", "parameters.events_per_row",
    "parameters.change_batch_events", "parameters.as_of", "parameters.synthea",
    "seeds.legacy", "seeds.pbm", "seeds.change_batch", "seeds.synthea", "seeds.synthea_clinician",
    "dataset.legacy_tables", "dataset.pbm_files", "dataset.synthea_ndjson", "dataset.terminology",
    "dataset.fingerprint", "rules_version", "cache.terminology",
]
# Facts added after the first packages: stated by the newer ones, not required of
# the older (the v3.5.0 historical baseline in evidence/ predates them).
SCALE_FIELDS_SINCE = ["parameters.change_batch_clock", "parameters.names", "limits.isolation"]
# Facts that should be equal across the runs of one stage, for them to compare.
SAME_IN_STAGE = [
    "dataset.fingerprint", "rules_version", "parameters.factor", "parameters.volumes",
    "parameters.events_per_row", "parameters.change_batch_clock", "parameters.names", "seeds.legacy", "seeds.pbm",
    "seeds.change_batch", "seeds.synthea", "versions.packages", "versions.containers", "versions.synthea",
    "runner.image", "runner.cpus",
    "runner.memory_gb", "limits.duckdb_memory_limit", "limits.duckdb_threads", "git.pipeline_commit",
]
# Synthea resource types whose content varies between runs with the same seeds
# (docs/write-up.md, Reproducibility): fingerprinted, left out of the dataset's.
SYNTHEA_UNSTABLE = {"CarePlan", "AllergyIntolerance"}
LEGACY_TABLES = ["mbr_mstr", "elig_span", "prv", "clm_hdr", "clm_ln", "pa_req", "mbr_cnsnt"]
# The requirements' packages and what they bring that changes the results.
PACKAGES = ["duckdb", "dbt-core", "dbt-duckdb", "psycopg", "splink", "pyarrow", "pyjwt", "cryptography",
            "pandas", "numpy", "pyyaml", "sqlglot", "altair"]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fact(value, provenance: str, source: str | None = None) -> dict:
    """One fact of the manifest. An unknown one is null and not_recorded."""
    if provenance not in PROVENANCE:
        raise ValueError(f"unknown provenance {provenance!r}")
    if provenance == "not_recorded":
        value = None
    out = {"value": value, "provenance": provenance}
    if source:
        out["source"] = source
    return out


def unknown(reason: str) -> dict:
    return fact(None, "not_recorded", reason)


def run(cmd: list[str], **kwargs) -> str | None:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=120, **kwargs).stdout.strip()
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None


# --- Secrets in logs ---------------------------------------------------------------

SECRET_PATTERNS = [
    # GitHub tokens (classic and fine-grained), JWTs, bearer and basic credentials.
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "[REDACTED:github-token]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[REDACTED:jwt]"),
    (re.compile(r"(?i)\b(authorization:\s*(?:bearer|basic|token))\s+(?!\[REDACTED)[^\s'\"]+"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [REDACTED]"),
    # password=..., secret: ..., client_secret=..., in DSNs, URLs and options.
    (re.compile(r"(?i)\b([a-z_]*(?:password|passwd|secret|api_key|apikey|access_key|private_key))"
                r"(\s*[=:]\s*)(?!\[REDACTED)[^\s'\",;&]+"), r"\1\2[REDACTED]"),
    # user:password@host in URLs.
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+):(?!\[REDACTED\]@)[^/\s@]+@"), r"\1:[REDACTED]@"),
    # PEM blocks.
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "[REDACTED:private-key]"),
]
SECRET_ENV = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|PRIVATE|CREDENTIAL|API_KEY)", re.I)


def sanitize(text: str, env: dict | None = None) -> tuple[str, int]:
    """The text without secrets, and how many were removed: the values of secret
    environment variables (by name), then known shapes of secrets."""
    count = 0
    env = os.environ if env is None else env
    for name, value in env.items():
        if SECRET_ENV.search(name) and value and len(value) >= 8 and value in text:
            count += text.count(value)
            text = text.replace(value, f"[REDACTED:${name}]")
    for pattern, repl in SECRET_PATTERNS:
        text, n = pattern.subn(repl, text)
        count += n
    return text, count


# --- Facts of this machine and run ---------------------------------------------------

def git(*args) -> str | None:
    return run(["git", *args], cwd=ROOT)


def release(commit: str | None = None) -> str | None:
    """The release tag of the commit, if it is one: a run of the workflow on a tag
    names it in GITHUB_REF_NAME (its checkout has no tags)."""
    if os.environ.get("DQ_RELEASE"):
        return os.environ["DQ_RELEASE"]
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_REF_TYPE") == "tag":
        return os.environ.get("GITHUB_REF_NAME")
    return git("describe", "--tags", "--exact-match", commit or "HEAD")


RULE_DIRS = ["models", "tests", "macros", "seeds", "snapshots", "analyses"]
RULE_FILES = ["dbt_project.yml", "packages.yml"]


def rules_version(dbt_dir: Path | None = None) -> str:
    """The version of the rules the figures come from: the SHA-256 of the dbt
    project's definitions as they are on disk (models, tests, macros, seeds and the
    project file, not its profile, target or logs). Equal definitions give the same
    value at any commit, a change to any of them another."""
    dbt_dir = dbt_dir or ROOT / "dbt"
    h = hashlib.sha256()
    files = [dbt_dir / f for f in RULE_FILES if (dbt_dir / f).is_file()]
    for d in RULE_DIRS:
        if (dbt_dir / d).is_dir():
            files += [f for f in (dbt_dir / d).rglob("*") if f.is_file() and "__pycache__" not in f.parts]
    for f in sorted(files, key=lambda p: p.relative_to(dbt_dir).as_posix()):
        h.update(f.relative_to(dbt_dir).as_posix().encode() + b"\0" + sha256_file(f).encode() + b"\n")
    return f"sha256:{h.hexdigest()}"


def packages() -> dict:
    from importlib import metadata
    out = {}
    for name in PACKAGES:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            pass
    return out


def cpu_model() -> str | None:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or None


def container_images(containers: dict[str, str]) -> dict:
    out = {}
    for service, name in containers.items():
        image = run(["docker", "inspect", "--format", "{{.Config.Image}} {{.Image}}", name])
        if image:
            tag, image_id = image.split(" ", 1)
            out[service] = {"image": tag, "id": image_id}
    return out


WALL_CLOCK = "wall clock (rows chosen by Postgres's random(): not repeatable)"


def fixed_clock(as_of: str) -> str:
    """The change batch's clock with --as-of (legacy_db/seed/simulate_changes.py)."""
    return f"fixed: {as_of}T12:00:00 plus one second per event"


def generation_params(name: str) -> dict | None:
    """What a generator wrote about its own run (data/generation/<name>.json, or
    Synthea's data/synthea/settings.json)."""
    path = ROOT / "data" / ("synthea/settings.json" if name == "synthea" else f"generation/{name}.json")
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def environment_facts(containers: dict[str, str]) -> dict:
    """The facts of this machine and run that the run itself records."""
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    commit = os.environ.get("DQ_COMMIT") or git("rev-parse", "HEAD")
    dirty = git("status", "--porcelain", "--untracked-files=no")
    mem = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    java = run(["sh", "-c", "java -version 2>&1 | head -1"])
    synthea = generation_params("synthea")
    f = {
        "git.commit": fact(commit, "recorded", "git rev-parse HEAD: the code checked out (in a pull request, "
                                               "its merge into the base branch)"),
        "git.release": fact(release(), "recorded", "the tag of the commit, if any"),
        "git.dirty": fact(None if dirty is None else bool(dirty), "recorded" if dirty is not None else "not_recorded",
                          "git status: tracked files changed"),
        "git.pipeline_commit": fact(os.environ.get("EVIDENCE_PIPELINE_COMMIT") or commit, "recorded",
                                    "the commit of the pipeline's code (EVIDENCE_PIPELINE_COMMIT when the "
                                    "workflow runs another ref's pipeline with this harness)"),
        "run.source": fact("ci" if in_ci else "local", "recorded"),
        "run.event": fact(os.environ.get("GITHUB_EVENT_NAME"), "recorded") if in_ci else unknown("not in CI"),
        "run.ci_run_id": fact(int(os.environ["GITHUB_RUN_ID"]), "recorded") if in_ci else unknown("not in CI"),
        "run.ci_run_attempt": (fact(int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")), "recorded") if in_ci
                               else unknown("not in CI")),
        "run.ci_job": fact(os.environ.get("GITHUB_JOB"), "recorded") if in_ci else unknown("not in CI"),
        "runner.os": fact(platform.platform(), "recorded", "platform.platform()"),
        "runner.kernel": fact(platform.release(), "recorded"),
        "runner.cpu_model": fact(cpu_model(), "recorded", "/proc/cpuinfo"),
        "runner.cpus": fact(os.cpu_count(), "recorded"),
        "runner.memory_gb": fact(round(mem / 1024 ** 3, 1), "recorded"),
        "runner.image": (fact(os.environ.get("ImageOS"), "recorded", "ImageOS")
                         if os.environ.get("ImageOS") else unknown("not a GitHub-hosted runner")),
        "runner.image_version": (fact(os.environ.get("ImageVersion"), "recorded", "ImageVersion")
                                 if os.environ.get("ImageVersion") else unknown("not a GitHub-hosted runner")),
        "versions.python": fact(platform.python_version(), "recorded"),
        "versions.packages": fact(packages(), "recorded", "importlib.metadata"),
        "versions.docker": fact(run(["docker", "version", "--format", "{{.Server.Version}}"]), "recorded"),
        "versions.containers": fact(container_images(containers), "recorded", "docker inspect"),
        "versions.java": fact(java, "recorded") if java else unknown("java not found"),
        "versions.synthea": (fact(synthea.get("version"), "recorded", "data/synthea/settings.json") if synthea
                             else unknown("Synthea's settings were not written (an older generate_synthea.sh)")),
        "parameters.synthea": (fact({k: v for k, v in synthea.items() if k != "version"}, "recorded",
                                    "data/synthea/settings.json") if synthea
                               else unknown("Synthea's settings were not written")),
        "seeds.synthea": (fact(synthea.get("seed"), "recorded", "data/synthea/settings.json") if synthea
                          else unknown("Synthea's settings were not written")),
        "seeds.synthea_clinician": (fact(synthea.get("clinician_seed"), "recorded", "data/synthea/settings.json")
                                    if synthea else unknown("Synthea's settings were not written")),
        "rules_version": fact(rules_version(), "recorded", "SHA-256 of the dbt project's definitions"),
    }
    key = os.environ.get("EVIDENCE_TERMINOLOGY_CACHE")
    f["cache.terminology"] = (fact(json.loads(key), "recorded", "the workflow's cache step") if key
                              else unknown("not in the scale benchmark workflow"))
    return f


# --- Dataset identity ------------------------------------------------------------------

def lines_digest(path: Path) -> tuple[str, int]:
    """SHA-256 of a file's lines in sorted order (of their digests), so that the
    order a generator writes them in does not change it; and the line count."""
    digests = []
    with path.open("rb") as f:
        for line in f:
            line = line.rstrip(b"\r\n")
            if line:
                digests.append(hashlib.sha256(line).digest())
    digests.sort()
    h = hashlib.sha256()
    for d in digests:
        h.update(d)
    return h.hexdigest(), len(digests)


def legacy_table_digest(container: str, table: str) -> dict:
    """SHA-256 of a legacy table's rows in sorted order (of their md5, in Postgres),
    and its row count, streamed from psql."""
    if not re.fullmatch(r"[a-z_]+", table):
        raise ValueError(table)
    sql = f"COPY (SELECT md5(t::text) AS h FROM {table} t ORDER BY h) TO STDOUT"
    proc = subprocess.Popen(["docker", "exec", container, "psql", "-U", "legacy", "-d", "payer_legacy",
                             "-v", "ON_ERROR_STOP=1", "-Atc", sql], stdout=subprocess.PIPE)
    h, rows = hashlib.sha256(), 0
    for line in proc.stdout:
        h.update(line)
        rows += 1
    if proc.wait() != 0:
        raise RuntimeError(f"could not read {table} from {container}")
    return {"rows": rows, "sha256": h.hexdigest()}


def dataset_facts(legacy: dict, data: Path | None = None) -> dict:
    """The identity of the inputs: the legacy tables as generated (their digests,
    legacy_table_digest, taken before CDC and the change batch), the PBM feed,
    Synthea's NDJSON and the code system releases."""
    data = data or ROOT / "data"
    pbm = {f.name: {"bytes": f.stat().st_size, "sha256": sha256_file(f)}
           for f in sorted((data / "pbm").glob("*")) if f.is_file()}
    synthea = {}
    for f in sorted((data / "synthea" / "fhir").glob("*.ndjson")):
        digest, lines = lines_digest(f)
        synthea[f.name] = {"lines": lines, "sorted_lines_sha256": digest,
                           "stable": f.name.split(".")[0] not in SYNTHEA_UNSTABLE}
    terminology = {}
    for f in sorted((data / "terminology").glob("*.zip")):
        modified = f.with_suffix(".modified")
        terminology[f.name] = {"bytes": f.stat().st_size, "sha256": sha256_file(f),
                               "last_modified": modified.read_text().strip() if modified.is_file() else None}
    return {
        "dataset.legacy_tables": fact(legacy, "recorded", "rows in sorted order of their md5, after the seed "
                                                          "(untimed)"),
        "dataset.pbm_files": fact(pbm, "recorded"),
        "dataset.synthea_ndjson": fact(synthea, "recorded", "lines in sorted order; stable=false: varies "
                                                            "between runs with the same seeds"),
        "dataset.terminology": fact(terminology, "recorded"),
        "dataset.fingerprint": fact(dataset_fingerprint(legacy, pbm, synthea, terminology), "recorded",
                                    "SHA-256 over the stable parts of the four above"),
    }


def dataset_fingerprint(legacy: dict, pbm: dict, synthea: dict, terminology: dict) -> str:
    stable = {"legacy": {t: v["sha256"] for t, v in legacy.items()},
              "pbm": {n: v["sha256"] for n, v in pbm.items()},
              "synthea": {n: v["sorted_lines_sha256"] for n, v in synthea.items() if v["stable"]},
              "terminology": {n: v["sha256"] for n, v in terminology.items()}}
    return "sha256:" + sha256_bytes(json.dumps(stable, sort_keys=True).encode())


# --- Writing and checking a package ------------------------------------------------------

def write_sums(pkg: Path) -> None:
    # Every file but this SHA256SUMS (a nested package's is listed too).
    files = sorted(n for n in (p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()) if n != SUMS)
    (pkg / SUMS).write_text("".join(f"{sha256_file(pkg / f)}  {f}\n" for f in files))


def write_package(pkg: Path, manifest: dict, results: dict[str, Path | bytes | str],
                  logs: dict[str, Path | str], reproduce: str, limitations: list[str]) -> dict:
    """Writes a package: the manifest, the results (name -> file or content), the
    logs (sanitized), the reproduction steps, the limitations and SHA256SUMS."""
    shutil.rmtree(pkg, ignore_errors=True)
    (pkg / "results").mkdir(parents=True)
    (pkg / "logs").mkdir()
    for name, src in sorted(results.items()):
        dest = pkg / "results" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(src, Path):
            shutil.copyfile(src, dest)
        else:
            dest.write_bytes(src if isinstance(src, bytes) else src.encode())
    redacted = {}
    for name, src in sorted(logs.items()):
        text = src.read_text(errors="replace") if isinstance(src, Path) else src
        clean, n = sanitize(text)
        (pkg / "logs" / name).write_text(clean)
        if n:
            redacted[name] = n
    manifest = {**manifest, "format": FORMAT,
                "logs_redactions": redacted,
                "files": {"results": sorted(results), "logs": sorted(logs)}}
    (pkg / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    (pkg / "REPRODUCE.md").write_text(reproduce.rstrip() + "\n")
    (pkg / "LIMITATIONS.md").write_text("# Limitations\n\n" + "".join(f"- {x}\n" for x in limitations))
    write_sums(pkg)
    return manifest


def read_sums(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not m:
            raise ValueError(f"{path}: malformed line {line!r}")
        out[m.group(2)] = m.group(1)
    return out


def verify(pkg: Path) -> list[str]:
    """The problems of a package: its files against SHA256SUMS (missing, changed,
    unlisted), the manifest's facts (missing, unknown provenance, a value on an
    unknown fact), and each nested package in turn."""
    problems = []
    if not (pkg / SUMS).is_file():
        return [f"{pkg}: no {SUMS}"]
    try:
        listed = read_sums(pkg / SUMS)
    except ValueError as e:
        return [str(e)]
    present = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()} - {SUMS}
    for name in sorted(set(listed) - present):
        problems.append(f"{pkg}: {name} is listed but missing")
    for name in sorted(present - set(listed)):
        problems.append(f"{pkg}: {name} is not listed in {SUMS}")
    for name in sorted(set(listed) & present):
        if sha256_file(pkg / name) != listed[name]:
            problems.append(f"{pkg}: {name} does not match its SHA-256")
    try:
        manifest = json.loads((pkg / MANIFEST).read_text())
    except (OSError, ValueError):
        return problems + [f"{pkg}: no readable {MANIFEST}"]
    if manifest.get("format") != FORMAT:
        problems.append(f"{pkg}: format {manifest.get('format')!r}, expected {FORMAT!r}")
    facts = manifest.get("facts", {})
    required = SCALE_FIELDS if manifest.get("kind") == "scale-benchmark" else []
    for name in required:
        if name not in facts:
            problems.append(f"{pkg}: fact {name} missing")
    for name, f in facts.items():
        if not isinstance(f, dict) or f.get("provenance") not in PROVENANCE:
            problems.append(f"{pkg}: fact {name} has no known provenance")
        elif f["provenance"] == "not_recorded" and f.get("value") is not None:
            problems.append(f"{pkg}: fact {name} is not recorded but has a value")
    for sub in sorted(p.parent for p in pkg.glob(f"*/{MANIFEST}")):
        problems += verify(sub)
    return problems


# --- Comparing packages -------------------------------------------------------------------

def scale_packages(root: Path) -> list[Path]:
    """The scale benchmark packages under root (a package itself, a campaign or a
    directory of either)."""
    found = []
    for m in sorted(root.rglob(MANIFEST)):
        try:
            if json.loads(m.read_text()).get("kind") == "scale-benchmark":
                found.append(m.parent)
        except ValueError:
            pass
    return found


def value(manifest: dict, name: str):
    return manifest.get("facts", {}).get(name, {}).get("value")


def summarize(values: list[float]) -> dict:
    return {"n": len(values), "median": round(statistics.median(values), 2),
            "min": round(min(values), 2), "max": round(max(values), 2)}


def compare(packages: list[Path]) -> dict:
    """Per stage and scenario: each step's time and peak memory over its runs
    (median, min, max) and the facts that differ between those runs."""
    groups = {}
    for pkg in packages:
        manifest = json.loads((pkg / MANIFEST).read_text())
        bench = json.loads((pkg / "results" / "benchmark.json").read_text())
        key = (manifest.get("stage") or "unlabelled", bench["scenario"])
        groups.setdefault(key, []).append((pkg, manifest, bench))
    out = []
    for (stage, scenario), runs in sorted(groups.items(), key=lambda kv: (kv[0][0], int(kv[0][1].rstrip("x")))):
        steps = {}
        for _, _, bench in runs:
            for s in bench["steps"]:
                steps.setdefault(s["step"], {"seconds": [], "peak_rss_mb": []})
                steps[s["step"]]["seconds"].append(s["seconds"])
                steps[s["step"]]["peak_rss_mb"].append(s["peak_rss_mb"])
        differ = {}
        for name in SAME_IN_STAGE:
            seen = {json.dumps(value(m, name), sort_keys=True) for _, m, _ in runs}
            provenances = {m.get("facts", {}).get(name, {}).get("provenance") for _, m, _ in runs}
            if len(seen) > 1:
                differ[name] = "differs between the runs"
            elif len(runs) > 1 and provenances & {"not_recorded"}:
                differ[name] = "not recorded: equality not established"
        out.append({
            "stage": stage, "scenario": scenario,
            "runs": [{"package": str(p), "ci_run_id": value(m, "run.ci_run_id"), "commit": value(m, "git.commit"),
                      "total_seconds": b["total_seconds"]} for p, m, b in runs],
            "total_seconds": summarize([b["total_seconds"] for _, _, b in runs]),
            "steps": {k: {"seconds": summarize(v["seconds"]), "peak_rss_mb": summarize(v["peak_rss_mb"])}
                      for k, v in steps.items()},
            "facts_not_equal": differ,
        })
    return {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "groups": out}


def compare_markdown(result: dict) -> str:
    lines = []
    for g in result["groups"]:
        t = g["total_seconds"]
        lines += [f"### {g['stage']}, {g['scenario']} (n = {t['n']})", "",
                  "| Step | Median (s) | Min–max (s) | Median peak RSS (MB) |", "|---|---:|---:|---:|"]
        for step, s in g["steps"].items():
            lines.append(f"| {step} | {s['seconds']['median']:,.1f} | {s['seconds']['min']:,.1f}–"
                         f"{s['seconds']['max']:,.1f} | {s['peak_rss_mb']['median']:,.0f} |")
        lines.append(f"| total | {t['median']:,.1f} | {t['min']:,.1f}–{t['max']:,.1f} | |")
        lines.append("")
        if g["facts_not_equal"]:
            lines.append("Facts not equal across the runs: " + "; ".join(
                f"`{k}` ({v})" for k, v in g["facts_not_equal"].items()) + ".")
            lines.append("")
    return "\n".join(lines)


# --- A campaign: the packages of one workflow run, with the jobs' logs ----------------------

def campaign(src: Path, dest: Path, job_logs: dict[str, str], stage: str | None) -> list[str]:
    """Gathers the scale benchmark packages under src (the downloaded artifacts)
    into dest/<scenario>/, each unchanged and still verifiable, with the jobs' logs
    (sanitized), the comparison and SHA256SUMS over all of it."""
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    problems, scenarios = [], []
    for pkg in scale_packages(src):
        problems += verify(pkg)
        manifest = json.loads((pkg / MANIFEST).read_text())
        scenario = manifest["scenario"]
        if (dest / scenario).exists():
            problems.append(f"{pkg}: a second package of scenario {scenario}")
            continue
        shutil.copytree(pkg, dest / scenario)
        scenarios.append(scenario)
    logs = {}
    (dest / "logs").mkdir()
    for name, text in sorted(job_logs.items()):
        clean, n = sanitize(text)
        (dest / "logs" / name).write_text(clean)
        logs[name] = n
    result = compare(scale_packages(dest))
    (dest / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    (dest / "comparison.md").write_text(compare_markdown(result) + "\n")
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    manifest = {"format": FORMAT, "kind": "campaign", "stage": stage, "scenarios": sorted(scenarios),
                "ci_run_id": int(os.environ["GITHUB_RUN_ID"]) if in_ci else None,
                "logs_redactions": {k: v for k, v in logs.items() if v},
                "facts": {}, "problems_found": problems}
    (dest / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    write_sums(dest)
    return problems


def github_job_logs(run_id: int, name_prefix: str = "benchmark") -> dict[str, str]:
    """The logs of a run's jobs whose name starts with name_prefix, by job name."""
    import quality_history as qh
    repo, tok = qh.repository(), qh.token()
    if not (repo and tok):
        return {}
    gh = qh.GitHub(repo, tok)
    jobs = gh.json(f"actions/runs/{run_id}/jobs?per_page=100")["jobs"]
    out = {}
    for job in jobs:
        if not job["name"].startswith(name_prefix):
            continue
        try:
            # A redirect to a signed URL, fetched without the token (as artifacts).
            r = gh._get(f"{qh.API}/repos/{gh.repo}/actions/jobs/{job['id']}/logs")
            location = r.headers.get("Location")
            r.close()
            if not location:
                raise RuntimeError("no download location")
            with urllib.request.urlopen(location, timeout=120) as resp:
                out[re.sub(r"[^A-Za-z0-9._-]+", "-", job["name"]).strip("-") + ".log"] = resp.read().decode(
                    errors="replace")
        except Exception as e:  # noqa: BLE001 - expired or unavailable logs are recorded as such
            print(f"  job {job['name']}: no log ({e})")
    return out


# --- Packages for an earlier run (from its artifacts and logs) -----------------------------

def log_facts(log: str) -> dict:
    """The facts a job log of the scale benchmark establishes."""
    out = {}
    # A pull request's run checks out the merge of its head into the base branch.
    m = re.search(r"([0-9a-f]{40}) -> pull/\d+/merge", log)
    if m:
        out["git.commit"] = fact(m.group(1), "from_logs", "job log, checkout (the pull request's merge commit)")
    m = re.search(r"##\[group\]Operating System\s*\n((?:[^\n]*\n){1,4}?)[^\n]*##\[endgroup\]", log)
    if m:
        words = [line.split("Z ", 1)[-1].strip() for line in m.group(1).splitlines()]
        out["runner.os"] = fact(" ".join(w for w in words if w), "from_logs", "job log, Set up job")
    m = re.search(r"Successfully set up CPython \((3\.\d+\.\d+)\)", log)
    if m:
        out["versions.python"] = fact(m.group(1), "from_logs", "job log, setup-python")
    m = re.search(r"Image: (\S+)", log)
    if m:
        out["runner.image"] = fact(m.group(1), "from_logs", "job log, Set up job")
        v = re.search(r"Image: \S+\s*\n[^\n]*Version: (\S+)", log)
        if v:
            out["runner.image_version"] = fact(v.group(1), "from_logs", "job log, Set up job")
    # The Runner step prints nproc, free -m and df -h.
    m = re.search(r"##\[group\]Run nproc.*?##\[endgroup\]\s*\n[^\n]*?Z (\d+)\s*\n[^\n]*?Z\s+total[^\n]*\n"
                  r"[^\n]*?Z Mem:\s+(\d+)", log, re.S)
    if m:
        out["runner.cpus"] = fact(int(m.group(1)), "from_logs", "job log, Runner step (nproc)")
        out["runner.memory_gb"] = fact(round(int(m.group(2)) / 1024, 1), "from_logs", "job log, Runner step (free -m)")
    m = re.search(r"Cache restored from key: (terminology-\S+)", log)
    if m:
        out["cache.terminology"] = fact({"key": m.group(1), "hit": True}, "from_logs", "job log, cache step")
    elif re.search(r"Cache not found for input keys: (terminology-\S+)", log):
        k = re.search(r"Cache not found for input keys: (terminology-\S+)", log).group(1)
        out["cache.terminology"] = fact({"key": k, "hit": False}, "from_logs", "job log, cache step")
    m = re.search(r"Successfully installed ([^\n]+)", log)
    if m:
        installed = dict(x.rsplit("-", 1) for x in m.group(1).split() if "-" in x)
        wanted = {p: installed.get(p) or installed.get(p.replace("-", "_")) for p in PACKAGES}
        out["versions.packages"] = fact({k: v for k, v in wanted.items() if v}, "from_logs",
                                        "job log, pip install (Successfully installed)")
    m = re.search(r'openjdk version "([^"]+)"', log) or re.search(r"Java (\d+\.\d+\.\d+\S*)", log)
    if m:
        out["versions.java"] = fact(m.group(1), "from_logs", "job log, setup-java")
    return out


def commit_facts(commit: str) -> dict:
    """What the code at a commit implies, when the run did not record it: pinned
    versions, the generators' default seeds and reference dates, the rules."""
    def show(path):
        return git("show", f"{commit}:{path}")

    out = {}
    req = show("requirements.txt") or ""
    pins = dict(re.findall(r"^([A-Za-z0-9_.-]+)==(\S+)", req, re.M))
    if pins:
        out["versions.packages"] = fact({k: v for k, v in pins.items() if k in PACKAGES}, "derived_from_commit",
                                        "requirements.txt pins (not the installed versions)")
    gen = show("legacy_db/seed/generate_legacy_data.py") or ""
    m = re.search(r'"--seed", type=int, default=(\d+)', gen)
    if m:
        out["seeds.legacy"] = fact(int(m.group(1)), "derived_from_commit", "generate_legacy_data.py default")
    m = re.search(r"DEFAULT_AS_OF = date\((\d+), (\d+), (\d+)\)", gen)
    if m:
        out["parameters.as_of"] = fact(f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}",
                                       "derived_from_commit", "generate_legacy_data.py DEFAULT_AS_OF")
    pbm = show("scripts/generate_pbm_feed.py") or ""
    m = re.search(r'"--seed", type=int, default=(\d+)', pbm)
    if m:
        out["seeds.pbm"] = fact(int(m.group(1)), "derived_from_commit", "generate_pbm_feed.py default")
    syn = show("scripts/generate_synthea.sh") or ""
    s = dict(re.findall(r'^([A-Z_]+)="\$\{\1:-([^}]*)\}"', syn, re.M))
    if s:
        out["versions.synthea"] = fact(s.get("SYNTHEA_VERSION"), "derived_from_commit", "generate_synthea.sh")
        out["seeds.synthea"] = fact(int(s["SEED"]), "derived_from_commit", "generate_synthea.sh")
        out["seeds.synthea_clinician"] = fact(int(s["SEED"]), "derived_from_commit",
                                              "generate_synthea.sh (CLINICIAN_SEED defaults to SEED)")
        # Pinned since item 13.2; before it, the machine's zone, which no script states.
        zone = re.search(r'^GENERATION_TIMEZONE="([^"]+)"', syn, re.M)
        out["parameters.synthea"] = fact({"population": int(s["POPULATION"]), "reference_date": s["REFERENCE_DATE"],
                                          "state": s.get("STATE"), "city": s.get("CITY"),
                                          **({"timezone": zone.group(1)} if zone else {})},
                                         "derived_from_commit",
                                         "generate_synthea.sh: of data generated at this commit, not of older data in use")
    compose = show("docker-compose.yml") or ""
    images = dict(re.findall(r"^  ([a-z-]+):\n(?:    (?!image:).*\n)*?    image: (\S+)", compose, re.M))
    if images:
        out["versions.containers"] = fact({k: {"image": v, "id": None} for k, v in images.items()
                                           if k in ("legacy-db", "lakehouse-catalog")},
                                          "derived_from_commit", "docker-compose.yml image names (no image ids)")
    with tempfile.TemporaryDirectory() as tmp:
        if run(["sh", "-c", f"git archive {commit} dbt | tar -x -C {tmp}"], cwd=ROOT) is not None:
            out["rules_version"] = fact(rules_version(Path(tmp) / "dbt"), "derived_from_commit",
                                        "SHA-256 of the dbt project's definitions at the commit")
    return out


def from_run(run_id: int, dest: Path, stage: str | None) -> list[Path]:
    """Packages for an earlier scale benchmark run, one per scale factor it
    finished, from its archived artifacts (the quality-history branch, else
    GitHub) and its job logs (while GitHub keeps them)."""
    import quality_archive as qa
    import quality_history as qh
    arch = qa.ARCHIVE_DIR / "scale" / str(run_id)
    if (arch / qa.RUN_FILE).is_file():
        meta = json.loads((arch / qa.RUN_FILE).read_text())
        run_info = meta["run"]
        zips = {a["name"]: (arch / a["file"]).read_bytes() for a in meta["artifacts"] if a.get("archived")}
        where = f"the archive branch, scale/{run_id}/"
    else:
        repo, tok = qh.repository(), qh.token()
        gh = qh.GitHub(repo, tok)
        run_info = gh.json(f"actions/runs/{run_id}")
        found = qh.artifacts(gh, run_info)
        zips = {n: gh.download(found[n]["id"]) for n in qh.scale_artifact_names(found)}
        where = "GitHub's artifacts"
    logs = github_job_logs(run_id)
    made = []
    for artifact, data in sorted(zips.items()):
        if not (artifact == qh.SCALE_ARTIFACT or artifact.startswith(qh.SCALE_ARTIFACT + "-")):
            continue
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        for bench_name in sorted(n for n in names if re.fullmatch(r"(?:.*/)?\d+x/benchmark\.json", n)):
            base = bench_name.rsplit("/", 1)[0]
            prefix = bench_name[: -len("benchmark.json")]
            bench = json.loads(z.read(bench_name))
            scenario = bench["scenario"]
            job_name = next((n for n in logs if n.endswith(f"{scenario}.log")), None)
            if job_name is None and len(logs) == 1:
                job_name = next(iter(logs))
            job_log = logs.get(job_name)
            from_logs = log_facts(job_log) if job_log else {}
            # The code the run checked out: a pull request's merge commit (from its
            # log), else the run's commit.
            code = (from_logs.get("git.commit") or {}).get("value") or run_info["head_sha"]
            if git("cat-file", "-e", f"{code}^{{commit}}") is None:
                git("fetch", "--quiet", "origin", code)
            facts = historical_facts(run_info, bench, commit_facts(code), from_logs)
            if job_name:
                facts["run.ci_job"] = fact(job_name.removesuffix(".log"), "recorded", "GitHub's jobs of the run")
            results = {"benchmark.json": json.dumps(bench, indent=2) + "\n"}
            for extra in ("dbt_run_results.json", "candidate_pairs.json", "cdc_reconcile.json"):
                if prefix + extra in names:
                    results[extra] = z.read(prefix + extra)
            snap_root = base.rsplit("/", 1)[0] + "/" if "/" in base else ""
            snap = f"{snap_root}quality_snapshot_{scenario}.json"
            if snap in names:
                results["snapshot.json"] = z.read(snap)
            step_logs = {n[len(prefix + "logs/"):]: z.read(n).decode(errors="replace") for n in names
                         if n.startswith(prefix + "logs/") and n.endswith(".log")}
            if job_log:
                step_logs["job.log"] = job_log
            manifest = {"kind": "scale-benchmark", "scenario": scenario, "stage": stage,
                        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "built_from": f"run {run_id}: {where}, artifact {artifact}"
                                      + (", job logs from GitHub" if job_log else ", no job log (expired or "
                                                                                  "unavailable)"),
                        "facts": facts}
            pkg = dest / f"{run_id}-{scenario}"
            write_package(pkg, manifest, results, step_logs, reproduce_text(facts, scenario, historical=True),
                          historical_limitations(facts, job_log is not None))
            made.append(pkg)
    return made


def historical_facts(run_info: dict, bench: dict, from_commit: dict, from_logs: dict) -> dict:
    """The facts of an earlier run: what its artifacts recorded, then its logs,
    then its commit; the rest not recorded."""
    machine = bench.get("machine", {})
    f = {name: unknown("not recorded by the run, nor in its logs or code") for name in SCALE_FIELDS}
    f.update(from_commit)
    f.update(from_logs)   # observed in the run beats implied by the code
    pr_merge = from_logs.get("git.commit")
    commit = pr_merge or fact(run_info["head_sha"], "recorded", "GitHub's run (head_sha), checked out by a "
                                                                f"{run_info.get('event')} run")
    f.update({
        "git.commit": commit,
        "git.pipeline_commit": commit,
        "git.dirty": fact(False, "derived_from_commit", "a CI checkout of the commit"),
        "run.source": fact("ci", "recorded", "GitHub's run"),
        "run.event": fact(run_info.get("event"), "recorded", "GitHub's run"),
        "run.ci_run_id": fact(run_info["id"], "recorded", "GitHub's run"),
        "run.ci_run_attempt": fact(run_info.get("run_attempt"), "recorded", "GitHub's run"),
        "run.started_at": fact(bench.get("started_at"), "recorded", "benchmark.json"),
        "parameters.factor": fact(bench["factor"], "recorded", "benchmark.json"),
        "parameters.volumes": fact(bench["volumes"], "recorded", "benchmark.json"),
        "parameters.change_batch_events": fact(bench["change_batch_events"], "recorded", "benchmark.json"),
    })
    rel = git("describe", "--tags", "--exact-match", commit["value"])
    f["git.release"] = fact(rel, "derived_from_commit", "the tag of the commit, if any (git describe)")
    if "cpus" in machine:
        f["runner.cpus"] = fact(machine["cpus"], "recorded", "benchmark.json machine")
    if "memory_gb" in machine:
        f["runner.memory_gb"] = fact(machine["memory_gb"], "recorded", "benchmark.json machine")
    if "duckdb_memory_limit" in machine:
        f["limits.duckdb_memory_limit"] = fact(machine["duckdb_memory_limit"], "recorded", "benchmark.json machine")
    if "duckdb_threads" in machine:
        f["limits.duckdb_threads"] = fact(machine["duckdb_threads"], "recorded", "benchmark.json machine")
    if bench.get("volumes"):
        rows = sum(bench["volumes"][k] for k in ("members", "claims", "prior-auths"))
        f["parameters.events_per_row"] = fact(round(bench["change_batch_events"] / rows, 6), "recorded",
                                              "benchmark.json: change_batch_events over the rows it scales")
    f["seeds.change_batch"] = fact(42, "derived_from_commit", "scale_benchmark.py passes --seed 42 to the simulator")
    f["parameters.change_batch_clock"] = (
        fact(fixed_clock(bench["change_batch_as_of"]), "recorded", "benchmark.json") if bench.get("change_batch_as_of")
        else fact(WALL_CLOCK, "derived_from_commit", "scale_benchmark.py passes the simulator no --as-of"))
    return f


def reproduce_text(facts: dict, scenario: str, historical: bool = False) -> str:
    commit = facts["git.commit"]["value"]
    pipeline = facts["git.pipeline_commit"]["value"]
    factor = scenario.rstrip("x")
    lines = ["# Reproduce", "",
             "From a clone of the repository, on a machine with Docker, Java 17 and Python 3.12:", "", "```sh",
             f"git checkout {commit}"]
    if pipeline and pipeline != commit:
        lines += [f"# the pipeline's code of {pipeline}, with this commit's harness (as the workflow does):",
                  f"git checkout {pipeline} -- dbt ingestion legacy_db fhir docker-compose.yml requirements.txt "
                  "scripts/generate_pbm_feed.py scripts/cdc_reconcile.py"]
    lines += ["pip install -r requirements.txt", "make synthea", f"make scale SCALE={factor}", "```", "",
              "On GitHub: Actions > Scale benchmark > Run workflow, with the scale factor "
              f"`{factor}`" + (f" and the pipeline ref `{pipeline}`" if pipeline and pipeline != commit else "")
              + ", on the same runner type (`ubuntu-24.04`).", "",
              "The dataset is the same when `dataset.fingerprint` in manifest.json is (it covers the legacy "
              "tables as generated, the PBM feed, Synthea's stable resource types and the code system "
              "releases). The NDC directory is downloaded weekly: to use the same one, run in the same ISO "
              "week or pass the workflow's `terminology_week`, while its cache lasts."]
    if historical:
        lines += ["", "This package was built after the run, from its artifacts and logs: see LIMITATIONS.md "
                      "for what could not be established."]
    return "\n".join(lines)


COMMON_LIMITATIONS = [
    "Timings depend on the machine: GitHub's runners of one type vary between jobs (CPU model, neighbours); "
    "compare medians of repeated runs on the same runner type, not single runs.",
    "The change batch picks rows with Postgres's random() and stamps them with the time it runs, so the "
    "data after it differs between runs; the dataset fingerprint covers the data before it.",
    "Synthea's CarePlan and AllergyIntolerance vary between runs with the same seeds; they are fingerprinted "
    "but left out of the dataset fingerprint (no model reads them).",
    "The NDC directory has no release to pin: it is the week's download (its Last-Modified is recorded).",
    "Peak memory is the largest resident set of each step's process tree (wait4), not the containers' "
    "(sampled once a second by docker stats).",
]


def historical_limitations(facts: dict, have_log: bool) -> list[str]:
    missing = sorted(k for k, v in facts.items() if v["provenance"] == "not_recorded")
    derived = sorted(k for k, v in facts.items() if v["provenance"] == "derived_from_commit")
    out = ["Built after the run from its artifacts" + (" and job log" if have_log else "")
           + "; facts the run did not record are marked in manifest.json, never reconstructed."]
    if derived:
        out.append("Implied by the code at the commit, not observed in the run: " + ", ".join(derived) + ".")
    if missing:
        out.append("Not recorded: " + ", ".join(missing) + ".")
    if not have_log:
        out.append("No job log: GitHub no longer had it, so the runner's image and the installed versions "
                   "are not known.")
    return out + COMMON_LIMITATIONS


# --- Self-test ------------------------------------------------------------------------------

def selftest() -> None:
    failures = []

    def expect(name, ok):
        print(f"  {'ok  ' if ok else 'FAIL'} {name}")
        if not ok:
            failures.append(name)

    env = {"GITHUB_TOKEN": "ghs_" + "a" * 36, "MY_PASSWORD": "hunter2hunter2", "HOME": "/home/runner"}
    text = ("token ghs_" + "a" * 36 + " and ghp_" + "b" * 36 + "\npassword=legacy host=x\n"
            "Authorization: Bearer abc.def.ghi\npostgresql://u:pw123@db/x\n"
            "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0aaaa.c2lnbmF0dXJlc2ln\nMY_PASSWORD is hunter2hunter2\n"
            "home /home/runner stays\n")
    clean, n = sanitize(text, env)
    expect("sanitize removes tokens, passwords, bearer, URL credentials, JWTs and secret env values",
           all(s not in clean for s in ("a" * 36, "b" * 36, "legacy host", "abc.def.ghi", "pw123", "eyJhbGci",
                                        "hunter2")) and n >= 7)
    expect("sanitize keeps what is not a secret", "home /home/runner stays" in clean and "host=x" in clean)
    expect("sanitize leaves clean text unchanged", sanitize("dbt build: 120 s\n", env) == ("dbt build: 120 s\n", 0))
    expect("sanitizing twice changes nothing more", sanitize(clean, env)[1] == 0)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        f = tmp / "a.ndjson"
        f.write_text('{"b":2}\n{"a":1}\n')
        g = tmp / "b.ndjson"
        g.write_text('{"a":1}\n{"b":2}\n\n')
        expect("line digests ignore the order of lines and blank lines", lines_digest(f) == lines_digest(g))
        g.write_text('{"a":1}\n{"b":3}\n')
        expect("line digests see a changed line", lines_digest(f) != lines_digest(g))

        dbt = tmp / "dbt"
        (dbt / "models").mkdir(parents=True)
        (dbt / "dbt_project.yml").write_text("name: x\n")
        (dbt / "models" / "m.sql").write_text("select 1\n")
        (dbt / "target").mkdir()
        (dbt / "target" / "run_results.json").write_text("{}")
        v1 = rules_version(dbt)
        (dbt / "target" / "run_results.json").write_text('{"x": 1}')
        (dbt / "profiles.yml").write_text("memory: 1\n")
        expect("rules version ignores target and profile", rules_version(dbt) == v1)
        (dbt / "models" / "m.sql").write_text("select 2\n")
        expect("rules version changes with a model", rules_version(dbt) != v1)

        facts = {n: unknown("test") for n in SCALE_FIELDS}
        facts["git.commit"] = fact("abc", "recorded")
        facts["git.pipeline_commit"] = fact("abc", "recorded")
        bench = {"scenario": "1x", "factor": 1, "total_seconds": 10.0, "steps": [
            {"step": "seed", "seconds": 4.0, "peak_rss_mb": 100.0},
            {"step": "dbt_build", "seconds": 6.0, "peak_rss_mb": 900.0}]}
        manifest = {"kind": "scale-benchmark", "scenario": "1x", "stage": "test", "facts": facts}
        pkg = tmp / "pkg"
        write_package(pkg, manifest, {"benchmark.json": json.dumps(bench)},
                      {"seed.log": "password=legacy\nrows 5000\n"}, reproduce_text(facts, "1x"), COMMON_LIMITATIONS)
        expect("a written package verifies", verify(pkg) == [])
        expect("its logs are sanitized and the redactions counted",
               "legacy" not in (pkg / "logs" / "seed.log").read_text()
               and json.loads((pkg / MANIFEST).read_text())["logs_redactions"] == {"seed.log": 1})
        r = subprocess.run(["sha256sum", "-c", "--quiet", SUMS], cwd=pkg, capture_output=True)
        expect("SHA256SUMS is readable by sha256sum -c", r.returncode == 0)

        def broken(change):
            bad = tmp / "bad"
            shutil.rmtree(bad, ignore_errors=True)
            shutil.copytree(pkg, bad)
            change(bad)
            return verify(bad)

        expect("a changed file fails",
               any("does not match" in p for p in broken(lambda d: (d / "results" / "benchmark.json")
                                                         .write_text("{}"))))
        expect("a removed file fails",
               any("missing" in p for p in broken(lambda d: (d / "logs" / "seed.log").unlink())))
        expect("an added, unlisted file fails",
               any("not listed" in p for p in broken(lambda d: (d / "results" / "extra.json").write_text("{}"))))
        expect("no SHA256SUMS fails", any("no SHA256SUMS" in p for p in broken(lambda d: (d / SUMS).unlink())))

        def edit_manifest(d, fn):
            m = json.loads((d / MANIFEST).read_text())
            fn(m)
            (d / MANIFEST).write_text(json.dumps(m))
            write_sums(d)

        expect("a missing fact fails, even with the sums rewritten",
               any("fact seeds.legacy missing" in p for p in broken(
                   lambda d: edit_manifest(d, lambda m: m["facts"].pop("seeds.legacy")))))
        expect("an unknown provenance fails", any("no known provenance" in p for p in broken(
            lambda d: edit_manifest(d, lambda m: m["facts"].update({"seeds.pbm": {"value": 1, "provenance": "guess"}})))))
        expect("a value on a not recorded fact fails", any("not recorded but has a value" in p for p in broken(
            lambda d: edit_manifest(d, lambda m: m["facts"].update(
                {"seeds.pbm": {"value": 42, "provenance": "not_recorded"}})))))
        expect("fact() drops the value of a not recorded fact", fact(42, "not_recorded")["value"] is None)

        # Three runs of one stage, one with another dataset: medians, ranges, the difference.
        pkgs = []
        for i, (secs, fp) in enumerate([(6.0, "x"), (9.0, "x"), (7.0, "y")]):
            fs = dict(facts)
            fs["dataset.fingerprint"] = fact(fp, "recorded")
            b = dict(bench, total_seconds=4.0 + secs, steps=[bench["steps"][0], dict(bench["steps"][1], seconds=secs)])
            p = tmp / f"run{i}"
            write_package(p, dict(manifest, facts=fs), {"benchmark.json": json.dumps(b)}, {}, "", [])
            pkgs.append(p)
        c = compare(pkgs)["groups"]
        expect("compare: one group per stage and scenario", len(c) == 1 and c[0]["total_seconds"]["n"] == 3)
        expect("compare: median and range", c[0]["steps"]["dbt_build"]["seconds"] == {"n": 3, "median": 7.0,
                                                                                     "min": 6.0, "max": 9.0})
        expect("compare: a dataset that differs within a stage is reported",
               c[0]["facts_not_equal"].get("dataset.fingerprint") == "differs between the runs")
        expect("compare: a fact not recorded is reported as not established",
               c[0]["facts_not_equal"].get("seeds.legacy", "").startswith("not recorded"))

        src = tmp / "artifacts"
        shutil.copytree(pkg, src / "scale-results-1x" / "1x" / "evidence")
        camp = tmp / "campaign"
        problems = campaign(src, camp, {"benchmark-1x.log": "x-access-token ghs_" + "c" * 36 + "\n"}, "test")
        expect("a campaign verifies, its packages nested", verify(camp) == [] and problems == []
               and len(scale_packages(camp)) >= 1)
        expect("a campaign's job logs are sanitized", "c" * 36 not in (camp / "logs" / "benchmark-1x.log").read_text())
        nested = scale_packages(camp)[0]
        (nested / "results" / "benchmark.json").write_text("{}")
        expect("a changed file in a nested package fails the campaign",
               any("does not match" in p for p in verify(camp)))

    log = ("2026-11-14T10:00:00.0Z ##[group]Operating System\n2026-11-14T10:00:00.0Z Ubuntu\n"
           "2026-11-14T10:00:00.0Z 24.04.5\n2026-11-14T10:00:00.0Z LTS\n2026-11-14T10:00:00.0Z ##[endgroup]\n"
           "2026-11-14T10:00:00.0Z  * [new ref]         " + "d" * 40 + " -> pull/28/merge\n"
           "2026-11-14T10:00:00.0Z Successfully set up CPython (3.12.16)\n"
           "2026-11-14T10:00:00.1Z Image: ubuntu-24.04\n2026-11-14T10:00:00.2Z Version: 20261109.1\n"
           "2026-11-14T10:01:00.0Z ##[group]Run nproc\n2026-11-14T10:01:00.0Z nproc\n"
           "2026-11-14T10:01:00.0Z ##[endgroup]\n2026-11-14T10:01:00.1Z 4\n"
           "2026-11-14T10:01:00.2Z                total        used\n2026-11-14T10:01:00.3Z Mem:           15995 \n"
           "2026-11-14T10:00:30.0Z Cache restored from key: terminology-abc-2026-46\n"
           "2026-11-14T10:00:40.0Z Successfully installed duckdb-1.5.6 dbt-core-1.12.5 splink-5.0.0\n")
    lf = log_facts(log)
    expect("log facts: image, version, cpus, memory, cache key, installed versions",
           lf.get("runner.image", {}).get("value") == "ubuntu-24.04"
           and lf.get("runner.image_version", {}).get("value") == "20261109.1"
           and lf.get("runner.cpus", {}).get("value") == 4 and lf.get("runner.memory_gb", {}).get("value") == 15.6
           and lf.get("cache.terminology", {}).get("value") == {"key": "terminology-abc-2026-46", "hit": True}
           and lf.get("versions.packages", {}).get("value") == {"duckdb": "1.5.6", "dbt-core": "1.12.5",
                                                                 "splink": "5.0.0"}
           and lf.get("runner.os", {}).get("value") == "Ubuntu 24.04.5 LTS"
           and lf.get("versions.python", {}).get("value") == "3.12.16"
           and lf.get("git.commit", {}).get("value") == "d" * 40
           and all(v["provenance"] == "from_logs" for v in lf.values()))
    expect("log facts: nothing from an empty log", log_facts("") == {})

    print(f"{'All' if not failures else len(failures)} {'checks passed' if not failures else 'checks FAILED'}")
    if failures:
        raise SystemExit(1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify")
    v.add_argument("packages", nargs="+", type=Path)
    c = sub.add_parser("compare")
    c.add_argument("roots", nargs="+", type=Path)
    c.add_argument("--json", type=Path, help="write the comparison here too")
    k = sub.add_parser("campaign")
    k.add_argument("src", type=Path, help="the downloaded artifacts")
    k.add_argument("dest", type=Path)
    k.add_argument("--stage")
    k.add_argument("--run-id", type=int, help="add the logs of this run's benchmark jobs (GitHub)")
    r = sub.add_parser("from-run")
    r.add_argument("run_id", type=int)
    r.add_argument("--dest", type=Path, default=ROOT / "data" / "evidence")
    r.add_argument("--stage")
    sub.add_parser("selftest")
    args = ap.parse_args()

    if args.command == "selftest":
        selftest()
    elif args.command == "verify":
        problems = [p for pkg in args.packages for p in verify(pkg)]
        for p in problems:
            print(p)
        print(f"{len(args.packages)} package(s): {len(problems)} problem(s)")
        raise SystemExit(1 if problems else 0)
    elif args.command == "compare":
        result = compare([p for root in args.roots for p in scale_packages(root)])
        if args.json:
            args.json.write_text(json.dumps(result, indent=2) + "\n")
        print(compare_markdown(result))
    elif args.command == "campaign":
        logs = github_job_logs(args.run_id) if args.run_id else {}
        problems = campaign(args.src, args.dest, logs, args.stage or None)
        for p in problems:
            print(p)
        print(f"Campaign package {args.dest}: {len(scale_packages(args.dest))} package(s), {len(logs)} job log(s), "
              f"{len(problems)} problem(s)")
        raise SystemExit(1 if problems else 0)
    elif args.command == "from-run":
        made = from_run(args.run_id, args.dest, args.stage or None)
        for pkg in made:
            problems = verify(pkg)
            m = json.loads((pkg / MANIFEST).read_text())
            counts = {}
            for f in m["facts"].values():
                counts[f["provenance"]] = counts.get(f["provenance"], 0) + 1
            print(f"{pkg}: {', '.join(f'{n} {k}' for k, n in sorted(counts.items()))}; {len(problems)} problem(s)")
        if not made:
            raise SystemExit(f"run {args.run_id}: no scale benchmark results found")


if __name__ == "__main__":
    main()
