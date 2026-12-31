"""The project with its FHIR servers and gateways, on the DuckDB of PYTHONPATH, inside the sandbox (run E3 with servers).

with_servers.sh starts it. The order is that of the one job the CI had before it was divided. A step that fails does
not stop the others, except those that prepare the data."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

PREPARE = ["seed", "pbm", "ingest", "dbt"]
STEPS = [*PREPARE, "tables", "fhir-publish", "conformance", "fhir-reference-audit FHIR_AUDIT_DIR=data/fhir_reference_audit/initial", "fhir-api-check",
         "fhir-provider-api-check", "fhir-security-check", "fhir-prior-auth-check", "fhir-failure-check", "cdc-check", "change-batch-test",
         "dbt", "fhir-publish-check", "fhir-reference-audit FHIR_AUDIT_DIR=data/fhir_reference_audit/incremental"]
TABLES = """
import sys, pathlib; sys.path.insert(0, 'ingestion')
import json, lakehouse
con, target, out = lakehouse.connect(read_only=True), pathlib.Path(sys.argv[1]), {}
target.mkdir(parents=True)
for s, n, k in con.execute("SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_catalog = 'lakehouse' AND table_schema IN ('silver', 'gold') ORDER BY 1, 2").fetchall():
    f = f'{s}."{n}"'
    out[f'{s}.{n}'] = {'kind': k, 'rows': con.execute(f'SELECT count(*) FROM {f}').fetchall()[0][0], 'columns': {r[0]: r[1] for r in con.execute(f'DESCRIBE {f}').fetchall()}}
    con.execute(f"COPY (SELECT * FROM {f}) TO '{target}/{s}.{n}.parquet' (FORMAT parquet, COMPRESSION zstd)")
(target / 'tables.json').write_text(json.dumps(out, indent=1))
"""


def main() -> int:
    logs = Path("logs")
    logs.mkdir()
    done = []
    for i, step in enumerate(STEPS):
        command = [sys.executable, "-c", TABLES, "tables"] if step == "tables" else ["make", *step.split(), f"PY={sys.executable}"]
        started = time.monotonic()
        with open(logs / f"{i:02}-{step.split()[0]}.log", "w") as log:
            child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
            _, status, usage = os.wait4(child.pid, 0)
        done.append({"step": step, "exit_code": os.waitstatus_to_exitcode(status), "seconds": round(time.monotonic() - started, 1), "peak_rss_mb": usage.ru_maxrss // 1024})
        print(json.dumps(done[-1]), flush=True)
        Path("result.json").write_text(json.dumps(done, indent=1) + "\n")
        if done[-1]["exit_code"] and i < len(PREPARE):
            break
    return 0 if len(done) == len(STEPS) and not any(d["exit_code"] for d in done) else 1


if __name__ == "__main__":
    sys.exit(main())
