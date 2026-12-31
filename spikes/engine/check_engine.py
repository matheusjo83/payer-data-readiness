"""What a DuckDB version does with this project's extensions, time zones and DuckLake catalog, without
network and away from the project's data (item 13.1, docs/phase-13-plan.md).

    python check_engine.py run --extensions DIR --work DIR --out result.json [--project DIR] [--postgres BIN_DIR]
    python check_engine.py compare BEFORE.json AFTER.json

It runs on the version installed in the Python that calls it. DIR has the extension files, already
verified, as NAME.duckdb_extension. WORK must not exist: everything is written there. `run` is meant
for a process without network (unshare --user --net, or a container with none); it says if there is one.
With --project, this repository's own queries run too: the lambdas of dbt, the blocking analysis of the
benchmark and the record linkage, on people made here. With --postgres, DuckLake also keeps its
catalog in a PostgreSQL server that this program creates in WORK, reached by a socket only.
A catalog is created per run and never opened by another version. `compare` lists the answers that
differ: each has to be explained before a new version is used."""

import argparse
import datetime
import decimal
import gzip
import hashlib
import json
import os
import resource
import socket
import subprocess
import sys
import time
from pathlib import Path

import duckdb

LOADED = ("ducklake", "postgres_scanner", "httpfs", "aws")
# Part of the engine in some builds, a file in others: loaded if DIR has it.
OPTIONAL = ("icu",)
PROJECT = os.environ.get("CHECK_PROJECT", "")
POSTGRES = os.environ.get("CHECK_POSTGRES", "")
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


def files(extensions: Path) -> list[str]:
    return [*LOADED, *(n for n in OPTIONAL if (extensions / f"{n}.duckdb_extension").is_file())]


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
    platform = con.execute("PRAGMA platform").fetchall()[0][0]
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
    for name in files(extensions):
        con.execute(f"LOAD '{extensions / f'{name}.duckdb_extension'}'")
    return con


