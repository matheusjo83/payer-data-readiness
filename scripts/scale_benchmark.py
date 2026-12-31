"""Scale benchmark: the data pipeline at the base volume and at multiples of it.

For each scale factor, from an empty legacy database and lakehouse:

    seed                  the legacy generator at factor x its default volumes
                          (members, providers, claims, prior authorizations)
    pbm                   the PBM feed and its ground truth (they follow the members)
    cdc_initial_load      the first CDC sync: replication slot and snapshot into bronze
    pbm_load              the PBM feed into bronze
    fhir_terminology_load Synthea's FHIR data and the code systems into bronze
                          (Synthea stays at its base population: it measures
                          conformance, not volume)
    dbt_build             every silver and gold model and test, the Splink models included
    blocking_analysis     the candidate pairs each Splink blocking rule adds (exact counts)
    change_batch          simulated activity in Postgres: about 1% of the rows
                          (one event per 100 members, claims and prior authorizations)
    cdc_incremental_sync  the next CDC sync: only those changes
    dbt_incremental       the incremental current state of the legacy tables (as make cdc-check)
    dbt_rebuild           every model and test again, after the changes
    cdc_reconcile         the current state against Postgres, row by row
    tables                untimed: the fingerprints of every table, and the identity
                          decisions whole (scripts/scale_tables.py), to compare two runs

With --isolated (what the campaign's workflow asks for), every step, timed or
not, runs in scripts/ci_offline.sh: no network but the databases', no Docker, no
sudo, no credential of GitHub's, limits of memory and processes, and it writes
only under data/ and in dbt's own output, not in the inputs. That is tried
first, by a process with PyArrow loaded (scripts/ci_isolation.py), and nothing
runs if it does not hold. This program itself stays outside, because it starts
the containers and reads their figures: it computes nothing, and loads neither
DuckDB nor PyArrow. The inputs have to be there: nothing is downloaded.

Each step is timed and its processor time and peak memory recorded (the largest resident set of
the step's processes, from the kernel's accounting of the process tree), while
docker stats samples the legacy database and the lakehouse catalog. After the
steps, the sizes on disk: the Parquet files, the catalog, the legacy database
and its WAL.

The identity quality gates (assert_identity_match_quality and
assert_identity_dedupe_quality: no wrong link or merge, recall at least 95%)
hold the linkage to what it achieves on the base data; at other volumes their
failure is a result, recorded, and the benchmark goes on. Any other dbt failure
stops it.

The reviewer decisions (seed identity_review_decisions) are off at every scale,
the base one included: they name cardholders and members of the base data, which
at another volume are other people. The linkage is measured on the model's own
decisions.

The generators run with explicit seeds (--seed, 42 by default: their own
default), so the seeds are recorded, not implied. The change batch runs with the
same seed and the generator's reference date (--as-of, read from the generator
the run uses), on a fixed clock: the same commit gives the same batch. Between
the pbm and the cdc_initial_load steps, untimed, the legacy tables are
fingerprinted as
generated (the change batch alters them later); the files the benchmark only
reads (the PBM feed, Synthea's NDJSON, the code system releases) are fingerprinted
after the last step, so that reading them does not warm the page cache for the
timed steps.

Writes, per scale factor (scenario `<factor>x`), under data/scale/:

    <scenario>/benchmark.json          steps, resources, sizes, candidate pairs
    <scenario>/dbt_run_results.json    the first dbt build's results
    <scenario>/logs/<step>.log         each step's output
    <scenario>/evidence/               the run's evidence package (scripts/evidence.py):
                                       manifest (commit, release, versions, runner,
                                       limits, parameters, seeds, dataset identity,
                                       rules version, each with its provenance), the
                                       results, the sanitized logs, how to reproduce
                                       it, its limitations and SHA256SUMS
    quality_snapshot_<scenario>.json   the quality snapshot of the run, with
                                       the benchmark's metrics in area `scale`

and data/scale/summary.json with every scenario benchmarked so far.

Memory: dbt runs with its own profile (data/scale/profiles/), the project's
one plus a DuckDB memory limit (by default 70% of the machine's memory, option
--memory-limit), 4 DuckDB threads (--duckdb-threads) and a spill directory,
data/scale/tmp/: DuckDB's default, 80%,
leaves too little for the containers and the rest of the dbt process at 30x
(on a 16 GB machine the build used 10 GB at 10x). A watchdog stops a step,
and the benchmark, when the memory still available falls under 8% of the
machine's (or 1 GB): the benchmark reports it instead of taking the machine
down. A local run
also keeps a copy of each snapshot in data/quality_history/local/, so make
dq-history adds it to the history.

The benchmark deletes the legacy database and the lakehouse (not the other
data under data/): run make reset and the pipeline to return to the base data.

Usage (from the repository root, after make synthea):
    python scripts/scale_benchmark.py 10
    python scripts/scale_benchmark.py 1 10 30
"""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestion"))
sys.path.insert(0, str(ROOT / "scripts"))

import evidence  # noqa: E402
import quality_history as qh  # noqa: E402

DATA = ROOT / "data"
OUT = DATA / "scale"
PY = sys.executable
DBT = str(Path(PY).parent / "dbt") if (Path(PY).parent / "dbt").exists() else (shutil.which("dbt") or "dbt")
# The generator's defaults (legacy_db/seed/generate_legacy_data.py), scaled.
BASE_VOLUMES = {"members": 5000, "providers": 300, "claims": 25000, "prior-auths": 3000}
CONTAINERS = {"legacy-db": "payer-legacy-db", "lakehouse-catalog": "payer-lakehouse-catalog"}
DBT_VARS = "{identity_apply_review_decisions: false}"
SPLINK_MODELS = ["identity_matches_splink", "identity_pbm_duplicates_splink"]
# The identity quality gates hold the linkage to what it achieves on the base
# data (no wrong link or merge, recall at least 95%). At other volumes they are
# what the benchmark measures, not a reason to stop: their failures are recorded
# (scale metric quality_gate_failed). Any other failure stops the benchmark.
IDENTITY_GATES = {"assert_identity_match_quality", "assert_identity_dedupe_quality"}
PROFILES = OUT / "profiles"
# Set by --isolated. Where a step may write; not in the inputs, which are there too (limits()).
ISOLATED = False
WRITES = [DATA, ROOT / "dbt" / "target", ROOT / "dbt" / "logs"]
SPILL = OUT / "tmp"
TOTAL_MEMORY = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
# The watchdog stops a step below this much available memory.
MIN_AVAILABLE = max(TOTAL_MEMORY * 0.08, 1024 ** 3)


