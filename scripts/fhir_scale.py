"""Run the existing scale pipeline with a clean, isolated PostgreSQL HAPI campaign."""

import argparse
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import scale_benchmark as scale

GIB = 1024 ** 3
API = ("fhir-db", "fhir-server", "fhir-server-provider", "fhir-auth", "fhir-gateway-patient", "fhir-gateway")
TARGETS = ("patient-access", "provider-access")
PUBLISH_REPORTS = dict(zip(TARGETS, ("fhir_publish.json", "fhir_publish_provider.json")))
OVERRIDES = ("DOCKER_HOST", "DOCKER_CONTEXT", "COMPOSE_FILE", "COMPOSE_PROJECT_NAME",
             "LEGACY_PG_DSN", "LAKEHOUSE_CATALOG", "LAKEHOUSE_DATA_PATH", "FHIR_PUBLISH_DSN",
             "FHIR_AUTH_URL", "FHIR_BASE_URL", "FHIR_GATEWAY_URL")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def capture(*args):
    return subprocess.run(args, cwd=scale.ROOT, capture_output=True, text=True, check=True).stdout.strip()


def publication_counts(path):
    result = {}
    for server, filename in PUBLISH_REPORTS.items():
        report = json.loads((path / filename).read_text())
        loads = [*report["loads"], report["search_parameters_load"]]
        result[server] = {
            "instances": sum(r["count"] for r in loads),
            "sent": sum(r["sent"] for r in loads),
            "new": sum(r["new"] for r in loads),
            "updated": sum(r["changed"] for r in loads),
            "deleted": sum(r["count"] for r in report["deletions"]),
            "state_resets": report["state_dropped"],
        }
    return result


def audit_counts(path):
    counts = {}
    for server in TARGETS:
        report = json.loads((path / f"fhir_reference_audit_{server}.json").read_text())
        require(report["status"] == "passed", f"{server} audit failed")
        resources = sum(r["matched"] for r in report["identities"])
        coverage = [r for r in report["integrity"]["coverage"] if r["kind"] == "reference"]
        counts[server] = {
            "instances": resources,
            "reference_instances": sum(r["instances"] for r in coverage),
            "reference_model_paths": len({(r["model"], r["item"]) for r in coverage}),
            "resource_types": sum(r["matched"] > 0 for r in report["identities"]),
            "pages": sum(r["pages"] for r in report["retrieval"].values()),
            "seconds": report["seconds"],
        }
    return counts


def reconcile(initial, initial_audit, incremental=None, incremental_audit=None):
    for server in TARGETS:
        before = initial[server]
        require(before["new"] == before["sent"] == before["instances"] == initial_audit[server]["instances"]
                and before["deleted"] == 0 and not before["state_resets"],
                f"{server}: expected a clean initial publication and equal audit count")
        if incremental is None:
            continue
        after = incremental[server]
        require(all(after[key] > 0 for key in ("new", "updated", "deleted"))
                and after["sent"] == after["new"] + after["updated"]
                and not after["state_resets"]
                and before["instances"] + after["new"] - after["deleted"]
                == after["instances"] == incremental_audit[server]["instances"],
                f"{server}: incremental operations and audited identity delta disagree")


