"""The project's pipeline, inside the sandbox (runs E1, E2 and E3, docs/phase-13-plan.md).

isolated_pipeline.sh starts it. /project is a copy of the committed code, /out is new. It creates two
PostgreSQL servers of its own (the legacy database and the DuckLake catalog), runs the steps of `make seed
pbm ingest dbt conformance cdc-check`, the blocking analysis and, last, writes every table of the lakehouse to
/out/tables for the comparison. No server of the FHIR API, no Docker, no network.

What is not as in the project: PostgreSQL's locale is C.UTF-8 and its files are not synced; the simulated
changes have a seed and a date, as in the scale benchmark; the step that fills the slot's WAL is left out."""

import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

OUT, PROJECT, PG = Path("/out"), Path("/out/project"), "/pg/lib/postgresql/16/bin/"
PY = sys.executable
SERVERS = {"legacy": (5433, "payer_legacy", ["-c", "wal_level=logical", "-c", "max_replication_slots=4", "-c",
                                             "output_plugin_libraries=pgoutput,test_decoding,wal2json", "-c", "max_slot_wal_keep_size=1GB"]),
           "lakehouse": (5434, "lakehouse", [])}
STEPS = [   # name, command, directory
    ("seed", [PY, "legacy_db/seed/generate_legacy_data.py"], "."),
    ("pbm", [PY, "scripts/generate_pbm_feed.py"], "."),
    ("cdc_snapshot", [PY, "ingestion/cdc_legacy.py", "sync"], "."),
    ("load_fhir", [PY, "ingestion/load_fhir.py"], "."),
    ("load_pbm", [PY, "ingestion/load_pbm.py"], "."),
    ("load_terminology", [PY, "ingestion/load_terminology.py"], "."),
    ("dbt_parse", [PY, "-m", "dbt.cli.main", "parse", "--profiles-dir", ".", "--no-partial-parse"], "dbt"),
    ("dbt_build", [PY, "-m", "dbt.cli.main", "build", "--profiles-dir", "."], "dbt"),
    ("conformance", [PY, "fhir/conformance.py"], "."),
    ("blocking", [PY, "-c", "import sys, json; sys.path[:0] = ['scripts', 'ingestion']; import scale_benchmark as s; "
                  "p = s.blocking_analysis(); json.dump({'pairs': p, 'completeness': s.blocking_completeness(p)}, "
                  "open('/out/blocking.json', 'w'), indent=1)"], "."),
    ("tables", [PY, "/work/pipeline_run.py", "tables", "/out/tables"], "."),
    ("changes", [PY, "legacy_db/seed/simulate_changes.py", "--events", "200", "--duration", "0", "--seed", "42", "--as-of", "2026-09-28"], "."),
    ("cdc_sync", [PY, "ingestion/cdc_legacy.py", "sync"], "."),
    ("dbt_incremental", [PY, "-m", "dbt.cli.main", "build", "--profiles-dir", ".", "-s", "path:models/staging/legacy/current",
                         "assert_cdc_current_state_matches_full"], "dbt"),
    ("cdc_reconcile", [PY, "scripts/cdc_reconcile.py"], "."),
    ("dbt_rebuild", [PY, "-m", "dbt.cli.main", "build", "--profiles-dir", "."], "dbt"),
    ("tables_after_changes", [PY, "/work/pipeline_run.py", "tables", "/out/tables_after"], "."),
]


def tables(target: Path) -> None:
    """Every table and view of the lakehouse as a Parquet file. The bronze copies of Synthea's files only counted."""
    sys.path.insert(0, str(PROJECT / "ingestion"))
    import lakehouse
    target.mkdir()
    con = lakehouse.connect(read_only=True)
    out = {}
    for schema, name, kind in con.execute("SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_catalog = "
                                          "'lakehouse' AND table_schema IN ('bronze', 'silver', 'gold') ORDER BY 1, 2").fetchall():
        full = f'{schema}."{name}"'
        out[f"{schema}.{name}"] = {"kind": kind, "rows": con.execute(f"SELECT count(*) FROM {full}").fetchall()[0][0],
                                   "columns": {r[0]: r[1] for r in con.execute(f"DESCRIBE {full}").fetchall()}}
        if not (schema == "bronze" and name.startswith("fhir_")):
            con.execute(f"COPY (SELECT * FROM {full}) TO '{target}/{schema}.{name}.parquet' (FORMAT parquet, COMPRESSION zstd)")
    (target / "tables.json").write_text(json.dumps(out, indent=1))