def write_profile(memory_fraction: float, duckdb_threads: int, dbt_workers: int | None = None) -> None:
    """The project's dbt profile with a DuckDB memory limit, thread count and spill directory."""
    import yaml
    profile = yaml.safe_load((ROOT / "dbt" / "profiles.yml").read_text())
    for output in profile["payer_data_readiness"]["outputs"].values():
        if dbt_workers is not None:
            output["threads"] = dbt_workers
        # As connection config, set once: dbt-duckdb applies `settings` on every
        # cursor, and DuckDB refuses a new temp_directory once it has spilled.
        output.setdefault("config_options", {}).update({
            "memory_limit": f"{int(TOTAL_MEMORY * memory_fraction / 1024 ** 2)}MB",
            "temp_directory": str(SPILL),
            "preserve_insertion_order": False,
            # DuckDB's own threads (dbt's threads are how many models run at once).
            # Each thread writing Parquet holds a row group: with 20 of them, a
            # model over the 30x EOB JSON ran out of memory on its own.
            "threads": duckdb_threads,
        })
    PROFILES.mkdir(parents=True, exist_ok=True)
    (PROFILES / "profiles.yml").write_text(yaml.safe_dump(profile, sort_keys=False))


def available_memory() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    return TOTAL_MEMORY


def scenario_name(factor: int) -> str:
    return f"{factor}x"


# --- Running and measuring a step ----------------------------------------------

class DockerSampler:
    """Samples memory and CPU of the containers with docker stats, by step."""

    def __init__(self, containers=None):
        self.containers = CONTAINERS if containers is None else containers
        self.step = None
        self.samples = {}   # step -> container -> [(mem_mb, cpu_pct)]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def _mb(text: str) -> float:
        value = text.strip()
        for unit, factor in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("GB", 1000 / 1.048576),
                             ("MB", 1 / 1.048576), ("kB", 1 / 1048.576), ("B", 1 / 1048576)):
            if value.endswith(unit):
                return float(value[: -len(unit)]) * factor
        return float(value)

    def _run(self):
        names = {v: k for k, v in self.containers.items()}
        while not self._stop.is_set():
            step = self.step
            try:
                out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{json .}}"],
                                     capture_output=True, text=True, timeout=30).stdout
            except (OSError, subprocess.TimeoutExpired):
                out = ""
            for line in out.splitlines():
                try:
                    s = json.loads(line)
                    mem = self._mb(s["MemUsage"].split("/")[0])
                    cpu = float(s["CPUPerc"].rstrip("%"))
                except (ValueError, KeyError):
                    continue
                if step and s.get("Name") in names:
                    self.samples.setdefault(step, {}).setdefault(names[s["Name"]], []).append((mem, cpu))
            self._stop.wait(1.0)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=60)

    def summary(self, step: str) -> dict:
        out = {}
        for container, samples in self.samples.get(step, {}).items():
            out[container] = {"peak_mem_mb": round(max(m for m, _ in samples), 1),
                              "mean_cpu_pct": round(sum(c for _, c in samples) / len(samples), 1),
                              "samples": len(samples)}
        return out


def dbt_failures() -> list[str]:
    """The nodes that failed in the last dbt command, from its run results."""
    results = json.loads((ROOT / "dbt" / "target" / "run_results.json").read_text())["results"]
    return sorted(r["unique_id"] for r in results if r["status"] in ("error", "fail", "runtime error"))


def only_identity_gates(failures: list[str]) -> bool:
    return all(f.startswith("test.") and f.split(".")[-1] in IDENTITY_GATES for f in failures)


def limits() -> list[str]:
    """The options of scripts/ci_offline.sh and of its probe. Of the code systems, each file: the loader unpacks one beside them."""
    inputs = [DATA / "synthea", DATA / "ci_inputs", DATA / "wheels", *sorted((DATA / "terminology").glob("*.[zm]*"))]
    return [a for flag, places in (("--write", WRITES), ("--read", [p for p in inputs if p.exists()])) for p in places for a in (flag, str(p))]


def isolated(name: str, cmd: list[str], cwd: Path, at: Path) -> tuple[list[str], Path]:
    """The command that runs CMD in the isolation, and the file its measures are in (scripts/scale_step.py)."""
    at.mkdir(parents=True, exist_ok=True)
    temporary = OUT / "step-tmp"
    for place in [temporary, *WRITES]:
        place.mkdir(parents=True, exist_ok=True)
    script, result = at / f"{name}.sh", at / f"{name}.json"
    result.unlink(missing_ok=True)
    # What a step would otherwise write in the home directory or in the system's temporary one.
    script.write_text(f"export TMPDIR={shlex.quote(str(temporary))} DBT_SEND_ANONYMOUS_USAGE_STATS=false PYTHONDONTWRITEBYTECODE=1\n"
                      f"cd {shlex.quote(str(cwd))}\n"
                      f"exec {shlex.join([PY, str(ROOT / 'scripts/scale_step.py'), str(result), *cmd])}\n")
    return ["bash", str(ROOT / "scripts/ci_offline.sh"), "--without-docker", *limits(), str(script)], result


def try_isolation(at: Path, log: Path) -> str:
    """Fails unless a step is as isolated as it should be. What the probe said."""
    command, _ = isolated("isolation", [PY, "scripts/ci_isolation.py", "step-without-docker", *limits()], ROOT, at)
    done = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(done.stdout)
    print(done.stdout, flush=True)
    if done.returncode:
        raise SystemExit("The steps would not be isolated: nothing was run")
    return done.stdout


