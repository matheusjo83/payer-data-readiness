"""Check that the change batch is repeatable (legacy_db/seed/simulate_changes.py).

On the running legacy database (make up), in throwaway databases of their own:
the generator at small volumes, then the change batch with --seed and --as-of,
twice from the same start. Every legacy table must come out the same, row for row
(SHA-256 of its rows' md5 in sorted order), and the batch must have changed each
of the tables its events touch. A batch with another seed must change them
otherwise, so the comparison is not blind.

The generator records its parameters in data/generation/legacy.json; the file
as it was is put back afterwards, so the pipeline's run keeps its own.

    python scripts/change_batch_test.py
"""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
ADMIN_DSN = os.environ.get(
    "LEGACY_PG_DSN", "host=localhost port=5433 dbname=payer_legacy user=legacy password=legacy")
SCHEMA = ROOT / "legacy_db" / "init" / "01_schema.sql"
SIDECAR = ROOT / "data" / "generation" / "legacy.json"
TABLES = ["pln", "mbr_mstr", "elig_span", "prv", "clm_hdr", "clm_ln", "pa_req", "pa_doc", "mbr_cnsnt",
          "mbr_p2p_rvk"]
# The tables the batch's events write to.
CHANGED = ["mbr_mstr", "clm_hdr", "clm_ln", "pa_req", "mbr_cnsnt"]
VOLUMES = ["--members", "400", "--providers", "30", "--claims", "2000", "--prior-auths", "300"]
EVENTS, AS_OF = "400", "2026-09-28"


def dsn(db: str) -> str:
    return " ".join(p if not p.startswith("dbname=") else f"dbname={db}" for p in ADMIN_DSN.split())


def digests(db: str) -> dict:
    with psycopg.connect(dsn(db)) as conn:
        return {t: hashlib.sha256("\n".join(r[0] for r in conn.execute(
            f"SELECT md5(t::text) AS h FROM {t} t ORDER BY h")).encode()).hexdigest() for t in TABLES}


def run(db: str, *args: str) -> str:
    env = {**os.environ, "LEGACY_PG_DSN": dsn(db)}
    p = subprocess.run([sys.executable, *args], cwd=ROOT, env=env, capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f"{' '.join(args)} failed:\n{p.stdout}{p.stderr}")
    return p.stdout.strip().splitlines()[-1]


def batch(db: str, seed: int) -> tuple[dict, dict, str]:
    """A fresh database from the schema, the generator, the batch: digests before and after."""
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {db}")
        conn.execute(f"CREATE DATABASE {db}")
    with psycopg.connect(dsn(db), autocommit=True) as conn:
        conn.execute(SCHEMA.read_text())
    run(db, "legacy_db/seed/generate_legacy_data.py", "--seed", "42", *VOLUMES)
    before = digests(db)
    events = run(db, "legacy_db/seed/simulate_changes.py", "--events", EVENTS, "--duration", "0",
                 "--seed", str(seed), "--as-of", AS_OF)
    return before, digests(db), events


def main() -> None:
    saved = SIDECAR.read_bytes() if SIDECAR.is_file() else None
    dbs = ["change_batch_test_a", "change_batch_test_b", "change_batch_test_c"]
    failures, checks = [], 0

    def check(name, ok, detail=""):
        nonlocal checks
        checks += 1
        print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f": {detail}" if detail and not ok else ""))
        if not ok:
            failures.append(name)

    try:
        a0, a1, ea = batch(dbs[0], 42)
        b0, b1, eb = batch(dbs[1], 42)
        c0, c1, _ = batch(dbs[2], 43)
        check("the generator gives the same tables", a0 == b0, [t for t in TABLES if a0[t] != b0[t]])
        check("the same seed and date give the same events", ea == eb, f"{ea} | {eb}")
        check("the same seed and date give the same tables, row for row", a1 == b1,
              [t for t in TABLES if a1[t] != b1[t]])
        check("the batch changed every table its events write to", all(a0[t] != a1[t] for t in CHANGED),
              [t for t in CHANGED if a0[t] == a1[t]])
        check("another seed gives other changes", c0 == a0 and all(c1[t] != a1[t] for t in CHANGED),
              [t for t in CHANGED if c1[t] == a1[t]])
    finally:
        with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
            for db in dbs:
                conn.execute(f"DROP DATABASE IF EXISTS {db}")
        if saved is not None:
            SIDECAR.write_bytes(saved)
        elif SIDECAR.is_file():
            SIDECAR.unlink()
    print(f"Change batch: {checks - len(failures)} of {checks} checks passed")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
