"""The local context of the baseline, `local-sandbox`: the only way to start it (docs/local-sandbox.md).

    python local_sandbox/run.py OUT        run the whole pipeline in it; OUT must not exist

Two PostgreSQL and the pipeline, in one network namespace that has only `lo`, each from an image with the expected content, all under
the syscall profile that refuses new threads. Nothing starts if the profile or an image is not the expected one, and the pipeline
does not start if Docker did not apply the profile to a container, or if a program can still create a thread in it.

It writes OUT/run.json: every container that was started, with what Docker says it applied, and what was tried. The security
contract reads that file and decides by it (security/contract/policy.py --runs). It runs what is committed, with the data in data/.
Python's own library only. It stops and removes its own containers, and no other."""

import hashlib
import json
import os
import platform
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "security/contract")]
import image_content  # noqa: E402
import verify  # noqa: E402

CONTEXT = "local-sandbox"
STEP_LIMIT = 900   # seconds
PROFILE = HERE / "seccomp.json"
PY = "python3.12"
DBT = [PY, "-m", "dbt.cli.main"]
TABLES = [PY, "-c", "import sys; sys.path[:0] = ['spikes/engine', 'ingestion']; import pipeline_run, pathlib; pipeline_run.tables(pathlib.Path(sys.argv[1]))"]
STEPS = [   # name, command, directory: `make seed pbm ingest dbt conformance cdc-check`, the blocking analysis and the tables
    ("seed", [PY, "legacy_db/seed/generate_legacy_data.py"], "."),
    ("pbm", [PY, "scripts/generate_pbm_feed.py"], "."),
    ("cdc_snapshot", [PY, "ingestion/cdc_legacy.py", "sync"], "."),
    ("load_fhir", [PY, "ingestion/load_fhir.py"], "."),
    ("load_pbm", [PY, "ingestion/load_pbm.py"], "."),
    ("load_terminology", [PY, "ingestion/load_terminology.py"], "."),
    ("dbt_parse", [*DBT, "parse", "--profiles-dir", ".", "--no-partial-parse"], "dbt"),
    ("dbt_build", [*DBT, "build", "--profiles-dir", "."], "dbt"),
    ("conformance", [PY, "fhir/conformance.py"], "."),
    ("blocking", [PY, "-c", "import sys, json; sys.path[:0] = ['scripts', 'ingestion']; import scale_benchmark as s; p = s.blocking_analysis(); "
                  "json.dump({'pairs': p, 'completeness': s.blocking_completeness(p)}, open('/out/blocking.json', 'w'), indent=1)"], "."),
    ("tables", [*TABLES, "/out/tables"], "."),
    ("changes", [PY, "legacy_db/seed/simulate_changes.py", "--events", "200", "--duration", "0", "--seed", "42", "--as-of", "2026-09-28"], "."),
    ("cdc_sync", [PY, "ingestion/cdc_legacy.py", "sync"], "."),
    ("dbt_incremental", [*DBT, "build", "--profiles-dir", ".", "-s", "path:models/staging/legacy/current", "assert_cdc_current_state_matches_full"], "dbt"),
    ("cdc_reconcile", [PY, "scripts/cdc_reconcile.py"], "."),
    ("dbt_rebuild", [*DBT, "build", "--profiles-dir", "."], "dbt"),
    ("tables_after_changes", [*TABLES, "/out/tables_after"], "."),
    # `make dq-snapshot dq-history dq-report`, without what they would ask GitHub
    ("dbt_results", [PY, "-c", "import shutil; shutil.copy('/out/dbt/run_results.json', 'data/dbt_run_results.json')"], "."),
    ("quality_models", [*DBT, "build", "--profiles-dir", ".", "-s", "load_reliability", "cdc_latency", "cdc_slot_lag"], "dbt"),
    ("quality_snapshot", [PY, "scripts/quality_history.py", "snapshot"], "."),
    ("quality_collect", [PY, "scripts/quality_history.py", "collect"], "."),
    ("quality_history", [*DBT, "build", "--profiles-dir", ".", "-s", "quality_runs", "quality_history", "assert_quality_history_unique"], "dbt"),
    ("report", [PY, "scripts/quality_report.py"], "."),
]
DATABASES = {   # role: port, database, user, PostgreSQL's options (those of docker-compose.yml)
    "source": (5433, "payer_legacy", "legacy", ["wal_level=logical", "max_replication_slots=4",
                                                "output_plugin_libraries=pgoutput,test_decoding,wal2json", "max_slot_wal_keep_size=1GB"]),
    "catalog": (5434, "lakehouse", "lakehouse", []),
}