def apart(call: str, scenario: str) -> None:
    """One of the untimed parts below that read the lakehouse; isolated, in a process of its own."""
    if not ISOLATED:
        globals()[call](scenario)
        return
    command, _ = isolated(call, [PY, "-c", "import sys; sys.path.insert(0, 'scripts'); import scale_benchmark as s; "
                                          f"s.{call}({scenario!r})"], ROOT, OUT / scenario / "steps")
    subprocess.run(command, cwd=ROOT, check=True)


def stop(group: int) -> None:
    try:
        os.killpg(group, 9)
    except (ProcessLookupError, PermissionError):
        pass


def measured(result: Path) -> dict:
    try:
        return json.loads(result.read_text())
    except (OSError, ValueError):
        return {}


def run_step(name: str, cmd: list[str], logs: Path, sampler: DockerSampler, cwd: Path = ROOT,
             dbt: bool = False, guard_limits=None) -> dict:
    """Runs one step; its time, exit status and peak memory. The peak comes from
    wait4: the kernel's maximum resident set of the process and of every
    descendant it waited for (dbt's Python models run inside dbt itself)."""
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / f"{name}.log"
    sampler.step = name
    print(f"  {name}: {' '.join(cmd)}", flush=True)
    result_file = None
    if ISOLATED:
        cmd, result_file = isolated(name, cmd, cwd, logs.parent / "steps")
    start = time.monotonic()
    stopped = []
    lowest = [available_memory()]
    with log.open("w") as f:
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        done = threading.Event()

        def watchdog():
            while not done.wait(0.5):
                lowest[0] = min(lowest[0], free := available_memory())
                reason = (f"available memory fell below {MIN_AVAILABLE / 1024 ** 3:.1f} GiB"
                          if free < MIN_AVAILABLE else guard_limits(start) if guard_limits else None)
                if reason:
                    stopped.append(reason)
                    if result_file and (group := measured(result_file).get("group")):
                        stop(group)
                    stop(proc.pid)
                    return

        guard = threading.Thread(target=watchdog, daemon=True)
        guard.start()
        _, status, usage = os.wait4(proc.pid, 0)
        done.set()
        guard.join()
        proc.returncode = os.waitstatus_to_exitcode(status)
    seconds, cpu_seconds, peak_kib = time.monotonic() - start, usage.ru_utime + usage.ru_stime, usage.ru_maxrss   # in KiB on Linux
    sampler.step = None
    if stopped:
        raise SystemExit(f"Step {name} stopped after {seconds:,.0f} s: {stopped[0]} "
                         f"(peak RSS {peak_kib / 1024:,.0f} MB). Log: {log.relative_to(ROOT)}")
    if result_file:
        inside = measured(result_file)
        if "exit_code" not in inside or bool(inside["exit_code"]) != bool(proc.returncode):
            print(log.read_text()[-3000:])
            raise SystemExit(f"Step {name} did not run to its end in the isolation (exit {proc.returncode}); its log: {log.relative_to(ROOT)}")
        seconds, cpu_seconds, peak_kib = inside["seconds"], inside["cpu_seconds"], inside["peak_rss_kib"]
    result = {"step": name, "seconds": round(seconds, 2), "cpu_seconds": round(cpu_seconds, 2), "exit_code": proc.returncode,
              "peak_rss_mb": round(peak_kib / 1024, 1),
              "min_available_mb": round(lowest[0] / 1024 ** 2, 1)}
    print(f"    {seconds:,.1f} s, peak RSS {result['peak_rss_mb']:,.0f} MB, exit {proc.returncode}", flush=True)
    if dbt:
        result["failed"] = dbt_failures()
        if proc.returncode != 0 and result["failed"] and only_identity_gates(result["failed"]):
            print(f"    identity quality gates failed (recorded): {', '.join(result['failed'])}", flush=True)
            return result
    if proc.returncode != 0:
        print("".join(log.read_text().splitlines(keepends=True)[-60:]))
        raise SystemExit(f"Step {name} failed (exit {proc.returncode}); its log: {log.relative_to(ROOT)}")
    return result


# --- Environment ----------------------------------------------------------------

def compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], cwd=ROOT, check=True)


def fresh_environment() -> None:
    """An empty legacy database and lakehouse: their containers, volumes and files."""
    project = json.loads(subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=ROOT,
                                        capture_output=True, text=True, check=True).stdout)["name"]
    compose("rm", "--stop", "--force", "--volumes", *CONTAINERS)
    subprocess.run(["docker", "volume", "rm", "--force", f"{project}_legacy_data", f"{project}_lakehouse_catalog"],
                   check=True, capture_output=True)
    for path in ("lakehouse", "pbm"):
        shutil.rmtree(DATA / path, ignore_errors=True)
    # Isolated, the images were made before, and nothing is fetched now.
    compose("up", "-d", *(["--no-build", "--pull", "never"] if ISOLATED else ["--build"]), "--wait", *CONTAINERS)


def psql(container: str, user: str, db: str, sql: str) -> str:
    return subprocess.run(["docker", "exec", CONTAINERS[container], "psql", "-U", user, "-d", db, "-Atc", sql],
                          capture_output=True, text=True, check=True).stdout.strip()


def tree_bytes(path: Path, suffix: str | None = None) -> tuple[int, int]:
    files = [f for f in path.rglob("*") if f.is_file() and (suffix is None or f.suffix == suffix)]
    return sum(f.stat().st_size for f in files), len(files)