class Threads(threading.Thread):
    """The most threads seen, in all and in one Python process, by step."""
    def __init__(self):
        super().__init__(daemon=True)
        self.step, self.peak, self.processes = None, {}, {}

    def run(self):
        while True:
            count = Counter()
            for p in os.listdir("/proc"):
                try:
                    if p.isdigit() and int(p) != os.getpid():
                        count[Path(f"/proc/{p}/comm").read_text().strip(), p] = len(os.listdir(f"/proc/{p}/task"))
                except OSError:
                    pass
            if self.step and count:
                python = max((n for (name, _), n in count.items() if name.startswith("python")), default=0)
                old = self.peak.get(self.step, {"all": 0, "one_python": 0, "processes": 0})
                self.peak[self.step] = {"all": max(old["all"], count.total()), "one_python": max(old["one_python"], python),
                                        "processes": max(old["processes"], len(count))}
            time.sleep(0.2)


def main() -> int:
    for name in ("logs", "home/.duckdb/extensions"):
        (OUT / name).mkdir(parents=True)
    subprocess.run(["cp", "-r", "/project", str(PROJECT)], check=True)
    version = subprocess.run([PY, "-c", "import duckdb; print(duckdb.__version__)"], capture_output=True, text=True, check=True).stdout.strip()
    # Where DuckDB looks for them, so that nothing has to be downloaded. This project's own build has them inside.
    place = OUT / f"home/.duckdb/extensions/v{version}/linux_amd64"
    place.mkdir(parents=True)
    for name in ("ducklake", "postgres_scanner") if Path("/ext").is_dir() else ():
        subprocess.run(["cp", f"/ext/{name}.duckdb_extension", str(place)], check=True)
    (PROJECT / "data/synthea").mkdir(parents=True)
    (PROJECT / "data/synthea/fhir").symlink_to("/synthea/fhir")
    for name in ("terminology", "sof_tests"):
        subprocess.run(["cp", "-r", f"/reference/{name}", str(PROJECT / "data")], check=True)

    result = {"duckdb": version, "started": time.strftime("%FT%TZ", time.gmtime()), "steps": [], "servers": {}}
    sampler = Threads()
    sampler.start()
    try:
        for name, (port, database, options) in SERVERS.items():
            data = OUT / f"pg-{name}"
            subprocess.run([PG + "initdb", "-D", data, "-U", name, "--auth=trust", "--no-sync", "-E", "UTF8", "--locale=C.UTF-8"],
                           check=True, stdout=subprocess.DEVNULL)
            subprocess.run([PG + "pg_ctl", "-D", data, "-w", "-l", OUT / f"logs/pg-{name}.log", "-o",
                            " ".join([f"-p {port} -k /tmp -c listen_addresses=127.0.0.1 -c fsync=off", *options]), "start"],
                           check=True, stdout=subprocess.DEVNULL)
            subprocess.run([PG + "createdb", "-h", "/tmp", "-p", str(port), "-U", name, database], check=True)
        subprocess.run([PG + "psql", "-q", "-v", "ON_ERROR_STOP=1", "-h", "/tmp", "-p", "5433", "-U", "legacy", "-f",
                        PROJECT / "legacy_db/init/01_schema.sql", "payer_legacy"], check=True, stdout=subprocess.DEVNULL)
        for name, command, directory in STEPS:
            sampler.step, started = name, time.monotonic()
            with open(OUT / f"logs/{name}.log", "w") as log:
                child = subprocess.Popen(command, cwd=PROJECT / directory, stdout=log, stderr=subprocess.STDOUT)
                _, status, usage = os.wait4(child.pid, 0)
                child.returncode = os.waitstatus_to_exitcode(status)
            step = {"step": name, "exit_code": child.returncode, "seconds": round(time.monotonic() - started, 2),
                    "peak_rss_mb": usage.ru_maxrss // 1024, "threads": sampler.peak.get(name)}
            result["steps"].append(step)
            print(json.dumps(step), flush=True)
            if name.startswith("dbt_") and (PROJECT / "dbt/target/run_results.json").is_file() and name != "dbt_parse":
                subprocess.run(["cp", str(PROJECT / "dbt/target/run_results.json"), str(OUT / f"{name}.json")])
            if child.returncode:
                break
        result["catalog_format"] = subprocess.run([PG + "psql", "-h", "/tmp", "-p", "5434", "-U", "lakehouse", "-Atc",
            "SELECT value FROM ducklake_metadata WHERE key = 'version'", "lakehouse"], capture_output=True, text=True).stdout.strip()
    finally:
        for name in SERVERS:
            subprocess.run([PG + "pg_ctl", "-D", OUT / f"pg-{name}", "-m", "fast", "-w", "stop"], stdout=subprocess.DEVNULL)
        (OUT / "result.json").write_text(json.dumps(result, indent=1) + "\n")
    return 0 if len(result["steps"]) == len(STEPS) and not result["steps"][-1]["exit_code"] else 1


if __name__ == "__main__":
    sys.exit(tables(Path(sys.argv[2])) if sys.argv[1:2] == ["tables"] else main())
