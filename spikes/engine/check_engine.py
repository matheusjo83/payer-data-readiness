"""What a DuckDB version does with this project's extensions, time zones and DuckLake catalog, without
network and away from the project's data (item 13.1, docs/phase-13-plan.md).

    python check_engine.py run --extensions DIR --work DIR --out result.json
    python check_engine.py compare BEFORE.json AFTER.json

It runs on the version installed in the Python that calls it. DIR has the extension files, already
verified, as NAME.duckdb_extension. WORK must not exist: everything is written there. `run` is meant
for a process without network (unshare --user --net, or a container with none); it says if there is one.
A catalog is created per run and never opened by another version. `compare` lists the answers that
differ: each has to be explained before a new version is used."""

import argparse
import gzip
import hashlib
import json
import resource
import socket
import subprocess
import sys
import time
from pathlib import Path

import duckdb

LOADED = ("ducklake", "postgres_scanner", "httpfs", "aws")
OFFLINE = {"autoinstall_known_extensions": "false", "autoload_known_extensions": "false"}
ZONES = {
    "from_text": "SELECT TIMESTAMPTZ '2026-02-15 23:30:00-03'::VARCHAR",
    "to_naive": "SELECT (TIMESTAMPTZ '2026-02-15 23:30:00-03')::TIMESTAMP::VARCHAR",
    "to_date": "SELECT (TIMESTAMPTZ '2026-02-15 23:30:00-03')::DATE::VARCHAR",
    "naive_to_zoned": "SELECT (TIMESTAMP '2026-02-15 23:30:00')::TIMESTAMPTZ::VARCHAR",
    "at_time_zone": "SELECT (TIMESTAMPTZ '2026-02-15 23:30:00-03' AT TIME ZONE 'UTC')::VARCHAR",
    "to_timestamp": "SELECT to_timestamp(1771208999.5)::VARCHAR",
    "to_timestamp_type": "SELECT typeof(to_timestamp(0))",
    "current_timestamp_type": "SELECT typeof(current_timestamp)",
    "date_trunc_day": "SELECT date_trunc('day', TIMESTAMPTZ '2026-02-15 23:30:00-03')::VARCHAR",
    "day_across_a_clock_change": "SELECT (TIMESTAMPTZ '2026-03-07 12:00:00-05' + INTERVAL 1 DAY)::VARCHAR",
}


class Failed(Exception):
    pass


def need(condition, what: str) -> None:
    if not condition:
        raise Failed(what)


def has_network() -> bool:
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=2).close()
        return True
    except OSError:
        return False


def missing_extension(work: Path, extensions: Path) -> dict:
    """With the settings off, a query that needs an extension fails and names it, and nothing is
    installed. With them on and a local repository, it is installed: the check can tell the difference."""
    query = "SELECT * FROM read_csv('https://example.invalid/a.csv')"

    def attempt(name: str, config: dict) -> tuple[str, list[str]]:
        directory = work / name
        directory.mkdir()
        con = duckdb.connect(config={"extension_directory": str(directory), **config})
        try:
            con.execute(query)
            message = ""
        except duckdb.Error as e:
            message = str(e)
        finally:
            con.close()
        return message, sorted(p.name for p in directory.rglob("*.duckdb_extension"))

    message, files = attempt("extensions-off", OFFLINE)
    need("httpfs" in message and not files, f"the settings did not stop the installation: {message[:200]} {files}")
    con = duckdb.connect()
    platform = con.execute("PRAGMA platform").fetchone()[0]
    con.close()
    repository = work / "repository" / f"v{duckdb.__version__}" / platform
    repository.mkdir(parents=True)
    (repository / "httpfs.duckdb_extension.gz").write_bytes(
        gzip.compress((extensions / "httpfs.duckdb_extension").read_bytes(), 1))
    _, files = attempt("extensions-on", {"autoinstall_known_extensions": "true", "autoload_known_extensions": "true",
                                         "custom_extension_repository": str(work / "repository")})
    need(files == ["httpfs.duckdb_extension"], f"with the settings on nothing was installed: {files}")
    return {"names_the_extension": True, "installs_when_on": True}