def sizes() -> dict:
    parquet, parquet_files = tree_bytes(DATA / "lakehouse", ".parquet")
    pbm, _ = tree_bytes(DATA / "pbm")
    mb = 1024 * 1024
    return {
        "lakehouse_parquet_mb": round(parquet / mb, 1),
        "lakehouse_parquet_files": parquet_files,
        "lakehouse_catalog_mb": round(int(psql("lakehouse-catalog", "lakehouse", "lakehouse",
                                               "select pg_database_size('lakehouse')")) / mb, 1),
        "legacy_db_mb": round(int(psql("legacy-db", "legacy", "payer_legacy",
                                       "select pg_database_size('payer_legacy')")) / mb, 1),
        "legacy_wal_mb": round(int(psql("legacy-db", "legacy", "payer_legacy",
                                        "select coalesce(sum(size), 0) from pg_ls_waldir()")) / mb, 1),
        "pbm_feed_mb": round(pbm / mb, 1),
    }


def legacy_rows() -> dict:
    tables = ["mbr_mstr", "elig_span", "prv", "clm_hdr", "clm_ln", "pa_req", "mbr_cnsnt"]
    out = psql("legacy-db", "legacy", "payer_legacy",
               " union all ".join(f"select '{t}', count(*) from {t}" for t in tables))
    return {t: int(n) for t, n in (line.split("|") for line in out.splitlines())}


# --- Splink candidate pairs -------------------------------------------------------

def load_module(name: str):
    import importlib.util
    path = ROOT / "dbt" / "models" / "marts" / "identity" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rule_name(rule) -> str:
    """The rule's keys joined by '+': columns, or expressions such as
    YEAR(birth_date)."""
    sql = rule.get_blocking_rule("duckdb").blocking_rule_sql
    keys = []
    for part in sql.split(" AND "):
        part = part.strip()
        if part.startswith("(") and part.endswith(")"):
            part = part[1:-1]
        left = part.split("=")[0].strip()
        keys.append(re.sub(r'\bl\.', "", left).replace('"', ""))
    return "+".join(keys)


def blocking_analysis() -> dict:
    """Exact counts of the pairs each rule adds to the ones before it, for the
    linkage (legacy x PBM) and the PBM dedupe, from gold.identity_people. Run as
    its own step (python -c), so its time and memory are measured apart."""
    import duckdb
    import lakehouse

    # A relation, not execute(): on DuckDB 2.0 execute().to_arrow_table() makes an extra copy, which
    # would count in the memory measured. to_arrow_table() runs the query and holds the whole result;
    # the lakehouse connection ends here, also when the query fails, so it does not count in the analysis.
    with lakehouse.connect(read_only=True) as lake:
        people = lake.sql("select * from gold.identity_people order by source_dataset, unique_id").to_arrow_table()
    with duckdb.connect() as con:
        return count_pairs(con, people)


def count_pairs(con, people) -> dict:
    """blocking_analysis on an open connection, with the people as an Arrow table."""
    from splink import DuckDBAPI
    from splink.blocking_analysis import count_comparisons_from_blocking_rules

    con.register("people", people)
    for name, source in (("legacy_people", "legacy"), ("pbm_people", "pbm")):
        con.execute(f"CREATE TABLE {name} AS SELECT * EXCLUDE (source_dataset) FROM people "
                    f"WHERE source_dataset = '{source}' ORDER BY unique_id")
    counts = {"records": {"legacy": con.execute("select count(*) from legacy_people").fetchall()[0][0],
                          "pbm": con.execute("select count(*) from pbm_people").fetchall()[0][0]}}
    for kind, module, tables, link_type in (
        ("link", "identity_matches_splink", ["legacy_people", "pbm_people"], "link_only"),
        ("dedupe", "identity_pbm_duplicates_splink", ["pbm_people"], "dedupe_only"),
    ):
        rules = load_module(module).BLOCKING_RULES
        db_api = DuckDBAPI(connection=con)   # one per analysis: a table is registered once in each
        frames = [db_api.register(t, dataset_display_name=t.split("_")[0]) for t in tables]
        records = count_comparisons_from_blocking_rules(
            frames if len(frames) > 1 else frames[0], blocking_rules=rules, link_type=link_type,
            record_sample_proportion=1.0)
        counts[kind] = [{"rule": rule_name(rule), "marginal": int(r["marginal_comparison_count"]),
                         "cumulative": int(r["cumulative_comparison_count"]),
                         "possible": int(r["total_possible_comparison_count"])}
                        for rule, r in zip(rules, records, strict=True)]
    return counts


def blocking_completeness(pairs: dict) -> dict:
    """Pair completeness of the blocking rules (item 8.4): how many of the true
    links (cardholder, member) and true duplicate pairs (cardholders of one
    person) the rules make candidates, rule by rule and cumulatively, from
    gold.identity_people and the generator's truth; and the reduction ratio, 1 -
    candidate pairs / possible pairs, from the counts blocking_analysis made.
    Untimed (it reads the truth, which no timed step does)."""
    import lakehouse

    con = lakehouse.connect(read_only=True)
    con.execute("""
        create temp table truth as
        select cardholder_id, nullif(member_id, '') as member_id,
               coalesce(nullif(member_id, ''), nullif(duplicate_of, ''), cardholder_id) as person_key
        from bronze.pbm_truth""")
    con.execute("create temp table people as select * from gold.identity_people")
    true_pairs = {
        "link": """select t.cardholder_id as id_l, t.member_id as id_r from truth t where t.member_id is not null""",
        "dedupe": """select a.cardholder_id as id_l, b.cardholder_id as id_r from truth a
                     join truth b on a.person_key = b.person_key and a.cardholder_id < b.cardholder_id""",
    }
    out = {}
    for kind, module in (("link", "identity_matches_splink"), ("dedupe", "identity_pbm_duplicates_splink")):
        rules = load_module(module).BLOCKING_RULES
        # Each rule's own SQL, over the true pair's two records as l and r.
        flags = ", ".join(f"({r.get_blocking_rule('duckdb').blocking_rule_sql}) as rule_{i}"
                          for i, r in enumerate(rules))
        con.execute(f"""
            create or replace temp table covered as
            select {flags}
            from ({true_pairs[kind]}) p
            join people l on l.unique_id = p.id_l and l.source_dataset = 'pbm'
            join people r on r.unique_id = p.id_r and r.source_dataset = '{"legacy" if kind == "link" else "pbm"}'""")
        total = con.execute(f"select count(*) from ({true_pairs[kind]})").fetchall()[0][0]
        rows = []
        for i, rule in enumerate(rules):
            any_so_far = " or ".join(f"coalesce(rule_{j}, false)" for j in range(i + 1))
            alone, cumulative = con.execute(
                f"select count(*) filter (where coalesce(rule_{i}, false)), count(*) filter (where {any_so_far}) "
                "from covered").fetchall()[0]
            counted = pairs[kind][i]
            rows.append({"rule": rule_name(rule), "true_pairs_by_rule": alone, "true_pairs_cumulative": cumulative,
                         "pair_completeness": round(cumulative / total, 4) if total else None,
                         "reduction_ratio": round(1 - counted["cumulative"] / counted["possible"], 6)
                         if counted["possible"] else None})
        out[kind] = {"true_pairs": total, "rules": rows}
    return out


