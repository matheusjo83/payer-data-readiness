"""The FHIR APIs at scale (item 9.0, a spike: measured, not gated).

Can the two HAPI FHIR servers hold the data of a scale factor, and what would
PostgreSQL change? Run after scripts/scale_benchmark.py has built gold at that
factor, once per database:

    h2        the servers on HAPI's embedded H2 database, in memory
              (docker-compose.hapi-h2.yml), as they were before item 11.2
    postgres  the servers as they are (docker-compose.yml, since item 11.2):
              PostgreSQL 16, one container, one database per server, HAPI's
              PostgreSQL dialect

Steps, each timed while docker stats samples the HAPI containers (and the
PostgreSQL one):

    startup   the servers, the authorization server and the gateways started
              empty (as make fhir-up), until both gateways answer
    publish   every gold model each server holds (as make fhir-publish: through the
              gateways, with the admin clients, transactions of 500), server by
              server and model by model, one after the other so that each load is
              timed on its own; the rows are read from the lakehouse in batches
    probe     a few reads through the gateways (admin): the total of each type and
              a page of claims, five times each (the median)

and, after them, the disk each database takes: the containers' writable layer
(docker inspect --size: H2's files are there), and with PostgreSQL the size of
each database. A time budget (--budget-minutes) bounds the publish: past it the
load stops where it is, and the report says how far it got and at what rate.

Writes data/scale/<factor>x/api_<store>.json. Leaves the API containers removed,
with their volumes; the legacy database and the lakehouse are not touched.

Usage (from the repository root, after make scale SCALE=<factor>):
    python scripts/scale_api.py --factor 10 --store h2 [--budget-minutes 120]
"""

import argparse
from contextlib import contextmanager
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fhir"))
sys.path.insert(0, str(ROOT / "ingestion"))
import lakehouse  # noqa: E402
import publish  # noqa: E402
from smart_client import BackendClient  # noqa: E402

SERVICES = ["fhir-server", "fhir-server-provider", "fhir-auth", "fhir-gateway-patient", "fhir-gateway",
            "fhir-gateway-expiry"]
CONTAINERS = {"fhir-server": "payer-fhir-server", "fhir-server-provider": "payer-fhir-server-provider",
              "fhir-db": "payer-fhir-db"}
BATCH = 500


def compose_files(store: str) -> list[str]:
    files = ["-f", "docker-compose.yml"]
    return files + (["-f", "docker-compose.hapi-h2.yml"] if store == "h2" else [])


def compose(store: str, *args: str) -> None:
    subprocess.run(["docker", "compose", *compose_files(store), "--profile", "api", *args], cwd=ROOT, check=True)


def remove_api() -> None:
    """The API containers and their anonymous volumes (H2's files, PostgreSQL's data), by
    name: a compose down would also stop the legacy database and the lakehouse catalog,
    which have no profile."""
    compose("postgres", "rm", "--stop", "--force", "--volumes", *SERVICES, "fhir-db")
    # PostgreSQL's data is in a named volume (item 11.2), which rm --volumes keeps.
    project = json.loads(subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=ROOT, check=True,
                                        capture_output=True, text=True).stdout)["name"]
    subprocess.run(["docker", "volume", "rm", "-f", f"{project}_fhir_db_data"], check=True, capture_output=True)


class Sampler:
    """Peak memory and mean CPU of the containers, per step (docker stats, every second)."""

    def __init__(self):
        self.step, self.samples = None, {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def _mb(text: str) -> float:
        value = text.strip()
        for unit, factor in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("B", 1 / 1048576)):
            if value.endswith(unit):
                return float(value[: -len(unit)]) * factor
        return float(value)

    def _run(self) -> None:
        names = {v: k for k, v in CONTAINERS.items()}
        while not self._stop.is_set():
            step = self.step
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{json .}}"],
                                 capture_output=True, text=True).stdout
            for line in out.splitlines():
                try:
                    s = json.loads(line)
                    mem, cpu = self._mb(s["MemUsage"].split("/")[0]), float(s["CPUPerc"].rstrip("%"))
                except (ValueError, KeyError):
                    continue
                if step and s.get("Name") in names:
                    self.samples.setdefault(step, {}).setdefault(names[s["Name"]], []).append((mem, cpu))
            self._stop.wait(1.0)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=60)

    def summary(self, step: str) -> dict:
        return {c: {"peak_mem_mb": round(max(m for m, _ in s), 1), "mean_cpu_pct": round(statistics.mean(
            c2 for _, c2 in s), 1), "samples": len(s)} for c, s in self.samples.get(step, {}).items()}