def connect(work: Path, extensions: Path, **config):
    """Only the given files, by their paths, with INSTALL out of the way."""
    directory = work / "extensions-none"
    directory.mkdir(exist_ok=True)
    con = duckdb.connect(config={"extension_directory": str(directory), **OFFLINE, **config})
    for name in LOADED:
        con.execute(f"LOAD '{extensions / f'{name}.duckdb_extension'}'")
    return con


def loaded_extensions(work: Path, extensions: Path) -> dict:
    con = connect(work, extensions)
    rows = con.execute("SELECT extension_name, install_mode, extension_version FROM duckdb_extensions() WHERE loaded "
                       "ORDER BY 1").fetchall()
    con.close()
    from_files = {n for n, mode, _ in rows if mode != "STATICALLY_LINKED"}
    need(from_files == set(LOADED), f"loaded from files: {sorted(from_files)}")
    need(not list((work / "extensions-none").rglob("*.duckdb_extension")), "something was installed")
    return {"from_files": sorted(from_files), "built_in": sorted({n for n, *_ in rows} - from_files),
            "versions": {n: v for n, _, v in rows if n in LOADED}}


def time_zones(work: Path, extensions: Path) -> dict:
    con = connect(work, extensions)
    out = {}
    for zone in ("UTC", "America/Sao_Paulo", "America/New_York"):
        con.execute(f"SET TimeZone = '{zone}'")
        for name, query in ZONES.items():
            try:
                out[f"{zone}: {name}"] = con.execute(query).fetchone()[0]
            except duckdb.Error as e:
                out[f"{zone}: {name}"] = f"error: {type(e).__name__}"
    con.close()
    return out


def attach_new(work: Path, extensions: Path):
    con = connect(work, extensions)
    con.execute(f"ATTACH 'ducklake:{work / 'catalog.db'}' AS lake (DATA_PATH '{work / 'lake'}')")
    return con


def table_state(con) -> list:
    return list(con.execute("SELECT count(*), sum(id)::BIGINT, md5(string_agg(id || ':' || coalesce(name, '-'), ',' ORDER BY id)) "
                            "FROM lake.t").fetchone())


def reopened(work: Path, extensions: Path, snapshot: int) -> dict:
    con = attach_new(work, extensions)
    out = {"state": table_state(con),
           "snapshot": list(con.execute(f"SELECT count(*), sum(id)::BIGINT FROM lake.t AT (VERSION => {snapshot})").fetchone()),
           "format": con.execute("SELECT value FROM __ducklake_metadata_lake.ducklake_metadata WHERE key = 'version'").fetchone()[0]}
    con.close()
    return out


def written(work: Path, extensions: Path) -> dict:
    """A new catalog: changes, a transaction undone, and two that conflict."""
    def files_ok(con):
        files = [r[0] for r in con.execute("SELECT data_file FROM ducklake_list_files('lake', 't')").fetchall()]
        lost = [f for f in files if not Path(f).is_file()]
        need(files and not lost, f"files of the table: {len(files)}, missing: {len(lost)}")
        return len(files)

    con = attach_new(work, extensions)
    con.execute("CREATE TABLE lake.t AS SELECT i::INTEGER AS id, 'n' || i AS name, i * 0.01::DECIMAL(10,2) AS amount "
                "FROM range(200000) r(i)")
    first = con.execute("SELECT max(snapshot_id) FROM ducklake_snapshots('lake')").fetchone()[0]
    before = table_state(con)
    con.execute("UPDATE lake.t SET name = NULL WHERE id % 1000 = 0")
    con.execute("DELETE FROM lake.t WHERE id % 1000 = 1")
    con.execute("ALTER TABLE lake.t ADD COLUMN note VARCHAR")
    after = table_state(con)
    files_ok(con)
    con.execute("BEGIN")
    con.execute("INSERT INTO lake.t SELECT i, 'undone', 0, NULL FROM range(300000, 400000) r(i)")
    con.execute("ROLLBACK")
    need(table_state(con) == after, "a transaction undone changed the table")
    # Two transactions change the same rows: one must fail and leave the table as the other left it.
    one, two = con.cursor(), con.cursor()
    for c in (one, two):
        c.execute("BEGIN")
    for c in (one, two):
        c.execute("DELETE FROM lake.t WHERE id = 10")
    one.execute("COMMIT")
    try:
        two.execute("COMMIT")
        conflict = "accepted"
    except duckdb.Error as e:
        conflict = type(e).__name__
    need(conflict != "accepted", "two transactions deleted the same row and both were accepted")
    final, n_files = table_state(con), files_ok(con)
    need(final[0] == after[0] - 1, "the conflict left another number of rows")
    for c in (one, two, con):
        c.close()
    # 1.5.6 does not let go of a catalog kept in a file after a commit it refused, until the process ends.
    try:
        attach_new(work, extensions).close()
        again = True
    except duckdb.Error:
        again = False
    return {"first": first, "before": before, "final": final, "files": n_files, "conflict": conflict, "again": again}