def identity_evaluation(completeness: dict) -> dict:
    """The run's identity evaluation (item 8.4): the blocking's completeness and
    reduction ratio, and, after the last build, gold.identity_eval_metrics (scope
    all) and gold.identity_pr_curve."""
    import lakehouse

    con = lakehouse.connect(read_only=True)
    as_dicts = lambda sql: [dict(zip([d[0] for d in cur.description], r))  # noqa: E731
                            for cur in [con.execute(sql)] for r in cur.fetchall()]
    present = {r[0] for r in con.execute(
        "select table_name from information_schema.tables where table_schema = 'gold' "
        "and table_name in ('identity_eval_metrics', 'identity_pr_curve')").fetchall()}
    if len(present) < 2:   # a release before item 8.4 (pipeline_ref)
        return {"blocking": completeness, "metrics": None, "pr_curve": None}
    return {"blocking": completeness,
            # Without the review decisions, splink_reviewed is the model itself (as in the snapshot).
            "metrics": as_dicts("select * from gold.identity_eval_metrics where scope = 'all' "
                                "and method <> 'splink_reviewed' order by task, method, level"),
            "pr_curve": [{**r, "threshold": float(r["threshold"])}
                         for r in as_dicts("select * from gold.identity_pr_curve order by task, threshold")]}


# --- One scale factor ---------------------------------------------------------------