class Campaign:
    def __init__(self, args):
        self.args = args
        self.project = f"pdr-phase12-fhir-{args.factor}x"
        if getattr(args, "attempt", 1) > 1:
            self.project += f"-r{args.attempt}"
        self.containers = {s: f"{self.project}-{s}-1" for s in (*scale.CONTAINERS, *API)}
        self.owned = False
        self.prepared = False
        self.path = scale.OUT / f"{args.factor}x" / "fhir"
        storage = [scale.ROOT, args.host_storage.resolve()]
        self.storage = list(dict.fromkeys(storage))
        self.report = {
            "factor": args.factor, "project": self.project, "seed": args.seed,
            "names": "original", "status": "incomplete", "steps": {},
            "min_free_gib": args.min_free_gib, "step_minutes": args.step_minutes,
            "machine": {"cpus": os.cpu_count(), "memory_bytes": scale.TOTAL_MEMORY},
            "duckdb": {"memory_mb": int(scale.TOTAL_MEMORY * args.memory_limit / 1024 ** 2),
                       "threads": args.threads},
            "dbt": {"memory_fraction": getattr(args, "dbt_memory_limit", None) or args.memory_limit,
                    "workers": getattr(args, "dbt_workers", None)},
        }

    @property
    def reproduction(self):
        overrides = [f"--{key.replace('_', '-')} {getattr(self.args, key)}"
                     for key in ("dbt_memory_limit", "dbt_workers")
                     if getattr(self.args, key) is not None]
        if self.args.attempt > 1:
            overrides.append(f"--attempt {self.args.attempt}")
        extra = " " + " ".join(overrides) if overrides else ""
        return (
            "# Reproduce the FHIR scale campaign\n\n"
            "Use a disposable copy and the same synthetic Synthea and terminology inputs. "
            "Keep the benchmark's loopback ports unused. The runner retains project volumes.\n\n"
            f"`python scripts/fhir_scale.py {self.args.factor} --seed {self.args.seed} "
            f"--memory-limit {self.args.memory_limit} --threads {self.args.threads} "
            f"--host-storage <docker-backing-filesystem> --min-free-gib {self.args.min_free_gib} "
            f"--step-minutes {self.args.step_minutes}{extra}`\n"
        )

    def save(self):
        if self.prepared:
            (self.path / "campaign.json").write_text(json.dumps(self.report, indent=2) + "\n")

    def limits(self, started):
        if time.monotonic() - started > self.args.step_minutes * 60:
            return f"step exceeded the {self.args.step_minutes:g}-minute budget"
        for path in self.storage:
            if shutil.disk_usage(path).free < self.args.min_free_gib * GIB:
                return f"{path} fell below {self.args.min_free_gib:g} GiB available"
        return None

    def prepare(self, out, events):
        require(not out.exists(), f"Evidence already exists at {out}; use a fresh copy")
        self.path.mkdir(parents=True)
        self.prepared = True
        self.report["change_batch_events"] = events
        paths = ("scripts/fhir_scale.py", "scripts/scale_benchmark.py", "fhir/publish.py",
                 "fhir/reference_audit.py", "ingestion/lakehouse.py", "docker-compose.fhir-scale.yml")
        self.report["source_sha256"] = {p: scale.evidence.sha256_file(scale.ROOT / p) for p in paths}
        self.report["pre_run_free_gib"] = {str(p): round(shutil.disk_usage(p).free / GIB, 2) for p in self.storage}
        self.save()
        require(not any(k in os.environ for k in OVERRIDES), "Use the campaign's isolated Compose and loopback endpoints")
        require(not any((scale.DATA / p).exists() for p in ("lakehouse", "pbm", "generation", "fhir_auth")),
                "The campaign requires a fresh synthetic working copy")
        reserve = self.args.min_free_gib + {1: 2, 10: 12, 30: 32}[self.args.factor]
        require(all(shutil.disk_usage(p).free >= reserve * GIB for p in self.storage),
                f"{self.args.factor}x requires {reserve:g} GiB free (payload estimate plus reserve)")
        for kind, listing in (("containers", ("ps", "-aq")), ("volumes", ("volume", "ls", "-q"))):
            require(not capture("docker", *listing, "--filter", f"label=com.docker.compose.project={self.project}"),
                    f"Existing {kind} for {self.project}; refusing to reuse them")
        os.environ.update({
            "COMPOSE_PROJECT_NAME": self.project,
            "COMPOSE_FILE": "docker-compose.yml:docker-compose.fhir-scale.yml",
            "PDR_DUCKDB_MEMORY_LIMIT": f'{self.report["duckdb"]["memory_mb"]}MB',
            "PDR_DUCKDB_THREADS": str(self.args.threads),
            "PDR_DUCKDB_TEMP_DIRECTORY": str(scale.SPILL),
            "TMPDIR": str(scale.SPILL),
        })
        scale.SPILL.mkdir(parents=True)
        scale.CONTAINERS = {s: self.containers[s] for s in ("legacy-db", "lakehouse-catalog")}
        self.owned = True
        scale.compose("up", "-d", "--wait", "--build", *scale.CONTAINERS)
        for directory in ("endpoints", "gateway"):
            (scale.DATA / "fhir_auth" / directory).mkdir(parents=True)

    def step(self, sampler, name, command):
        self.report["running_step"] = name
        self.save()
        result = scale.run_step(name, command, self.path.parent / "logs", sampler, guard_limits=self.limits)
        self.report["steps"][name] = {**result, "containers": sampler.summary(name)}
        self.report.pop("running_step")
        self.save()

    def database_sizes(self, stage):
        sizes = {}
        for db in ("hapi_patient", "hapi_provider", "fhir_publish"):
            sizes[db] = int(capture("docker", "exec", self.containers["fhir-db"], "psql",
                                   "-U", "hapi", "-d", db, "-Atc", "select pg_database_size(current_database())"))
        self.report.setdefault("database_bytes", {})[stage] = sizes
        self.save()

    def initial(self, sampler):
        self.step(sampler, "fhir_startup", ["docker", "compose", "--profile", "api",
                                          "up", "-d", "--wait", "--build", *API])
        self.step(sampler, "fhir_clients", [scale.PY, "fhir/auth/clients.py"])
        self.report["images"] = scale.evidence.container_images(self.containers)
        self.measure(sampler, "initial")
        reconcile(self.report["initial_publish"], self.report["initial_audit"])
        # The catalog rebuild has its own memory budget. Keep PostgreSQL and the
        # publication ledger available and leave the idle gateways running.
        self.step(sampler, "fhir_pause_hapi", ["docker", "compose", "--profile", "api", "stop",
                                              "fhir-server", "fhir-server-provider"])

    def incremental(self, sampler):
        self.step(sampler, "fhir_resume_hapi", ["docker", "compose", "--profile", "api", "start",
                                               "fhir-server", "fhir-server-provider"])
        self.step(sampler, "fhir_wait_hapi", [scale.PY, "scripts/fhir_scale.py", "--wait-hapi"])
        self.measure(sampler, "incremental")
        reconcile(self.report["initial_publish"], self.report["initial_audit"],
                  self.report["incremental_publish"], self.report["incremental_audit"])
        replay = self.path / "replay"
        self.step(sampler, "fhir_replay", [scale.PY, "-u", "fhir/publish.py", "--serial", "--output-dir", str(replay)])
        self.report["replay"] = publication_counts(replay)
        require(all(not any(r[k] for k in ("sent", "deleted", "state_resets"))
                    for r in self.report["replay"].values()), "The incremental replay wrote resources")
        self.save()

    def measure(self, sampler, stage):
        directory = self.path / stage
        self.step(sampler, f"fhir_{stage}_publish",
                  [scale.PY, "-u", "fhir/publish.py", "--serial", "--output-dir", str(directory)])
        self.report[f"{stage}_publish"] = publication_counts(directory)
        self.database_sizes(stage)
        self.step(sampler, f"fhir_{stage}_audit",
                  [scale.PY, "-u", "fhir/reference_audit.py", "--output-dir", str(directory)])
        self.report[f"{stage}_audit"] = audit_counts(directory)
        self.save()


