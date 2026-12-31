"""How a revoked token reaches the gateway, measured both ways (item 10.2).

The Provider Access gateway is recreated with each revocation mode (REVOCATION_MODE):

  list        the revocation list, read every few seconds
  introspect  introspection (RFC 7662) on every request
  off         no revocation check (the baseline: what verifying the signature alone costs)

and for each one a provider reads its attribution list REQUESTS times one after another and
THREADS x REQUESTS times from parallel clients (p50/p95/p99 ms), then revokes a token and measures
how long until the gateway refuses it. The gateway is left in list mode. Writes
data/perf/revocation.json and appends a table to data/perf/report.md when it exists.

Usage (after make fhir-publish):
    python perf/revocation_bench.py [--requests 300] [--threads 4]
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fhir"))
from smart_client import AUTH_URL, assertion, post_form, token_request  # noqa: E402
sys.path.insert(0, str(ROOT / "ingestion"))
import lakehouse  # noqa: E402

GATEWAY = "http://localhost:8092/fhir"
SCOPE = "system/Group.rs system/Patient.rs"
OUT = ROOT / "data" / "perf" / "revocation.json"


def get(url: str, token: str) -> tuple[int, float]:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/fhir+json"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        e.read()
        status = e.code
    return status, (time.perf_counter() - t0) * 1000


def percentiles(ms: list[float]) -> dict:
    q = statistics.quantiles(ms, n=100)
    return {"n": len(ms), "p50": round(statistics.median(ms), 1), "p95": round(q[94], 1), "p99": round(q[98], 1)}


def recreate(mode: str) -> None:
    subprocess.run(["docker", "compose", "--profile", "api", "up", "-d", "--no-deps", "--force-recreate",
                    "fhir-gateway"], cwd=ROOT, check=True, capture_output=True,
                   env={**os.environ, "REVOCATION_MODE": mode})
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"{GATEWAY}/metadata", timeout=5).read()
            return
        except OSError:
            time.sleep(1)
    raise SystemExit(f"The gateway did not come back in {mode} mode")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--requests", type=int, default=300)
    ap.add_argument("--threads", type=int, default=4)
    args = ap.parse_args()
    con = lakehouse.connect(read_only=True)
    try:
        provider = con.execute("SELECT provider_id FROM gold.fhir_provider_group ORDER BY md5('42:' || provider_id) "
                               "LIMIT 1").fetchall()[0][0]
    finally:
        con.close()
    client, url = f"provider-{provider}", f"{GATEWAY}/Group/attribution-{provider}"
    results = {}
    try:
        for mode in ("off", "list", "introspect"):
            recreate(mode)
            token = token_request(client, SCOPE)[1]["access_token"]
            for _ in range(10):  # warm up (keys, connections)
                get(url, token)
            serial = [get(url, token) for _ in range(args.requests)]
            parallel: list = []
            lock = threading.Lock()

            def worker():
                own = [get(url, token) for _ in range(args.requests)]
                with lock:
                    parallel.extend(own)
            threads = [threading.Thread(target=worker) for _ in range(args.threads)]
            t0 = time.perf_counter()
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            wall = time.perf_counter() - t0
            revoked = token_request(client, SCOPE)[1]["access_token"]
            get(url, revoked)
            post_form(f"{AUTH_URL}/revoke", {"token": revoked, "client_assertion": assertion(client),
                                             "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:"
                                                                      "jwt-bearer"})
            t0, refused_after = time.perf_counter(), None
            while time.perf_counter() - t0 < 30:
                if get(url, revoked)[0] == 401:
                    refused_after = round(time.perf_counter() - t0, 2)
                    break
                time.sleep(0.1)
            results[mode] = {
                "errors": sum(1 for s, _ in serial + parallel if s != 200),
                "error_statuses": {str(k): v for k, v in sorted(
                    __import__("collections").Counter(s for s, _ in serial + parallel if s != 200).items())},
                "serial": percentiles([ms for _, ms in serial]),
                "parallel": {**percentiles([ms for _, ms in parallel]), "threads": args.threads,
                             "per_second": round(len(parallel) / wall, 1)},
                "revoked_refused_after_s": refused_after}
            print(mode, json.dumps(results[mode]), flush=True)
    finally:
        recreate("list")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"provider": provider, "requests": args.requests, "results": results}, indent=2))
    lines = ["", "## Revocation at the gateway (item 10.2)", "",
             f"The provider's attribution list read {args.requests} times in a row, then {args.threads} x "
             f"{args.requests} in parallel, per revocation mode; then a token revoked and the time until the "
             "gateway refuses it.", "",
             "| Mode | Errors | p50 ms | p95 ms | p99 ms | Parallel p50 ms | Parallel p95 ms | Parallel req/s | "
             "Revoked refused after |", "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for mode, r in results.items():
        s, p = r["serial"], r["parallel"]
        after = "never (no check)" if r["revoked_refused_after_s"] is None else f"{r['revoked_refused_after_s']} s"
        lines.append(f"| {mode} | {r['errors']} | {s['p50']} | {s['p95']} | {s['p99']} | {p['p50']} | {p['p95']} | "
                     f"{p['per_second']} | {after} |")
    report = ROOT / "data" / "perf" / "report.md"
    if report.exists():
        report.write_text(report.read_text() + "\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