def benchmark(factor: int, events_per_row: float, seed: int = 42, stage: str | None = None,
              names: str = "original", campaign=None) -> dict:
    scenario = scenario_name(factor)
    out = OUT / scenario
    if campaign is None:
        shutil.rmtree(out, ignore_errors=True)
    logs = out / "logs"
    volumes = {k: v * factor for k, v in BASE_VOLUMES.items()}
    events = round(events_per_row * (volumes["members"] + volumes["claims"] + volumes["prior-auths"]))
    print(f"\n== {scenario}: {volumes}, change batch of {events} events", flush=True)

    if campaign is None:
        fresh_environment()
        shutil.rmtree(SPILL, ignore_errors=True)
        # The generators' own record of their parameters: this run's only.
        shutil.rmtree(DATA / "generation", ignore_errors=True)
    else:
        campaign.prepare(out, events)
    seeds = {"legacy": seed, "pbm": seed, "change_batch": seed}
    as_of = generator_as_of()
    legacy_fingerprint, legacy_fingerprint_seconds = {}, None
    sampler = DockerSampler(campaign.containers if campaign else None)
    sampler.start()
    steps = []

    def run(name, cmd, logs, sampler, **kwargs):
        return run_step(name, cmd, logs, sampler, guard_limits=campaign.limits if campaign else None, **kwargs)
    # The public-names scenario (item 8.5): the generators draw names and ZIP codes
    # from public tables and identity_people uses their nickname seed. Passed only
    # then, so a pipeline from before 8.5 (pipeline_ref) runs as it did.
    names_args = ["--names", names] if names != "original" else []
    dbt_vars = DBT_VARS if names == "original" else DBT_VARS[:-1] + f", name_scenario: {names}}}"
    dbt = [DBT, "build", "--profiles-dir", str(PROFILES), "--vars", dbt_vars]
    started = time.time()
    tried = try_isolation(out / "steps", logs / "isolation.log") if ISOLATED else None
    try:
        steps.append(run("seed", [PY, "legacy_db/seed/generate_legacy_data.py", "--seed", str(seed),
                                       *[a for k, v in volumes.items() for a in (f"--{k}", str(v))], *names_args],
                              logs, sampler))
        steps.append(run("pbm", [PY, "scripts/generate_pbm_feed.py", "--seed", str(seed), *names_args],
                              logs, sampler))
        # Untimed: the legacy tables as generated, before CDC and the change batch.
        t0 = time.monotonic()
        legacy_fingerprint = {t: evidence.legacy_table_digest(CONTAINERS["legacy-db"], t)
                              for t in evidence.LEGACY_TABLES}
        legacy_fingerprint_seconds = round(time.monotonic() - t0, 2)
        print(f"  legacy tables fingerprinted (untimed): {legacy_fingerprint_seconds:,.1f} s", flush=True)
        steps.append(run("cdc_initial_load", [PY, "ingestion/cdc_legacy.py", "sync"], logs, sampler))
        steps.append(run("pbm_load", [PY, "ingestion/load_pbm.py"], logs, sampler))
        steps.append(run("fhir_terminology_load", ["sh", "-c", f"{PY} ingestion/load_fhir.py && "
                                                        f"{PY} ingestion/load_terminology.py"], logs, sampler))
        steps.append(run("dbt_build", dbt, logs, sampler, cwd=ROOT / "dbt", dbt=True))
        shutil.copy(ROOT / "dbt" / "target" / "run_results.json", out / "dbt_run_results.json")
        pairs_file = out / "candidate_pairs.json"
        steps.append(run("blocking_analysis", [
            PY, "-c", "import json, sys; sys.path.insert(0, 'scripts'); import scale_benchmark as s; "
                      f"open({str(pairs_file)!r}, 'w').write(json.dumps(s.blocking_analysis(), indent=2))"],
            logs, sampler))
        # Untimed: the truth is read only to measure, never by a timed step.
        t0 = time.monotonic()
        apart("write_completeness", scenario)
        completeness_seconds = round(time.monotonic() - t0, 1)
        if campaign:
            campaign.initial(sampler)
        steps.append(run("change_batch", [PY, "legacy_db/seed/simulate_changes.py", "--events", str(events),
                                               "--duration", "0", "--seed", str(seed), "--as-of", as_of,
                                               *names_args],
                              logs, sampler))
        steps.append(run("cdc_incremental_sync", [PY, "ingestion/cdc_legacy.py", "sync"], logs, sampler))
        steps.append(run("dbt_incremental", [
            DBT, "build", "--profiles-dir", str(PROFILES), "-s", "path:models/staging/legacy/current",
            "assert_cdc_current_state_matches_full"], logs, sampler, cwd=ROOT / "dbt", dbt=True))
        steps.append(run("dbt_rebuild", dbt, logs, sampler, cwd=ROOT / "dbt", dbt=True))
        steps.append(run("cdc_reconcile", [PY, "scripts/cdc_reconcile.py"], logs, sampler))
        shutil.move(DATA / "cdc_reconcile.json", out / "cdc_reconcile.json")
        if campaign:
            campaign.incremental(sampler)
        # The quality marts the snapshot reads (as make dq-snapshot).
        command = [DBT, "build", "--profiles-dir", str(PROFILES), "--vars", dbt_vars, "-s", "load_reliability", "cdc_latency", "cdc_slot_lag"]
        marts, _ = isolated("quality_marts", command, ROOT / "dbt", out / "steps") if ISOLATED else (command, None)
        subprocess.run(marts, cwd=ROOT / "dbt", check=True, capture_output=True)
        apart("write_tables", scenario)
    finally:
        sampler.stop()
        if campaign is None:
            shutil.rmtree(SPILL, ignore_errors=True)
    for s in steps:
        s["containers"] = sampler.summary(s["step"])

    results = json.loads((out / "dbt_run_results.json").read_text())["results"]
    model_seconds = {r["unique_id"].split(".")[-1]: round(r["execution_time"], 2) for r in results
                     if r["unique_id"].startswith("model.")}
    report = {
        "scenario": scenario,
        "factor": factor,
        "volumes": volumes,
        "change_batch_events": events,
        "change_batch_as_of": as_of,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "total_seconds": round(sum(s["seconds"] for s in steps), 1),
        "steps": steps,
        "legacy_rows": legacy_rows(),
        "sizes": sizes(),
        "candidate_pairs": json.loads(pairs_file.read_text()),
        "splink_model_seconds": {m: model_seconds.get(m) for m in SPLINK_MODELS},
        "quality_gates_failed": sorted({f.split(".")[-1] for s in steps for f in s.get("failed", [])}),
        "slowest_models": dict(sorted(model_seconds.items(), key=lambda kv: -kv[1])[:10]),
        "machine": {"cpus": os.cpu_count(), "memory_gb": round(TOTAL_MEMORY / 1024 ** 3, 1),
                    "duckdb_memory_limit": yaml_setting("memory_limit"),
                    "duckdb_threads": yaml_setting("threads")},
        "seeds": seeds,
        "names": names,
        "untimed": {"legacy_fingerprint_seconds": legacy_fingerprint_seconds},
    }
    (out / "benchmark.json").write_text(json.dumps(report, indent=2) + "\n")
    t0 = time.monotonic()
    apart("write_evaluation", scenario)
    report["untimed"]["identity_evaluation_seconds"] = round(completeness_seconds + time.monotonic() - t0, 1)
    (out / "benchmark.json").write_text(json.dumps(report, indent=2) + "\n")
    apart("write_snapshot", scenario)
    package(report, out, seeds, legacy_fingerprint, events_per_row, stage, campaign, tried)
    return report


# The untimed parts that read the lakehouse, from and to the scenario's files: apart() runs them in the isolation.

def write_completeness(scenario: str) -> None:
    out = OUT / scenario
    (out / "blocking_completeness.json").write_text(json.dumps(blocking_completeness(json.loads((out / "candidate_pairs.json").read_text()))))


def write_tables(scenario: str) -> None:
    import scale_tables
    target = OUT / scenario / "tables"
    shutil.rmtree(target, ignore_errors=True)
    scale_tables.export(target)


def write_evaluation(scenario: str) -> None:
    out = OUT / scenario
    completeness = json.loads((out / "blocking_completeness.json").read_text())
    (out / "identity_eval.json").write_text(json.dumps(identity_evaluation(completeness), indent=2, default=float) + "\n")


def write_snapshot(scenario: str) -> None:
    out = OUT / scenario
    report = json.loads((out / "benchmark.json").read_text())
    snapshot(report, out, report["seeds"])