def wait_hapi():
    import sys
    sys.path.insert(0, str(scale.ROOT / "fhir"))
    from publish import SERVERS, wait_for_server
    for base, *_ in SERVERS.values():
        wait_for_server(base.rstrip("/"), timeout=900)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("factor", type=int, nargs="?", choices=(1, 10, 30))
    parser.add_argument("--host-storage", type=Path, help="filesystem containing the Docker backing store")
    parser.add_argument("--min-free-gib", type=float, default=12)
    parser.add_argument("--step-minutes", type=float, default=180)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--memory-limit", type=float, default=0.35)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--dbt-memory-limit", type=float, help="override the DuckDB buffer fraction for dbt only")
    parser.add_argument("--dbt-workers", type=int, help="number of dbt models allowed to run concurrently")
    parser.add_argument("--attempt", type=int, default=1, help="use a separate Compose project for a retry")
    parser.add_argument("--wait-hapi", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.wait_hapi:
        wait_hapi()
        return
    if not args.factor or not args.host_storage or not args.host_storage.is_dir():
        parser.error("a scale factor and existing --host-storage directory are required")
    dbt_memory = args.memory_limit if args.dbt_memory_limit is None else args.dbt_memory_limit
    if (not 0 < args.memory_limit <= 0.7 or not 0 < dbt_memory <= 0.7
            or min(args.min_free_gib, args.step_minutes, args.threads, args.attempt) <= 0
            or (args.dbt_workers is not None and args.dbt_workers < 1)):
        parser.error("budgets, threads, workers and attempt must be positive, and memory limits cannot exceed 0.7")
    if not (scale.DATA / "synthea" / "fhir").is_dir() or not (scale.DATA / "terminology").is_dir():
        parser.error("stage the pinned synthetic Synthea and cached terminology inputs first")
    campaign = Campaign(args)
    try:
        require(not scale.OUT.exists(), "A fresh copy must have no data/scale directory")
        scale.write_profile(dbt_memory, args.threads, args.dbt_workers)
        benchmark = scale.benchmark(args.factor, 0.01, args.seed, "phase-12.4", campaign=campaign)
        campaign.report["pipeline_seconds"] = benchmark["total_seconds"]
        campaign.report["status"] = "passed"
    except (OSError, subprocess.SubprocessError, RuntimeError, SystemExit) as exc:
        campaign.report["error"] = scale.evidence.sanitize(str(exc))[0]
        raise
    finally:
        campaign.save()
        if campaign.owned:
            try:
                scale.compose("--profile", "api", "stop")
            except subprocess.CalledProcessError:
                print(f"Could not stop {campaign.project}; inspect its retained services.")
        # The completed package was created by the existing scale benchmark.
        # Refresh only its campaign report once the final outcome is known.
        package = campaign.path.parent / "evidence"
        if campaign.prepared and package.exists():
            shutil.copy2(campaign.path / "campaign.json", package / "results/fhir/campaign.json")
            scale.evidence.write_sums(package)
        elif campaign.prepared:
            partial = campaign.path.parent / "fhir-evidence"
            results = {p.relative_to(campaign.path).as_posix(): p for p in campaign.path.rglob("*.json")}
            logs = {p.name: p for p in (campaign.path.parent / "logs").glob("*.log")}
            scale.evidence.write_package(partial, {
                "kind": "fhir-scale-incomplete", "scenario": f"{args.factor}x", "stage": "phase-12.4",
                "facts": {"git.commit": scale.evidence.fact(scale.evidence.git("rev-parse", "HEAD"), "recorded"),
                          "parameters.factor": scale.evidence.fact(args.factor, "recorded")},
            }, results, logs, campaign.reproduction, ["The campaign did not complete. See campaign.json."])


if __name__ == "__main__":
    main()