class Refused(Exception):
    """A condition of the context does not hold. Nothing more is started."""


def docker(*args, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(["docker", *map(str, args)], capture_output=True, text=True)
    if check and done.returncode:
        raise Refused(f"docker {args[0]}: {done.stderr.strip()[-400:]}")
    return done


def the_profile(expected: dict, path: Path = PROFILE) -> str:
    """Its digest, if it is the expected file and its content refuses threads."""
    if not path.is_file():
        raise Refused("the syscall profile is missing")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != expected["profile_sha256"]:
        raise Refused(f"the syscall profile is not the expected one: {digest}")
    if "no-new-threads" not in verify.conditions(path):
        raise Refused("the syscall profile does not refuse new threads")
    return digest


def the_images(expected: dict) -> dict[str, dict]:
    """The id of each image whose content is the expected one. What starts is the id, and not the name."""
    found = {}
    for role, image in expected["images"].items():
        seen = json.loads(docker("image", "inspect", image["tag"]).stdout)[0]
        if seen["Architecture"] != expected["architecture"]:
            raise Refused(f"{role}: an image for {seen['Architecture']}")
        content = image_content.of(seen["Id"])
        if content != image["content_sha256"]:
            raise Refused(f"{role}: the content of {image['tag']} is not the expected one: {content}")
        found[role] = {"id": seen["Id"], "content_sha256": content}
    return found


def applied(seen: dict, profile: dict, network: str) -> list[str]:
    """What is missing in a container, by Docker's own record of it and not by what it was asked."""
    host, options = seen["HostConfig"], seen["HostConfig"]["SecurityOpt"] or []
    profiles = [json.loads(o.removeprefix("seccomp=")) for o in options if o.startswith("seccomp={")]
    checks = {
        "the syscall profile": profiles == [profile],
        "no new privileges": any(o.startswith("no-new-privileges") and not o.endswith("false") for o in options),
        "no privilege": not host["Privileged"] and not host["CapAdd"] and host["CapDrop"] == ["ALL"],
        "a read-only system": host["ReadonlyRootfs"] is True,
        "the closed network": host["NetworkMode"] == network and not host["PortBindings"],
        "no device or other namespace": not host["Devices"] and not host["PidMode"] and host["IpcMode"] in ("private", "none"),
        "a limit of memory and processes": host["Memory"] > 0 and host["MemorySwap"] == host["Memory"] and (host["PidsLimit"] or 0) > 0,
        "no Docker": not any("docker.sock" in m.get("Source", "") for m in seen["Mounts"]),
    }
    return [name for name, holds in checks.items() if not holds]


class Context:
    def __init__(self, out: Path):
        self.out, self.id = out, uuid.uuid4().hex[:12]
        self.expected = json.loads((HERE / "expected.json").read_text())
        self.profile_sha256 = the_profile(self.expected)
        self.profile = json.loads(PROFILE.read_text())
        self.images = the_images(self.expected)
        self.network, self.started, self.names = "none", [], []
        self.commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def container(self, role: str, name: str, options: list, command: list, detach: bool = False) -> subprocess.CompletedProcess:
        """Create it, compare what Docker applied, and only then start it."""
        name = f"local-sandbox-{self.id}-{name}"
        self.names.append(name)
        docker("create", "--name", name, "--label", f"local-sandbox={self.id}", "--network", self.network, "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--security-opt", f"seccomp={PROFILE}", "--read-only", "--ulimit=core=0", "--ipc=private", *options, self.images[role]["id"], *command)
        seen = json.loads(docker("inspect", name).stdout)[0]
        if missing := applied(seen, self.profile, self.network):
            raise Refused(f"{name}: Docker did not apply {', '.join(missing)}")
        if seen["Image"] != self.images[role]["id"]:
            raise Refused(f"{name}: another image")
        self.started.append({"name": name.rsplit("-", 1)[-1], "role": role, "image_sha256": self.images[role]["content_sha256"], "image_id": seen["Image"],
                             "architecture": self.expected["architecture"],
                             "seccomp": next(json.loads(o.removeprefix("seccomp=")) for o in seen["HostConfig"]["SecurityOpt"] if o.startswith("seccomp={")),
                             "network": "none" if seen["HostConfig"]["NetworkMode"] == "none" else "shared", "read_only": seen["HostConfig"]["ReadonlyRootfs"],
                             "capabilities_dropped": seen["HostConfig"]["CapDrop"], "privileged": seen["HostConfig"]["Privileged"],
                             "writes": sorted([m["Destination"] for m in seen["Mounts"] if m["RW"]] + list(seen["HostConfig"]["Tmpfs"] or {})),
                             "environment": sorted(e.split("=", 1)[0] for e in seen["Config"]["Env"])})
        if detach:
            return docker("start", name)
        try:
            done = subprocess.run(["docker", "start", "--attach", name], capture_output=True, timeout=STEP_LIMIT)
        except subprocess.TimeoutExpired as error:   # work given to a thread that could not be created never ends
            raise Refused(f"{name}: not finished in {STEP_LIMIT} s") from error
        ended = json.loads(docker("inspect", name).stdout)[0]["State"]
        self.killed = ended["OOMKilled"]
        docker("rm", name, check=False)
        return done

    def database(self, role: str) -> dict:
        port, database, user, settings = DATABASES[role]
        self.container(role, role, [
            "--memory=3g", "--memory-swap=3g", "--pids-limit=512", "--cpus=2", "--tmpfs", "/var/lib/postgresql/data:size=2g,uid=999,gid=999,mode=700",
            "--tmpfs", "/run/postgresql:size=1m,uid=999,gid=999", "-e", f"POSTGRES_DB={database}", "-e", f"POSTGRES_USER={user}", "-e", f"POSTGRES_PASSWORD={user}",
            *(["-v", f"{self.out}/project/legacy_db/init:/docker-entrypoint-initdb.d:ro"] if role == "source" else [])],
            ["postgres", "-c", f"port={port}", "-c", "listen_addresses=127.0.0.1", *(x for s in settings for x in ("-c", s))], detach=True)
        name = self.names[-1]
        if self.network == "none":
            self.network = "container:" + docker("inspect", "-f", "{{.Id}}", name).stdout.strip()
        where = ["-h", "127.0.0.1", "-p", port, "-U", user]
        for _ in range(120):
            if docker("exec", name, "pg_isready", *where, "-d", database, check=False).returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise Refused(f"{role} did not start: {docker('logs', name).stderr[-600:]}")
        # The restriction itself, in this container: PostgreSQL's own benchmark works with one thread and is refused the second.
        docker("exec", name, "pgbench", *where, "-i", "-q", "-s", "1", database)
        one, two = (docker("exec", name, "pgbench", *where, "-c", "2", "-j", j, "-t", "5", database, check=False) for j in (1, 2))
        docker("exec", name, "psql", *where, "-d", database, "-qc", "DROP TABLE pgbench_accounts, pgbench_branches, pgbench_history, pgbench_tellers")
        if one.returncode or not two.returncode or "could not create thread" not in two.stderr:
            raise Refused(f"{role}: a thread was not refused: {two.stderr[-300:]}")
        return {"one_thread": "works", "a_thread": two.stderr.strip().splitlines()[-1]}

    def pipeline(self, name: str, command: list, directory: str = ".") -> subprocess.CompletedProcess:
        data = self.out / "data"
        env = {"HOME": "/tmp", "TZ": "UTC", "LANG": "C.UTF-8", "DBT_STATIC_PARSER": "false", "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1",
               "DBT_TARGET_PATH": "/out/dbt", "DBT_LOG_PATH": "/out/dbt", "DQ_COMMIT": self.commit, "QUALITY_GITHUB": "fetched"}
        return self.container("pipeline", name, [
            "--memory=5500m", "--memory-swap=5500m", "--pids-limit=256", "--cpus=2", "--tmpfs", "/tmp:size=1g,mode=1777", "--user", f"{os.getuid()}:{os.getgid()}",
            "-v", f"{self.out}/project:/project:ro", "-v", f"{data}:/project/data", "-v", f"{ROOT}/data/synthea:/project/data/synthea:ro",
            "-v", f"{self.out}/results:/out", "-w", f"/project/{directory}", *(x for k, v in env.items() for x in ("-e", f"{k}={v}"))], command)

    def stop(self) -> None:
        for name in self.names:
            docker("rm", "--force", "--volumes", name, check=False)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    out = Path(sys.argv[1]).resolve()
    if platform.machine() != "x86_64":
        raise Refused("this context is for x86-64 only")
    context = Context(out)
    for name in ("project", "data/synthea", "results"):
        (out / name).mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", context.commit], check=True, capture_output=True).stdout
    subprocess.run(["tar", "x", "-C", str(out / "project")], input=archive, check=True)
    (out / "project/data").mkdir()
    for name in ("terminology", "sof_tests"):
        subprocess.run(["cp", "-r", str(ROOT / "data" / name), str(out / "data")], check=True)
    record = {"context": CONTEXT, "run": context.id, "commit": context.commit, "started_at": now(), "launcher_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "profile_sha256": context.profile_sha256, "tried": {}, "steps": []}
    try:
        for role in DATABASES:
            record["tried"][role] = context.database(role)
        done = context.pipeline("probe", [PY, "local_sandbox/probe.py"])
        found = record["tried"]["pipeline"] = json.loads(done.stdout or b"{}")
        if (not found.get("a_thread") or not all(found["outside"].values()) or not found["a_name"] or found["interfaces"] != ["lo"] or found["docker"]
                or found["credential_like"] or found["writable"] != ["/project/data", "/out", "/tmp"] or int(found["capabilities"], 16)
                or (found["no_new_privileges"], found["seccomp"]) != ("1", "2")):
            raise Refused(f"the pipeline's container is not closed: {done.stdout.decode()[-900:]} {done.stderr.decode()[-300:]}")
        for name, command, directory in STEPS:
            started = time.monotonic()
            done = context.pipeline(name, command, directory)
            (out / f"results/{name}.log").write_bytes(done.stdout + done.stderr)
            record["steps"].append({"step": name, "exit_code": done.returncode, "seconds": round(time.monotonic() - started, 2), "out_of_memory": context.killed})
            print(json.dumps(record["steps"][-1]), flush=True)
            if name in ("dbt_build", "dbt_incremental", "dbt_rebuild") and (out / "results/dbt/run_results.json").is_file():
                (out / f"results/{name}.json").write_bytes((out / "results/dbt/run_results.json").read_bytes())
            if done.returncode:
                break
        # Nobody else may have joined the namespace: what the record leaves out would not be known.
        inside = docker("ps", "-aq", "--no-trunc", "--filter", f"label=local-sandbox={context.id}").stdout.split()
        joined = [c["Name"] for c in json.loads(docker("inspect", *docker("ps", "-q", "--no-trunc").stdout.split()).stdout)
                  if c["HostConfig"]["NetworkMode"] == context.network and c["Id"] not in inside]
        if joined:
            raise Refused(f"another container is in the namespace: {joined}")
        record["completed"] = len(record["steps"]) == len(STEPS) and not record["steps"][-1]["exit_code"]
    finally:
        for role in DATABASES:
            log = docker("logs", f"local-sandbox-{context.id}-{role}", check=False)
            (out / f"results/{role}.log").write_text(log.stdout + log.stderr)
        context.stop()
        record |= {"finished_at": now(), "containers": context.started}
        (out / "run.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    return 0 if record["completed"] else 1


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refused as error:
        sys.exit(f"Not started, or stopped: {error}")