def generator_as_of() -> str:
    """The legacy generator's reference date (its DEFAULT_AS_OF, which the run does
    not override), as the file the run uses states it: another ref's, with
    pipeline_ref."""
    gen = (ROOT / "legacy_db" / "seed" / "generate_legacy_data.py").read_text()
    m = re.search(r"DEFAULT_AS_OF = date\((\d+), (\d+), (\d+)\)", gen)
    if not m:
        raise SystemExit("generate_legacy_data.py states no DEFAULT_AS_OF")
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def package(report: dict, out: Path, seeds: dict, legacy_fingerprint: dict, events_per_row: float,
            stage: str | None, campaign=None, tried: str | None = None) -> Path:
    """The run's evidence package, out/evidence/ (scripts/evidence.py)."""
    t0 = time.monotonic()
    f = evidence.environment_facts(CONTAINERS)
    f.update(evidence.dataset_facts(legacy_fingerprint))
    generated = evidence.generation_params("legacy")
    pbm_generated = evidence.generation_params("pbm")
    f.update({
        "run.started_at": evidence.fact(report["started_at"], "recorded"),
        "limits.duckdb_memory_limit": evidence.fact(report["machine"]["duckdb_memory_limit"], "recorded",
                                                    "dbt profile (--memory-limit)"),
        "limits.duckdb_threads": evidence.fact(report["machine"]["duckdb_threads"], "recorded",
                                               "dbt profile (--duckdb-threads)"),
        "limits.isolation": evidence.fact("isolated" if tried else "none", "recorded", " ".join(tried.split()) if tried else "run without --isolated"),
        "limits.watchdog_min_available_mb": evidence.fact(round(MIN_AVAILABLE / 1024 ** 2), "recorded"),
        "versions.postgres": evidence.fact(psql("legacy-db", "legacy", "payer_legacy", "show server_version"),
                                           "recorded"),
        "parameters.factor": evidence.fact(report["factor"], "recorded"),
        "parameters.volumes": evidence.fact(report["volumes"], "recorded"),
        "parameters.events_per_row": evidence.fact(events_per_row, "recorded"),
        "parameters.change_batch_events": evidence.fact(report["change_batch_events"], "recorded"),
        "parameters.change_batch_clock": evidence.fact(evidence.fixed_clock(report["change_batch_as_of"]), "recorded",
                                                       "--as-of passed to the simulator"),
        # As the generator wrote it, when its version records it; else its default,
        # which the benchmark does not override.
        # An older generator (a release before 8.1, run with pipeline_ref) records
        # nothing: its DEFAULT_AS_OF applies, read from the file the run used.
        "parameters.as_of": (evidence.fact(generated["as_of"], "recorded", "data/generation/legacy.json")
                             if generated else evidence.fact(report["change_batch_as_of"], "derived_from_commit",
                                                             "DEFAULT_AS_OF of the generator the run used, which "
                                                             "records no parameters (a release before 8.1)")),
        "seeds.legacy": evidence.fact(seeds["legacy"], "recorded", "--seed passed to the generator"),
        "seeds.pbm": evidence.fact(seeds["pbm"], "recorded", "--seed passed to the generator"),
        "seeds.change_batch": evidence.fact(seeds["change_batch"], "recorded", "--seed passed to the simulator"),
        # The name scenario (item 8.5): public draws names and ZIP codes from public tables.
        "parameters.names": evidence.fact(report.get("names", "original"), "recorded",
                                          "--names passed to the generators and the simulator"),
    })
    if generated and generated.get("names", "original") != report.get("names", "original"):
        raise SystemExit("The legacy generator recorded another name scenario than the benchmark passed it")
    if ((generated and generated.get("seed") != seeds["legacy"])
            or (pbm_generated and pbm_generated.get("seed") != seeds["pbm"])):
        raise SystemExit("The generators recorded other seeds than the benchmark passed them")
    results = {"benchmark.json": out / "benchmark.json", "dbt_run_results.json": out / "dbt_run_results.json",
               "candidate_pairs.json": out / "candidate_pairs.json", "cdc_reconcile.json": out / "cdc_reconcile.json",
               "identity_eval.json": out / "identity_eval.json",
               "snapshot.json": OUT / f"quality_snapshot_{report['scenario']}.json"}
    logs = {p.name: p for p in sorted((out / "logs").glob("*.log"))}
    results.update({f"tables/{p.name}": p for p in sorted((out / "tables").glob("*"))})
    if campaign:
        results.update({p.relative_to(out).as_posix(): p for p in (out / "fhir").rglob("*.json")})
    manifest = {"kind": "scale-benchmark", "scenario": report["scenario"], "stage": stage,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "facts": f,
                "built_from": "recorded by scripts/scale_benchmark.py during the run"}
    pkg = out / "evidence"
    reproduce = evidence.reproduce_text(f, report["scenario"])
    if campaign:
        reproduce = campaign.reproduction
    evidence.write_package(pkg, manifest, {k: v for k, v in results.items() if v.is_file()}, logs,
                           reproduce, evidence.COMMON_LIMITATIONS)
    problems = evidence.verify(pkg)
    if problems:
        raise SystemExit("The evidence package does not verify:\n" + "\n".join(problems))
    print(f"  evidence package {pkg.relative_to(ROOT)} (untimed, {time.monotonic() - t0:,.1f} s)", flush=True)
    return pkg


def yaml_setting(name: str):
    import yaml
    profile = yaml.safe_load((PROFILES / "profiles.yml").read_text())
    return profile["payer_data_readiness"]["outputs"]["local"]["config_options"][name]


def scale_metrics(report: dict) -> list[dict]:
    m = qh.metric
    out = [m("scale", "scale_factor", report["factor"]),
           m("scale", "change_batch_events", report["change_batch_events"]),
           m("scale", "total_seconds", report["total_seconds"])]
    for s in report["steps"]:
        out.append(m("scale", "step_seconds", s["seconds"], s["step"]))
        out.append(m("scale", "step_peak_rss_mb", s["peak_rss_mb"], s["step"]))
        out.append(m("scale", "step_min_available_mb", s["min_available_mb"], s["step"]))
        for container, c in s["containers"].items():
            out.append(m("scale", "container_peak_mem_mb", c["peak_mem_mb"], f"{container}:{s['step']}"))
            out.append(m("scale", "container_mean_cpu_pct", c["mean_cpu_pct"], f"{container}:{s['step']}"))
    for container in CONTAINERS:
        peaks = [s["containers"][container]["peak_mem_mb"] for s in report["steps"] if container in s["containers"]]
        if peaks:
            out.append(m("scale", "container_peak_mem_mb", max(peaks), container))
    for key, value in report["sizes"].items():
        if key.endswith("_mb"):
            out.append(m("scale", "disk_mb", value, key.removesuffix("_mb")))
    out.append(m("scale", "parquet_files", report["sizes"]["lakehouse_parquet_files"]))
    for table, n in report["legacy_rows"].items():
        out.append(m("scale", "legacy_rows", n, table))
    pairs = report["candidate_pairs"]
    for side, n in pairs["records"].items():
        out.append(m("scale", "splink_records", n, side))
    for kind in ("link", "dedupe"):
        for r in pairs[kind]:
            out.append(m("scale", "candidate_pairs", r["marginal"], f"{kind}:{r['rule']}"))
        out.append(m("scale", "candidate_pairs", pairs[kind][-1]["cumulative"], kind))
        out.append(m("scale", "possible_pairs", pairs[kind][-1]["possible"], kind))
    for gate in sorted(IDENTITY_GATES):
        out.append(m("scale", "quality_gate_failed", gate in report["quality_gates_failed"], gate))
    for model, seconds in report["splink_model_seconds"].items():
        out.append(m("scale", "splink_model_seconds", seconds, model))
    return out


