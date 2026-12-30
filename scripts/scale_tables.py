"""What a scale run computed, so that two runs can be compared: a campaign's control and its candidate.

    python scripts/scale_tables.py export DIR             from the lakehouse, at the end of a run (scripts/scale_benchmark.py)
    python scripts/scale_tables.py compare A B OUT.json   two of those directories, of the same scale factor

Of every table and view of the lakehouse, DIR/tables.json has the rows, the columns, and for each column a fingerprint of its
values, whatever their order; and one of the whole rows, without the columns that are of the run and not of the data (OF_THE_RUN).
For floating-point columns also the least, the greatest and the sum. The tables of the identity decisions are there whole, in
Parquet: links, clusters, review pairs and duplicates are compared one by one, and their scores by how much they differ.

`compare` does not judge: it says everything that differs, also in the columns of the run, and by how much. What may differ is in
docs/phase-13-approval.md (Tolerances)."""

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Times of loading, identifiers of a load, positions in PostgreSQL's log, and what is measured of a run.
OF_THE_RUN = {"_loaded_at", "_run_id", "_commit_ts", "run_id", "started_at", "finished_at", "seconds", "updated_at", "observed_at",
              "first_observed_at", "last_observed_at", "last_load_at", "avg_seconds", "last_commit_at", "last_loaded_at", "p50_latency_seconds",
              "p95_latency_seconds", "max_latency_seconds", "max_seconds_between_syncs", "_lsn", "last_commit_lsn",
              "retained_bytes", "pending_bytes", "safe_wal_size", "p95_pending_mb", "max_pending_mb", "max_retained_mb", "last_retained_mb"}
WHOLE = re.compile(r"(gold|silver)\.(identity_.*|member_xref|pbm_duplicate_pairs)")
FLOATS = ("DOUBLE", "FLOAT")


def text(column: str) -> str:
    return f"coalesce(cast(\"{column}\" as varchar), chr(1))"


def fingerprint(value: str) -> str:
    return f"cast(sum(cast(md5_number_lower({value}) as hugeint)) as varchar)"


def describe(con, relation: str) -> dict:
    """The fingerprints of a table, in one pass over it."""
    columns = {r[0]: r[1] for r in con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()}
    stable = [c for c in columns if c not in OF_THE_RUN]
    wanted = {"rows": "count(*)", **{f"c:{c}": fingerprint(text(c)) for c in columns}}
    if stable:
        # Each value by its own digest: no two rows are the same text by the place where a value ends.
        wanted["row"] = fingerprint(" || ".join(f"md5({text(c)})" for c in stable))
    for c, kind in columns.items():
        if kind in FLOATS:
            wanted[f"n:{c}"] = f'[min("{c}"), max("{c}"), sum("{c}")]'
    values = dict(zip(wanted, con.execute(f"SELECT {', '.join(wanted.values())} FROM {relation}").fetchall()[0]))
    return {"rows": values["rows"], "types": columns, "columns": {c: values[f"c:{c}"] for c in columns}, "row": values.get("row"),
            "numbers": {c: values[f"n:{c}"] for c in columns if f"n:{c}" in values}}


def export(target: Path) -> None:
    sys.path.insert(0, str(ROOT / "ingestion"))
    import duckdb
    import lakehouse
    target.mkdir(parents=True)
    out = {}
    with lakehouse.connect(read_only=True) as con:
        for schema, name in con.execute("SELECT table_schema, table_name FROM information_schema.tables WHERE table_catalog = 'lakehouse' "
                                        "AND table_schema IN ('bronze', 'silver', 'gold') ORDER BY 1, 2").fetchall():
            full = f"{schema}.{name}"
            out[full] = describe(con, f'{schema}."{name}"')
            if WHOLE.fullmatch(full):
                path = target / f"{full}.parquet"
                con.execute(f"COPY (SELECT * FROM {schema}.\"{name}\") TO '{path}' (FORMAT parquet, COMPRESSION zstd)")
                out[full]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (target / "tables.json").write_text(json.dumps({"duckdb": duckdb.__version__, "tables": out}, indent=1) + "\n")
    print(f"{len(out)} tables, {sum(t['rows'] for t in out.values()):,} rows; {sum('sha256' in t for t in out.values())} of them whole")