def writable_layer_bytes(container: str) -> int | None:
    out = subprocess.run(["docker", "inspect", "--size", "--format", "{{.SizeRw}}", container],
                         capture_output=True, text=True)
    return int(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip().isdigit() else None


def database_bytes(db: str) -> int | None:
    out = subprocess.run(["docker", "exec", CONTAINERS["fhir-db"], "psql", "-U", "hapi", "-d", "hapi_patient",
                          "-Atc", f"SELECT pg_database_size('{db}')"], capture_output=True, text=True)
    return int(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip().isdigit() else None


def timed_get(url: str, client: BackendClient) -> tuple[float, dict]:
    started = time.perf_counter()
    status, body = publish.request("GET", url, client=client)
    return time.perf_counter() - started, body if status == 200 else {}



@contextmanager
def publication_inputs(out):
    if os.environ.get("EVIDENCE_PIPELINE_COMMIT") and not hasattr(publish, "checked_publications"):
        # A pinned pre-Phase-12 pipeline retains its original publication behavior.
        with lakehouse.connect(read_only=True) as con:
            params = [json.loads(p.read_text()) for p in sorted((ROOT / publish.SEARCH_PARAMETERS).glob("*.json"))]
            yield dict.fromkeys(publish.SERVERS, con), params
        return
    chosen = [(name, *spec) for name, spec in publish.SERVERS.items()]
    with publish.checked_publications(chosen, out.parent / f"reference_integrity_{out.stem}") as inputs:
        yield inputs

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--factor", type=int, required=True)
    ap.add_argument("--store", choices=["h2", "postgres"], required=True)
    ap.add_argument("--budget-minutes", type=float, default=120, help="time allowed for the publish")
    args = ap.parse_args()
    out = ROOT / "data" / "scale" / f"{args.factor}x" / f"api_{args.store}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {"factor": args.factor, "store": args.store, "budget_minutes": args.budget_minutes, "steps": {},
              "loads": [], "complete": True}

    def save():
        out.write_text(json.dumps(report, indent=2))

    sampler = Sampler()
    sampler.start()
    try:
        remove_api()  # servers left from an earlier run, on either database
        for d in ("endpoints", "gateway"):  # mounted by the gateways: created here, not by docker as root
            (ROOT / "data" / "fhir_auth" / d).mkdir(parents=True, exist_ok=True)
        sampler.step, started = "startup", time.time()
        compose(args.store, "up", "-d", "--build", "--force-recreate", *SERVICES, "fhir-db")
        for _, (base, *_rest) in publish.SERVERS.items():
            publish.wait_for_server(base.rstrip("/"), timeout=900)
        report["steps"]["startup"] = {"seconds": round(time.time() - started, 1), **sampler.summary("startup")}
        subprocess.run([sys.executable, "fhir/auth/clients.py"], cwd=ROOT, check=True, capture_output=True)
        save()

        deadline = time.time() + args.budget_minutes * 60
        sampler.step, started = "publish", time.time()
        with publication_inputs(out) as (connections, params):
            for name, (base, models, _, client_id) in publish.SERVERS.items():
                base, client = base.rstrip("/"), BackendClient(client_id, publish.ADMIN_SCOPE)
                con = connections[name]
                publish.put_all(base, params, BATCH, client)
                for label, model in models:
                    total = con.execute(f"SELECT count(*) FROM {model}").fetchall()[0][0]
                    load = {"server": name, "resources": label, "model": model, "total": total, "loaded": 0}
                    report["loads"].append(load)
                    t0, cursor = time.time(), con.execute(f"SELECT resource FROM {model} ORDER BY id")
                    while report["complete"]:
                        rows = cursor.fetchmany(BATCH)
                        if not rows:
                            break
                        publish.put_all(base, [json.loads(r) for (r,) in rows], BATCH, client)
                        load["loaded"] += len(rows)
                        load["seconds"] = round(time.time() - t0, 1)
                        if time.time() > deadline:
                            report["complete"] = False
                    load["seconds"] = round(time.time() - t0, 1)
                    load["per_second"] = round(load["loaded"] / load["seconds"], 1) if load["seconds"] else None
                    print(f"[{args.store} {args.factor}x] {name} {label}: {load['loaded']}/{total} "
                          f"({load['seconds']} s)", flush=True)
                    save()
                    if not report["complete"]:
                        break
                if not report["complete"]:
                    break
        report["steps"]["publish"] = {"seconds": round(time.time() - started, 1), **sampler.summary("publish")}
        save()

        sampler.step, started = "probe", time.time()
        probes = {}
        for name, (base, _, _, client_id) in publish.SERVERS.items():
            base, client = base.rstrip("/"), BackendClient(client_id, publish.ADMIN_SCOPE)
            for label, query in (("count ExplanationOfBenefit", "ExplanationOfBenefit?_summary=count"),
                                 ("count Patient", "Patient?_summary=count"),
                                 ("page of 50 claims", "ExplanationOfBenefit?use=claim&_count=50")):
                times, body = zip(*(timed_get(f"{base}/{query}", client) for _ in range(5)))
                probes[f"{name}: {label}"] = {"median_ms": round(statistics.median(times) * 1000, 1),
                                              "max_ms": round(max(times) * 1000, 1),
                                              "total": body[-1].get("total"),
                                              "entries": len(body[-1].get("entry", []))}
        report["probes"] = probes
        report["steps"]["probe"] = {"seconds": round(time.time() - started, 1), **sampler.summary("probe")}

        report["disk"] = {f"{c} writable layer": writable_layer_bytes(CONTAINERS[c])
                          for c in ("fhir-server", "fhir-server-provider")}
        if args.store == "postgres":
            report["disk"].update({f"database {db}": database_bytes(db) for db in ("hapi_patient", "hapi_provider")})
        save()
    except BaseException as e:
        # A server that fails part way (H2 ran out of memory at 10x) is an incomplete publish, not a
        # complete one; the error is kept with the figures.
        report["complete"] = False
        report["error"] = f"{type(e).__name__}: {e}"[:2000]
        raise
    finally:
        sampler.stop()
        save()
        remove_api()
    print(json.dumps({k: report[k] for k in ("factor", "store", "complete", "steps", "disk") if k in report},
                     indent=1))


if __name__ == "__main__":
    main()