def snapshot(report: dict, out: Path, seeds: dict | None = None) -> dict:
    """The quality snapshot of this scale run: the lakehouse's quality marts, this
    run's dbt results and CDC reconciliation (not the other reports in data/,
    which come from other runs), the scored Splink pairs and the benchmark."""
    import lakehouse
    files = {"data/dbt_run_results.json": out / "dbt_run_results.json",
             "data/cdc_reconcile.json": out / "cdc_reconcile.json"}

    def read(path):
        f = files.get(path)
        return json.loads(f.read_text()) if f and f.is_file() else None

    con = lakehouse.connect(read_only=True)
    # Without the review decisions, splink_reviewed is the model itself: left out.
    metrics = [x for x in qh.from_reports(read) + qh.from_lakehouse(con) if x["dimension"] != "splink_reviewed"]
    for kind, table in (("link", "gold.identity_matches_splink"), ("dedupe", "gold.identity_pbm_duplicates_splink")):
        metrics.append(qh.metric("scale", "scored_pairs", con.execute(f"select count(*) from {table}").fetchall()[0][0],
                                 kind))
    metrics += scale_metrics(report)
    synthea = evidence.generation_params("synthea") or {}
    seeds = {**(seeds or {}), **({"synthea": synthea["seed"], "synthea_clinician": synthea["clinician_seed"]}
                                 if "seed" in synthea else {})}
    record = qh.make_record(metrics, scenario=report["scenario"], key_suffix=f"-{report['scenario']}",
                            seeds=seeds or None)
    qh.write_snapshot(record, OUT / f"quality_snapshot_{report['scenario']}.json")
    return record


def summary() -> None:
    reports = [json.loads(f.read_text()) for f in sorted(OUT.glob("*/benchmark.json"))]
    reports.sort(key=lambda r: r["factor"])
    (OUT / "summary.json").write_text(json.dumps(
        [{k: r[k] for k in ("scenario", "factor", "volumes", "total_seconds", "sizes", "started_at")}
         | {"steps": {s["step"]: {"seconds": s["seconds"], "peak_rss_mb": s["peak_rss_mb"]} for s in r["steps"]},
            "candidate_pairs": {k: r["candidate_pairs"][k][-1]["cumulative"] for k in ("link", "dedupe")}}
         for r in reports], indent=2) + "\n")
    if not reports:
        return
    names = [s["step"] for s in reports[0]["steps"]]
    print("\n| Step | " + " | ".join(r["scenario"] for r in reports) + " |")
    print("|---|" + "---:|" * len(reports))
    for name in names:
        cells = []
        for r in reports:
            s = next((x for x in r["steps"] if x["step"] == name), None)
            cells.append("—" if s is None else f"{s['seconds']:,.1f} s / {s['peak_rss_mb']:,.0f} MB")
        print(f"| {name} | " + " | ".join(cells) + " |")
    print("| total | " + " | ".join(f"{r['total_seconds']:,.0f} s" for r in reports) + " |")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("factors", nargs="+", type=int, help="scale factors (1 = the base volumes)")
    ap.add_argument("--events-per-row", type=float, default=0.01,
                    help="change batch size per member, claim and prior authorization (default 0.01)")
    ap.add_argument("--memory-limit", type=float, default=0.70,
                    help="DuckDB memory limit in dbt, as a fraction of the machine's memory (default 0.70)")
    ap.add_argument("--duckdb-threads", type=int, default=4,
                    help="DuckDB threads in dbt (default 4, the GitHub runner's cores)")
    ap.add_argument("--seed", type=int, default=42,
                    help="seed of the legacy generator, the PBM feed and the change batch (default 42, their own)")
    ap.add_argument("--names", choices=["original", "public"], default="original",
                    help="name scenario of the generated data (default original; public: SSA, Census and ZCTA "
                         "tables, item 8.5), reported apart")
    ap.add_argument("--stage", default=os.environ.get("EVIDENCE_STAGE") or None,
                    help="the campaign stage the run belongs to, for the evidence packages (docs/backlog.md)")
    ap.add_argument("--isolated", action="store_true",
                    help="run every step without network, Docker or credentials, writing only in data/ and dbt's output (needs sudo, "
                         "as a CI runner has)")
    args = ap.parse_args()
    global ISOLATED
    ISOLATED = args.isolated
    if ISOLATED and (given := [n for n in ("GITHUB_TOKEN", "GH_TOKEN") if os.environ.get(n)]):
        raise SystemExit(f"Not run: {given[0]} is not for this program")
    if not (DATA / "synthea" / "fhir").is_dir():
        raise SystemExit("No Synthea data in data/synthea/fhir/: run make synthea first.")
    OUT.mkdir(parents=True, exist_ok=True)
    write_profile(args.memory_limit, args.duckdb_threads)
    for factor in args.factors:
        benchmark(factor, args.events_per_row, args.seed, args.stage, args.names)
    if ISOLATED and (loaded := {"duckdb", "pyarrow", "splink"} & sys.modules.keys()):
        raise SystemExit(f"This program is outside the isolation and loaded {', '.join(sorted(loaded))}")
    summary()


if __name__ == "__main__":
    main()