def paired(con, a: str, b: str, types: dict[str, str]) -> dict:
    """Two whole tables: the rows without the scores as sets, and then how much the scores of each pair of rows differ."""
    floats = [c for c, kind in types.items() if kind in FLOATS]
    keys = [c for c in types if c not in floats and c not in OF_THE_RUN]
    names = ", ".join(f'"{c}"' for c in keys)
    sides = [f"SELECT {names} FROM read_parquet('{p}')" for p in (a, b)]
    only = [con.execute(f"SELECT count(*) FROM ({x} EXCEPT ALL {y})").fetchall()[0][0] for x, y in (sides, sides[::-1])]
    out = {"decisions_only_in_one": only}
    if floats:
        rows, distinct = con.execute(f"SELECT (SELECT count(*) FROM ({sides[0]})), (SELECT count(*) FROM (SELECT DISTINCT * FROM ({sides[0]})))").fetchall()[0]
        if rows != distinct:
            return {**out, "scores": "not paired: the other columns do not identify a row"}
        on = " AND ".join(f'a."{c}" IS NOT DISTINCT FROM b."{c}"' for c in keys)
        # Relative above 1, as the tolerance is; a value that only one side has is not a small difference.
        measures = ", ".join(f"""max(abs(a."{c}" - b."{c}") / greatest(1, abs(a."{c}"))), max(abs(a."{c}" - b."{c}")),
            count(*) FILTER ((a."{c}" IS NULL) <> (b."{c}" IS NULL)), count(*) FILTER (a."{c}" <> b."{c}")""" for c in floats)
        got = con.execute(f"SELECT count(*), {measures} FROM read_parquet('{a}') a JOIN read_parquet('{b}') b ON {on}").fetchall()[0]
        out["rows_paired"] = got[0]
        out["scores"] = {c: dict(zip(("greatest_difference", "greatest_absolute", "missing_in_one", "rows_that_differ"), got[1 + 4 * i:5 + 4 * i]))
                         for i, c in enumerate(floats)}
    return out


def compare(a: Path, b: Path) -> dict:
    import duckdb
    sides = [json.loads((p / "tables.json").read_text()) for p in (a, b)]
    first, second = (s["tables"] for s in sides)
    out = {"duckdb": [s["duckdb"] for s in sides], "tables": {}, "identity": {}}
    con = duckdb.connect(config={"autoinstall_known_extensions": "false", "autoload_known_extensions": "false"})
    for name in sorted(first.keys() | second.keys()):
        if name not in first or name not in second:
            out["tables"][name] = {"only_in": "a" if name in first else "b"}
            continue
        x, y = first[name], second[name]
        differ = [c for c in x["types"] if x["columns"][c] != y["columns"].get(c)]
        found = {"rows": [x["rows"], y["rows"]]} if x["rows"] != y["rows"] else {}
        if x["types"] != y["types"]:
            found["types"] = [x["types"], y["types"]]
        if differ:
            found["columns"] = differ
        if x["row"] != y["row"]:
            found["rows_differ"] = True
        if numbers := {c: [x["numbers"][c], y["numbers"].get(c)] for c in differ if c in x["numbers"]}:
            found["numbers"] = numbers
        out["tables"][name] = found
        if "sha256" in x and "sha256" in y:
            for path, table in ((a / f"{name}.parquet", x), (b / f"{name}.parquet", y)):
                if hashlib.sha256(path.read_bytes()).hexdigest() != table["sha256"]:
                    raise SystemExit(f"{path} is not the file of its list")
            out["identity"][name] = {"rows": [x["rows"], y["rows"]], **paired(con, str(a / f"{name}.parquet"), str(b / f"{name}.parquet"), x["types"])}
    different = {n: t for n, t in out["tables"].items() if t}
    of_the_run = [n for n, t in different.items() if t.keys() == {"columns"} | (t.keys() & {"numbers"}) and set(t["columns"]) <= OF_THE_RUN]
    out["summary"] = {"tables": len(out["tables"]), "equal": len(out["tables"]) - len(different), "only_columns_of_the_run": len(of_the_run),
                      "other_differences": sorted(different.keys() - set(of_the_run))}
    return out


def main() -> int:
    if sys.argv[1:2] == ["export"] and len(sys.argv) == 3:
        export(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["compare"] and len(sys.argv) == 5:
        found = compare(Path(sys.argv[2]), Path(sys.argv[3]))
        Path(sys.argv[4]).write_text(json.dumps(found, indent=1) + "\n")
        print(json.dumps(found["summary"], indent=1))
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