def settings(work: Path, extensions: Path) -> dict:
    """The settings that keep code out, as this version understands them, and whether they hold."""
    con = connect(work, extensions)
    names = ("autoinstall_known_extensions", "autoload_known_extensions", "allow_unsigned_extensions", "allow_community_extensions",
             "enable_external_access", "lock_configuration", "lambda_syntax", "TimeZone")
    values = dict(con.execute("SELECT name, value FROM duckdb_settings() WHERE name IN (SELECT unnest(?))", [list(names)]).fetchall())
    out = {"values": {n: values.get(n, "no such setting") for n in names if n != "TimeZone"}}

    def refused(connection, sql: str) -> str:
        try:
            connection.execute(sql)
            return "accepted"
        except duckdb.Error as e:
            return type(e).__name__
    # One byte changed in the middle: the signature is no longer of this file.
    data = bytearray((extensions / "httpfs.duckdb_extension").read_bytes())
    data[len(data) // 2] ^= 1
    (work / "altered").mkdir()
    altered = work / "altered/httpfs.duckdb_extension"
    altered.write_bytes(data)
    fresh = duckdb.connect(config=OFFLINE)
    out["altered_extension"] = refused(fresh, f"LOAD '{altered}'")
    out["unsigned_allowed_later"] = refused(fresh, "SET allow_unsigned_extensions = true")
    fresh.execute("SET enable_external_access = false")
    out["file_without_external_access"] = refused(fresh, f"SELECT * FROM read_text('{__file__}')")
    fresh.execute("SET lock_configuration = true")
    out["change_of_locked_settings"] = refused(fresh, "SET threads = 1")
    fresh.close()
    con.close()
    for name in ("altered_extension", "unsigned_allowed_later", "file_without_external_access", "change_of_locked_settings"):
        need(out[name] != "accepted", name)
    return out


def open_result(work: Path, extensions: Path) -> dict:
    """What a row fetched from a result, and the rest left there, does to the next call on the connection."""
    out = {}
    for name, call in (("execute", lambda c: c.execute("SELECT 1").fetchall()), ("sql", lambda c: c.sql("SELECT 1").fetchall()),
                       ("register", lambda c: c.register("x", c.cursor().sql("SELECT 1").to_arrow_table())), ("commit", lambda c: c.commit()),
                       ("cursor", lambda c: c.cursor().execute("SELECT 1").fetchall())):
        con = duckdb.connect(config=OFFLINE)
        if name == "commit":
            con.begin()
        con.execute("SELECT 1").fetchone()
        try:
            call(con)
            out[name] = "works"
        except duckdb.Error as e:
            out[name] = type(e).__name__
        con.close()
    return out


def without_extensions(work: Path, extensions: Path) -> dict:
    """What the engine alone does with time zones: whether ICU has to be provided."""
    con = duckdb.connect(config={**OFFLINE, "extension_directory": str(work / "extensions-none")})
    out = {}
    for name, sql in (("set_zone", "SET TimeZone = 'America/Sao_Paulo'"), ("zoned_to_date", "SELECT (TIMESTAMPTZ '2026-02-15 23:30:00-03')::DATE"),
                      ("at_time_zone", "SELECT TIMESTAMPTZ '2026-02-15 23:30:00-03' AT TIME ZONE 'UTC'"), ("collation", "SELECT 'a' COLLATE pt")):
        try:
            con.execute(sql).fetchall()
            out[name] = "works"
        except duckdb.Error as e:
            out[name] = type(e).__name__
    con.close()
    return out


def loaded_extensions(work: Path, extensions: Path) -> dict:
    con = connect(work, extensions)
    rows = con.execute("SELECT extension_name, install_mode, extension_version FROM duckdb_extensions() WHERE loaded "
                       "ORDER BY 1").fetchall()
    con.close()
    from_files = {n for n, mode, _ in rows if mode != "STATICALLY_LINKED"}
    need(set(LOADED) <= from_files <= set(files(extensions)), f"loaded from files: {sorted(from_files)}")
    need(not list((work / "extensions-none").rglob("*.duckdb_extension")), "something was installed")
    return {"from_files": sorted(from_files), "built_in": sorted({n for n, *_ in rows} - from_files),
            "versions": {n: v for n, _, v in rows if n in files(extensions)}}


def time_zones(work: Path, extensions: Path) -> dict:
    con = connect(work, extensions)
    out = {}
    for zone in ("UTC", "America/Sao_Paulo", "America/New_York"):
        con.execute(f"SET TimeZone = '{zone}'")
        for name, query in ZONES.items():
            try:
                out[f"{zone}: {name}"] = con.execute(query).fetchall()[0][0]
            except duckdb.Error as e:
                out[f"{zone}: {name}"] = f"error: {type(e).__name__}"
    con.close()
    return out


def arrow(work: Path, extensions: Path) -> dict:
    """Both ways: types and values of a table with the kinds of column the project has."""
    import pyarrow as pa

    con = connect(work, extensions)
    con.execute("SET TimeZone = 'UTC'")
    source = con.sql("""SELECT i::INTEGER AS i, i::BIGINT * 1000000007 AS big, (i / 7.0)::DOUBLE AS d, (i * 0.01)::DECIMAL(12,2) AS money,
        CASE WHEN i % 5 = 0 THEN NULL ELSE 'é' || i END AS s, DATE '2026-01-01' + i::INTEGER AS day, i % 3 = 0 AS flag,
        TIMESTAMP '2026-01-01' + INTERVAL (i) SECOND AS naive, TIMESTAMPTZ '2026-01-01 00:00:00+00' + INTERVAL (i) SECOND AS zoned,
        [i, NULL, i + 1] AS l, {'a': i, 'b': [{'c': 'x' || i}]} AS st, MAP {'k': i} AS m, ('b' || i)::BLOB AS bin
        FROM range(5000) r(i) ORDER BY i""")
    types = [str(t) for t in source.types]
    table = source.to_arrow_table()
    need(isinstance(table, pa.Table) and table.num_rows == 5000, "not a whole Arrow table")
    con.register("back", table)
    returned = con.sql("SELECT * FROM back ORDER BY i")
    same = con.execute("SELECT count(*) FROM (SELECT * FROM source EXCEPT ALL SELECT * FROM back)").fetchall()[0][0]
    first = table.slice(3, 1).to_pylist()[0]
    plain = {k: v.isoformat() if isinstance(v, (datetime.date, datetime.datetime)) else str(v) if isinstance(v, (decimal.Decimal, bytes)) else v
             for k, v in first.items()}
    out = {"types": types, "arrow_types": [str(f.type) for f in table.schema], "types_back": [str(t) for t in returned.types],
           "rows_changed": same, "row": repr(plain), "reader_batches": sum(b.num_rows for b in con.sql("SELECT * FROM back").to_arrow_reader(1000))}
    con.close()
    need(same == 0, f"{same} rows changed on the way through Arrow")
    return out


PEOPLE = """SELECT source_dataset, unique_id, first_name, first_name AS first_name_canonical, last_name, birth_date, gender, zip_code, 'TX' AS state FROM (
    SELECT s AS source_dataset, s || '-' || i AS unique_id, ['ana','bob','carl','dora','eve','finn','gil','hugo','iris','jon'][1 + (hash(i, 1) % 10)::INTEGER] AS first_name,
           ['smith','jones','brown','lima','silva','costa','reed','hall','young','king'][1 + (hash(i, 2) % 10)::INTEGER]
               || CASE WHEN s = 'pbm' AND i % 17 = 0 THEN 'x' ELSE '' END AS last_name,
           DATE '1940-01-01' + (hash(i, 3) % 25000)::INTEGER AS birth_date, ['male','female'][1 + (hash(i, 4) % 2)::INTEGER] AS gender,
           lpad((78700 + hash(i, 5) % 60)::VARCHAR, 5, '0') AS zip_code
    FROM range(1500) r(i), (VALUES ('legacy'), ('pbm')) v(s))"""


def project_queries(work: Path, extensions: Path) -> dict:
    """The project's own SQL and models, as they are in the repository, on people made here. `hash` differs
    between versions, so the people come from a file written once, by the version tested first."""
    root = Path(PROJECT)
    done = subprocess.run([sys.executable, "-B", str(root / "scripts/test_sql_lambdas.py")], capture_output=True, text=True)
    need(done.returncode == 0, f"lambdas: {done.stderr[-400:]}")
    sys.path[:0] = [str(root / "scripts"), str(root / "ingestion")]
    import scale_benchmark

    con = connect(work, extensions, threads="2")
    given = extensions / "people.parquet"
    if not given.is_file():
        given = work / "people.parquet"
        con.execute(f"COPY ({PEOPLE} ORDER BY source_dataset, unique_id) TO '{given}'")
    people = con.sql(f"SELECT * FROM read_parquet('{given}') ORDER BY source_dataset, unique_id").to_arrow_table()
    con.close()
    with duckdb.connect(config=OFFLINE) as fresh:
        pairs = scale_benchmark.count_pairs(fresh, people)

    class Dbt:
        """What the two models ask of dbt."""
        def __init__(self, con, tables):
            self.con, self.tables = con, tables

        def config(self, **_):
            pass

        def ref(self, name):
            return self.con.from_arrow(self.tables[name])

    out = {"lambda_tests": done.stderr.strip().splitlines()[-1], "pairs": pairs}
    tables = {"identity_people": people}
    for name in ("identity_matches_splink", "identity_pbm_duplicates_splink"):
        with duckdb.connect(config=OFFLINE) as fresh:
            result = scale_benchmark.load_module(name).model(Dbt(fresh, tables), fresh)
            tables[name] = result.to_arrow_table() if hasattr(result, "to_arrow_table") else result
        rows = sorted(json.dumps({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()}, sort_keys=True, default=str)
                      for row in tables[name].to_pylist())
        out[name] = {"rows": len(rows), "content_6_decimals": hashlib.md5("\n".join(rows).encode()).hexdigest()}
    return out


def lake_options(data: Path) -> str:
    """The catalog stays in format 1.0: DuckLake for 2.x creates 1.1 unless told otherwise."""
    return f"(DATA_PATH '{data}'" + (", DUCKLAKE_VERSION '1.0')" if int(duckdb.__version__.split(".")[0]) >= 2 else ")")


def attach_new(work: Path, extensions: Path):
    con = connect(work, extensions)
    con.execute(f"ATTACH 'ducklake:{work / 'catalog.db'}' AS lake {lake_options(work / 'lake')}")
    return con


def table_state(con) -> list:
    return list(con.execute("SELECT count(*), sum(id)::BIGINT, md5(string_agg(id || ':' || coalesce(name, '-'), ',' ORDER BY id)) "
                            "FROM lake.t").fetchall()[0])


def reopened(work: Path, extensions: Path, snapshot: int) -> dict:
    con = attach_new(work, extensions)
    out = {"state": table_state(con),
           "snapshot": list(con.execute(f"SELECT count(*), sum(id)::BIGINT FROM lake.t AT (VERSION => {snapshot})").fetchall()[0]),
           "format": con.execute("SELECT value FROM __ducklake_metadata_lake.ducklake_metadata WHERE key = 'version'").fetchall()[0][0]}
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
    first = con.execute("SELECT max(snapshot_id) FROM ducklake_snapshots('lake')").fetchall()[0][0]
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


def postgres_catalog(work: Path, extensions: Path) -> dict:
    """The project's arrangement: a catalog in PostgreSQL, Parquet files, several processes. Maintenance too."""
    binaries, data, sockets = Path(POSTGRES), work / "pgdata", work / "pg"
    sockets.mkdir()

    def pg(*command):
        done = subprocess.run([str(binaries / command[0]), *map(str, command[1:])], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        need(done.returncode == 0, f"{command[0]}: {done.stderr[-300:]}")
        return done.stdout.strip()

    pg("initdb", "-D", data, "-U", "lake", "--auth=trust", "--no-sync", "-E", "UTF8", "--locale=C.UTF-8")
    subprocess.run([str(binaries / "pg_ctl"), "-D", str(data), "-w", "-l", str(work / "pg.log"), "-o",
                    f"-k {sockets} -c listen_addresses='' -c fsync=off", "start"], check=True, stdout=subprocess.DEVNULL)
    try:
        pg("createdb", "-h", sockets, "-U", "lake", "lake")
        target = f"ducklake:postgres:host={sockets} user=lake dbname=lake"

        def attach():
            con = connect(work, extensions)
            con.execute(f"ATTACH '{target}' AS lake {lake_options(work / 'pglake')}")
            return con

        con = attach()
        con.execute("CREATE TABLE lake.t AS SELECT i::INTEGER AS id, 'n' || i AS name, i * 0.01::DECIMAL(10,2) AS amount FROM range(200000) r(i)")
        first = con.execute("SELECT max(snapshot_id) FROM ducklake_snapshots('lake')").fetchall()[0][0]
        con.execute("DELETE FROM lake.t WHERE id % 1000 = 1")
        con.execute("BEGIN")
        con.execute("DELETE FROM lake.t")
        con.execute("ROLLBACK")
        # Four processes add to the same table at once: DuckLake retries, and no row may be lost.
        code = ("import sys, duckdb; sys.path.insert(0, sys.argv[1]); import check_engine as c; from pathlib import Path\n"
                "con = c.connect(Path(sys.argv[2]), Path(sys.argv[3])); con.execute('SET ducklake_max_retry_count = 100')\n"
                "con.execute(f\"ATTACH '{sys.argv[4]}' AS lake {c.lake_options(sys.argv[5])}\")\n"
                "for k in range(5): con.execute(f'INSERT INTO lake.t SELECT 1000000 + {int(sys.argv[6])} * 1000 + {k}, NULL, 0')\n")
        writers = [subprocess.Popen([sys.executable, "-c", code, str(Path(__file__).parent), str(work), str(extensions), target,
                                     str(work / "pglake"), str(n)], stderr=subprocess.PIPE, text=True) for n in range(4)]
        errors = [w.communicate()[1][-600:] for w in writers]
        need(not any(w.returncode for w in writers), f"concurrent writers: {errors}")
        state = table_state(con)
        need(state[0] == 199800 + 20, f"{state[0]} rows after the concurrent writers")
        need(con.execute(f"SELECT count(*) FROM lake.t AT (VERSION => {first})").fetchall()[0][0] == 200000, "the first snapshot changed")
        before = len(list((work / "pglake").rglob("*.parquet")))
        con.execute("CALL ducklake_merge_adjacent_files('lake')")
        con.execute("CALL ducklake_expire_snapshots('lake', older_than => now())")
        con.execute("CALL ducklake_cleanup_old_files('lake', cleanup_all => true)")
        need(table_state(con) == state, "maintenance changed the table")
        con.close()
        con = attach()
        need(table_state(con) == state, "another content after reopening")
        version = pg("psql", "-h", sockets, "-U", "lake", "-At", "-c", "SELECT value FROM ducklake_metadata WHERE key = 'version'", "lake")
        out = {"format": version, "server": pg("postgres", "--version"), "rows": state[0], "content": state[2],
               "files_before_and_after_maintenance": [before, len(list((work / "pglake").rglob("*.parquet")))]}
        con.close()
        return out
    finally:
        subprocess.run([str(binaries / "pg_ctl"), "-D", str(data), "-m", "immediate", "stop"], stdout=subprocess.DEVNULL)


def workload(work: Path, extensions: Path) -> dict:
    """The same join and aggregation, three times: a first idea of time and memory, not a benchmark."""
    con = connect(work, extensions, threads="4", memory_limit="2GB", temp_directory=str(work / "tmp"))
    seconds = []
    for _ in range(3):
        started = time.monotonic()
        answer = con.execute("SELECT count(*), sum(n)::BIGINT FROM (SELECT a.i % 100003 AS k, count(*) AS n FROM range(6000000) a(i) "
                             "JOIN range(300000) b(i) ON a.i % 300000 = b.i GROUP BY 1)").fetchall()[0]
        seconds.append(round(time.monotonic() - started, 3))
    con.close()
    return {"answer": list(answer), "median_seconds": sorted(seconds)[1],
            "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}


def run(extensions: Path, work: Path) -> dict:
    work.mkdir(parents=True)
    out = {"duckdb": duckdb.__version__, "network": has_network(), "checks": {}, "failed": {}, "seconds": {},
           "extension_files": {n: hashlib.sha256((extensions / f"{n}.duckdb_extension").read_bytes()).hexdigest() for n in files(extensions)}}
    checks = [missing_extension, settings, loaded_extensions, without_extensions, open_result, time_zones, arrow, catalog, workload]
    checks += [project_queries] if PROJECT else []
    checks += [postgres_catalog] if POSTGRES else []
    for check in checks:
        try:
            started = time.monotonic()
            out["checks"][check.__name__] = check(work, extensions)
            out["seconds"][check.__name__] = round(time.monotonic() - started, 2)
        except Exception as e:      # any failure is a result here, and the other checks go on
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
    r.add_argument("--project", type=Path)
    r.add_argument("--postgres", type=Path)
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
    global PROJECT, POSTGRES
    PROJECT, POSTGRES = str(args.project or ""), str(args.postgres or "")
    result = run(args.extensions.resolve(), args.work.resolve())
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