def catalog(work: Path, extensions: Path) -> dict:
    """One process writes a new DuckLake catalog and ends; another reads its content, its first snapshot
    and its format."""
    def process(*args) -> dict:
        done = subprocess.run([sys.executable, __file__, *map(str, args)], capture_output=True, text=True)
        need(done.returncode == 0, f"{args[0]}: {done.stderr[-300:]}")
        return json.loads(done.stdout)

    w = process("write", extensions, work)
    seen = process("reopen", extensions, work, w["first"])
    need(seen["state"] == w["final"], "another content after reopening")
    need(seen["snapshot"] == w["before"][:2], "the first snapshot is no longer readable")
    return {"format": seen["format"], "rows": w["final"][0], "content": w["final"][2], "files": w["files"], "conflict": w["conflict"],
            "same_process_reopens_after_a_conflict": w["again"], "data_files_on_disk": len(list((work / "lake").rglob("*.parquet")))}


def workload(work: Path, extensions: Path) -> dict:
    """The same join and aggregation, three times: a first idea of time and memory, not a benchmark."""
    con = connect(work, extensions, threads="4", memory_limit="2GB", temp_directory=str(work / "tmp"))
    seconds = []
    for _ in range(3):
        started = time.monotonic()
        answer = con.execute("SELECT count(*), sum(n)::BIGINT FROM (SELECT a.i % 100003 AS k, count(*) AS n FROM range(6000000) a(i) "
                             "JOIN range(300000) b(i) ON a.i % 300000 = b.i GROUP BY 1)").fetchone()
        seconds.append(round(time.monotonic() - started, 3))
    con.close()
    return {"answer": list(answer), "median_seconds": sorted(seconds)[1],
            "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}


def run(extensions: Path, work: Path) -> dict:
    work.mkdir(parents=True)
    out = {"duckdb": duckdb.__version__, "network": has_network(), "checks": {}, "failed": {},
           "extension_files": {n: hashlib.sha256((extensions / f"{n}.duckdb_extension").read_bytes()).hexdigest() for n in LOADED}}
    for check in (missing_extension, loaded_extensions, time_zones, catalog, workload):
        try:
            out["checks"][check.__name__] = check(work, extensions)
        except (Failed, duckdb.Error, OSError) as e:
            out["failed"][check.__name__] = f"{type(e).__name__}: {str(e)[:400]}"
    if out["network"]:
        out["failed"]["network"] = "this process can reach the network"
    return out


def flat(value, prefix: str = "") -> dict:
    if isinstance(value, dict):
        return {k2: v2 for k, v in value.items() for k2, v2 in flat(v, f"{prefix}/{k}").items()}
    return {prefix: value}


def compare(before: dict, after: dict) -> list[tuple]:
    a, b = flat(before), flat(after)
    return [(k, a.get(k), b.get(k)) for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--extensions", type=Path, required=True)
    r.add_argument("--work", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("compare")
    c.add_argument("before", type=Path)
    c.add_argument("after", type=Path)
    for name in ("write", "reopen"):   # used by `run`, each in a process of its own
        o = sub.add_parser(name)
        o.add_argument("extensions", type=Path)
        o.add_argument("work", type=Path)
    o.add_argument("snapshot", type=int)
    args = ap.parse_args()
    if args.command in ("write", "reopen"):
        print(json.dumps(written(args.work, args.extensions) if args.command == "write" else
                         reopened(args.work, args.extensions, args.snapshot)))
        return 0
    if args.command == "compare":
        for key, a, b in compare(json.loads(args.before.read_text()), json.loads(args.after.read_text())):
            print(f"{key}\n  before {a}\n  after  {b}")
        return 0
    result = run(args.extensions.resolve(), args.work.resolve())
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
