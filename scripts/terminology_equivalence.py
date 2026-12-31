"""Check that the terminology check's current model gives what an earlier version
gave (item 8.2: the join plan changed, the semantics must not).

On the built lakehouse, both versions of gold.terminology_code_check run against
the same tables: the earlier one taken from git (--base, v3.5.0 by default) and
compiled by dbt (`dbt compile --inline`), the current one from the working tree.
Two levels are compared with EXCEPT ALL in both directions, so duplicate rows
count:

    rows       the model's `checked` step, one row per code in each resource
               (eob_id, service date, element, system, code, status, reason)
    aggregate  the earlier version's final select over its own rows against
               gold.terminology_code_check as the pipeline built it

and the rows with a null code, system or service date are counted on each side.
The earlier version is slow by design (its nested loop joins are what 8.2
removed): at 30x it takes about as long as the full build did. The scale
workflow runs it after the timed steps, when asked (input
terminology_equivalence_ref), so it does not change the benchmark's times.

Writes JSON (--out) and exits 1 if any comparison differs.

    python scripts/terminology_equivalence.py [--base v3.5.0] [--profiles-dir dbt]
        [--out data/terminology_equivalence.json]
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestion"))
import lakehouse  # noqa: E402

MODEL = "dbt/models/marts/quality/terminology_code_check.sql"
ROW_COLUMNS = "eob_id, service_date, element, code_system, code, status, reason"


def dbt_bin() -> str:
    return shutil.which("dbt") or str(Path(sys.executable).with_name("dbt"))


def compile_inline(sql: str, profiles_dir: Path) -> str:
    p = subprocess.run([dbt_bin(), "compile", "--quiet", "--profiles-dir", str(profiles_dir), "--inline", sql],
                       cwd=ROOT / "dbt", capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f"dbt compile failed:\n{p.stdout}{p.stderr}")
    return p.stdout


def split_final_select(compiled: str) -> tuple[str, str]:
    """(the query up to the `checked` step, the final select over `checked`)."""
    end = compiled.rindex("from checked")
    start = compiled.rindex("\nselect\n", 0, end)
    return compiled[:start], compiled[start:]


def rows_query(compiled: str) -> str:
    head, _ = split_final_select(compiled)
    return f"{head}\nselect {ROW_COLUMNS} from checked"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def apply_profile_settings(con, profiles_dir: Path) -> None:
    """The DuckDB settings of the dbt profile (the scale benchmark's memory limit
    and spill directory), so the earlier version runs as dbt would run it."""
    profile = yaml.safe_load((profiles_dir / "profiles.yml").read_text())
    out = profile["payer_data_readiness"]["outputs"]["local"]
    for key, value in (out.get("config_options") or {}).items():
        con.execute(f"SET {key} = '{value}'" if isinstance(value, str) else f"SET {key} = {value}")


def except_all(con, left: str, right: str) -> tuple[int, int]:
    one = con.execute(f"SELECT count(*) FROM (SELECT * FROM {left} EXCEPT ALL SELECT * FROM {right})").fetchall()[0][0]
    two = con.execute(f"SELECT count(*) FROM (SELECT * FROM {right} EXCEPT ALL SELECT * FROM {left})").fetchall()[0][0]
    return one, two


def nulls(con, table: str) -> dict:
    r = con.execute(f"SELECT count(*) FILTER (code IS NULL), count(*) FILTER (code_system IS NULL), "
                    f"count(*) FILTER (service_date IS NULL) FROM {table}").fetchall()[0]
    return {"code": r[0], "code_system": r[1], "service_date": r[2]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="v3.5.0", help="git ref of the earlier version (default v3.5.0)")
    ap.add_argument("--profiles-dir", type=Path, default=ROOT / "dbt")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "terminology_equivalence.json")
    args = ap.parse_args()
    profiles_dir = args.profiles_dir.resolve()

    base_sql = git("show", f"{args.base}:{MODEL}")
    head_sql = (ROOT / MODEL).read_text()
    base, head = compile_inline(base_sql, profiles_dir), compile_inline(head_sql, profiles_dir)

    con = lakehouse.connect(read_only=True)
    apply_profile_settings(con, profiles_dir)
    seconds = {}
    for name, compiled in (("base", base), ("head", head)):
        t = time.perf_counter()
        con.execute(f"CREATE TEMP TABLE {name}_rows AS {rows_query(compiled)}")
        seconds[name] = round(time.perf_counter() - t, 1)
    # The earlier version's own final select, over its own rows.
    _, final = split_final_select(base)
    con.execute("CREATE TEMP TABLE base_aggregate AS " + final.replace("from checked", "from base_rows"))
    con.execute(f"CREATE TEMP TABLE built AS SELECT * FROM {lakehouse.ALIAS}.gold.terminology_code_check")

    row_diff = except_all(con, "base_rows", "head_rows")
    agg_diff = except_all(con, "base_aggregate", "built")
    count = lambda t: con.execute(f"SELECT count(*) FROM {t}").fetchall()[0][0]  # noqa: E731
    report = {
        "base": {"ref": args.base, "commit": git("rev-parse", f"{args.base}^{{commit}}")},
        "head": {"commit": git("rev-parse", "HEAD"), "model_changed_in_worktree": bool(git("status", "--porcelain", MODEL))},
        "rows": {"base": count("base_rows"), "head": count("head_rows"),
                 "base_except_all_head": row_diff[0], "head_except_all_base": row_diff[1],
                 "nulls_base": nulls(con, "base_rows"), "nulls_head": nulls(con, "head_rows")},
        "aggregate": {"base": count("base_aggregate"), "built": count("built"),
                      "base_except_all_built": agg_diff[0], "built_except_all_base": agg_diff[1]},
        "seconds": {"base_rows": seconds["base"], "head_rows": seconds["head"],
                    "note": "measured here, outside dbt and after the benchmark's timed steps"},
        "equal": row_diff == (0, 0) and agg_diff == (0, 0),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    print(f"Terminology check {args.base} vs this commit: "
          f"{'equal' if report['equal'] else 'DIFFERENT'} (rows {row_diff}, aggregate {agg_diff})")
    return 0 if report["equal"] else 1


if __name__ == "__main__":
    sys.exit(main())
