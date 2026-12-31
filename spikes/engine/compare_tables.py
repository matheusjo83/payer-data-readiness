"""Compare what two runs of pipeline_run.py left: every table, column by column, and the dbt results.

    python compare_tables.py BEFORE AFTER OUT.json [--not-compared volatile.json]

Nothing is rounded. A table is equal if each of its rows is in the other as many times. If not, the report says
which columns differ, in how many rows, and for numbers how much at the most when the rows can be paired.
--not-compared is the report of two runs of the same thing: the columns that differ there are times
and identifiers of a run, are left out, and are named in the report. It has to run with one DuckDB
version for both, in the sandbox."""

import argparse
import json
import sys
from pathlib import Path

import duckdb


def quoted(names) -> str:
    return ", ".join(f'"{n}"' for n in names)


def table(con, a: Path, b: Path, skip: set) -> dict:
    sides = [f"read_parquet('{p}')" for p in (a, b)]
    columns = [{r[0]: r[1] for r in con.execute(f"DESCRIBE SELECT * FROM {s}").fetchall()} for s in sides]
    rows = [con.execute(f"SELECT count(*) FROM {s}").fetchall()[0][0] for s in sides]
    out = {"rows": rows}
    if columns[0] != columns[1]:
        out["columns_or_types"] = {c: [columns[0].get(c), columns[1].get(c)] for c in columns[0].keys() | columns[1].keys()
                                   if columns[0].get(c) != columns[1].get(c)}
    used = [c for c in columns[0] if c in columns[1] and c not in skip]
    if skip & columns[0].keys():
        out["not_compared"] = sorted(skip & columns[0].keys())
    if not used:
        return out

    def only(names):
        s = [f"SELECT {quoted(names)} FROM {side}" for side in sides]
        return [con.execute(f"SELECT count(*) FROM ({x} EXCEPT ALL {y})").fetchall()[0][0] for x, y in (s, s[::-1])]

    different = only(used)
    if any(different):
        out["rows_only_in_one"] = different
        out["columns"] = {c: d for c in used if any(d := only([c]))}
        # Rows paired by the columns that are equal, if those identify them.
        keys = [c for c in used if c not in out["columns"] and columns[0][c] in ("VARCHAR", "INTEGER", "BIGINT", "DATE")]
        numbers = [c for c in out["columns"] if columns[0][c] in ("DOUBLE", "FLOAT") or columns[0][c].startswith("DECIMAL")]
        if keys and numbers and rows[0] == con.execute(f"SELECT count(*) FROM (SELECT DISTINCT {quoted(keys)} FROM {sides[0]})").fetchall()[0][0]:
            on = " AND ".join(f'a."{k}" IS NOT DISTINCT FROM b."{k}"' for k in keys)
            largest = ", ".join(f'max(abs(a."{c}" - b."{c}"))' for c in numbers)
            out["largest_difference"] = dict(zip(numbers, con.execute(
                f"SELECT {largest} FROM {sides[0]} a JOIN {sides[1]} b ON {on}").fetchall()[0]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("before", type=Path)
    ap.add_argument("after", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--not-compared", type=Path)
    args = ap.parse_args()
    known = json.loads(args.not_compared.read_text())["tables"] if args.not_compared else {}
    con = duckdb.connect(config={"autoinstall_known_extensions": "false", "autoload_known_extensions": "false", "threads": 4,
                                 "memory_limit": "2GB", "temp_directory": str(args.out.parent / "spill")})
    report = {"duckdb": duckdb.__version__, "tables": {}, "dbt": {}}
    for directory in ("tables", "tables_after"):
        a, b = args.before / directory, args.after / directory
        listed = [json.loads((p / "tables.json").read_text()) for p in (a, b)]
        for name in sorted(listed[0].keys() | listed[1].keys()):
            key = f"{directory}/{name}"
            if name not in listed[0] or name not in listed[1]:
                report["tables"][key] = {"only_in": "before" if name in listed[0] else "after"}
            elif (a / f"{name}.parquet").is_file():
                report["tables"][key] = table(con, a / f"{name}.parquet", b / f"{name}.parquet", set(known.get(key, {}).get("columns", ())))
            else:
                report["tables"][key] = {"rows": [x[name]["rows"] for x in listed], "only_counted": True}
    for name in ("dbt_build", "dbt_incremental", "dbt_rebuild"):
        nodes = [{r["unique_id"]: (r["status"], r.get("failures")) for r in json.loads((p / f"{name}.json").read_text())["results"]}
                 for p in (args.before, args.after)]
        statuses = [r[0] for r in nodes[1].values()]
        report["dbt"][name] = {"nodes": [len(n) for n in nodes], "after": {s: statuses.count(s) for s in sorted(set(statuses))},
                               "different": {k: [nodes[0].get(k), nodes[1].get(k)] for k in sorted(nodes[0].keys() | nodes[1].keys())
                                             if nodes[0].get(k) != nodes[1].get(k)}}
    different = {k: v for k, v in report["tables"].items() if v.keys() - {"rows", "not_compared", "only_counted"} or
                 len(set(v.get("rows", [0]))) > 1}
    report["summary"] = {"tables": len(report["tables"]), "equal": len(report["tables"]) - len(different), "different": sorted(different)}
    args.out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    print(json.dumps(report["summary"], indent=1))
    return 1 if different or any(d["different"] for d in report["dbt"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
