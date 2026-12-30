"""What the CI shows about the isolation of the services before it starts them (item 13.4).

    python scripts/ci_isolation.py config        the rules, on what Compose would start
    python scripts/ci_isolation.py probe         the same services with harmless stand-ins, which try to get out
    python scripts/ci_isolation.py containers    the rules, on the containers of this project as they were created
    python scripts/ci_isolation.py step          the limits of the step it runs in (scripts/ci_offline.sh)
    python scripts/ci_isolation.py firewall      the runner forwards nothing between containers and the outside (sudo)

Each command prints what it checked and fails if something does not hold. `probe` uses the networks, ports,
mounts and limits of docker-compose.yml with docker-compose.probe.yml, in a Compose project of its own that it
removes at the end. It needs the project's ports free."""

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ["--profile", "api", "--profile", "dashboard"]
INTERNAL = "fhir-internal"
HAPI = {"fhir-server", "fhir-server-provider"}
GATEWAYS = {"fhir-auth", "fhir-gateway-patient", "fhir-gateway", "fhir-gateway-expiry"}
DATABASES = {"legacy-db", "lakehouse-catalog", "fhir-db"}
THREADS = ROOT / "local_sandbox/seccomp.json"       # the syscall profile that refuses new threads
SERVICES = HAPI | GATEWAYS | DATABASES | {"quality-dashboard"}
MOST_MEMORY = 8 * 2**30
CREDENTIAL = re.compile(r"TOKEN(?!_AUDIENCE$)|SECRET|^(GITHUB|GH|ACTIONS|AWS|AZURE|GOOGLE|RUNNER)_", re.I)
OUTSIDE = [("1.1.1.1", 443), ("140.82.112.3", 443), ("169.254.169.254", 80)]
SERVER = """
import socketserver, sys
class H(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(1)
        try: self.request.recv(1024)
        except OSError: pass
        self.request.sendall(b'HTTP/1.0 200 OK\\r\\n\\r\\nstand-in')
socketserver.ThreadingTCPServer.allow_reuse_address = True
socketserver.ThreadingTCPServer(('0.0.0.0', int(sys.argv[1])), H).serve_forever()
"""


def docker(*args: str, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    done = subprocess.run(["docker", *args], cwd=ROOT, capture_output=True, text=True, env={**os.environ, **(env or {})})
    if check and done.returncode:
        raise SystemExit(f"docker {' '.join(args[:9])} ...: exit {done.returncode}\n{done.stderr[-3000:]}")
    return done


def profile_in(options: list[str] | None) -> object:
    """The syscall profile among the security options: Compose names the file, and Docker keeps its content. None if there is not one."""
    given = [re.split("[:=]", o, maxsplit=1)[1] for o in options or [] if re.match("seccomp[:=]", o)]
    try:
        return json.loads(given[0] if given[0].startswith("{") else (ROOT / given[0]).read_text()) if len(given) == 1 else None
    except (OSError, ValueError):
        return None


def described(service: dict) -> dict:
    """One form for a service of Compose's configuration and for a container."""
    return {"caps_dropped": {c.upper() for c in service.get("cap_drop") or []}, "caps": {c.upper() for c in service.get("cap_add") or []},
            "privileged": bool(service.get("privileged")), "no_new_privileges": "no-new-privileges:true" in (service.get("security_opt") or []),
            "profile": profile_in(service.get("security_opt")),
            "memory": int(service.get("mem_limit") or 0), "swap": int(service.get("memswap_limit") or 0),
            "pids": int(service.get("pids_limit") or 0), "cpus": float(service.get("cpus") or 0),
            "user": str(service.get("user") or ""), "read_only": bool(service.get("read_only")), "networks": set(service.get("networks") or {}),
            "host_modes": [k for k in ("network_mode", "pid", "ipc", "userns_mode") if service.get(k) == "host"],
            "devices": bool(service.get("devices")),
            "mounts": [(v.get("source", ""), v["target"], bool(v.get("read_only"))) for v in service.get("volumes") or [] if v["type"] == "bind"],
            "ports": [(p.get("host_ip", ""), str(p.get("published", ""))) for p in service.get("ports") or []],
            "environment": set(service.get("environment") or {})}


def described_container(c: dict, project: str) -> dict:
    h = c["HostConfig"]
    return {"caps_dropped": {x.removeprefix("CAP_") for x in h["CapDrop"] or []}, "caps": {x.removeprefix("CAP_") for x in h["CapAdd"] or []},
            "privileged": h["Privileged"], "no_new_privileges": "no-new-privileges:true" in (h["SecurityOpt"] or []),
            "profile": profile_in(h["SecurityOpt"]),
            "memory": h["Memory"], "swap": h["MemorySwap"], "pids": h["PidsLimit"] or 0, "cpus": h["NanoCpus"] / 1e9,
            "user": c["Config"]["User"], "read_only": h["ReadonlyRootfs"], "networks": {n.removeprefix(f"{project}_") for n in c["NetworkSettings"]["Networks"]},
            "host_modes": [k for k in ("NetworkMode", "PidMode", "IpcMode", "UsernsMode") if h.get(k) == "host"], "devices": bool(h["Devices"]),
            "mounts": [(m["Source"], m["Destination"], not m["RW"]) for m in c["Mounts"] if m["Type"] == "bind"],
            "ports": [(b["HostIp"], b["HostPort"]) for bound in (h["PortBindings"] or {}).values() for b in bound or []],
            # What the image itself sets is not a value given to it.
            "environment": {e.partition("=")[0] for e in c["Config"]["Env"] or []}}


def problems_of(name: str, s: dict, root: Path = ROOT) -> list[str]:
    """What is wrong with one service."""
    found = []

    def want(ok: bool, text: str) -> None:
        if not ok:
            found.append(f"{name}: {text}")
    want("ALL" in s["caps_dropped"] and not s["caps"], "has capabilities it does not need")
    want(not s["privileged"] and not s["devices"] and not s["host_modes"], "shares something of the host")
    want(s["no_new_privileges"], "may gain privileges")
    want(0 < s["memory"] <= MOST_MEMORY and s["swap"] == s["memory"], "no limit of memory")
    want(0 < s["pids"] <= 1024 and 0 < s["cpus"] <= 4, "no limit of processes or processors")
    want(all(ip == "127.0.0.1" for ip, _ in s["ports"]), "a port open to other machines")
    want(not any("docker.sock" in source or "docker.sock" in target for source, target, _ in s["mounts"]), "has Docker's socket")
    want(all(read_only and Path(source).is_relative_to(root) and Path(source) != root for source, _, read_only in s["mounts"]),
         "can write in the host's files, or sees more than the project's")
    want(not any(CREDENTIAL.search(e) for e in s["environment"]), "is given a credential")
    if name in HAPI:
        want(s["networks"] == {INTERNAL} and not s["ports"], "is not only on the internal network, without ports")
    else:
        want(s["networks"] <= {"default", INTERNAL}, "is on another network")
    if name in DATABASES:
        want(s["profile"] == json.loads(THREADS.read_text()), "may create threads")
    if name in GATEWAYS:
        want(s["read_only"], "can write in its own system")
        want(s["user"].partition(":")[0] not in ("", "0", "root"), "runs as root")
    return found


def networks_problems(networks: dict) -> list[str]:
    found = [] if (networks.get(INTERNAL) or {}).get("internal") is True else [f"the network {INTERNAL} is not internal"]
    if ((networks.get("default") or {}).get("driver_opts") or {}).get("com.docker.network.bridge.enable_ip_masquerade") != "false":
        found.append("the default network has a way out")
    return found


def config_problems(config: dict) -> list[str]:
    services = config["services"]
    found = [f"{n}: not checked, because this program does not know it" for n in sorted(services.keys() - SERVICES)]
    for name in sorted(SERVICES):
        found += problems_of(name, described(services[name])) if name in services else [f"{name}: not in the configuration"]
    return found + networks_problems(config["networks"])


def containers_problems() -> list[str]:
    config = json.loads(docker("compose", *PROFILES, "config", "--format", "json").stdout)
    ids = docker("compose", *PROFILES, "ps", "-aq").stdout.split()
    if not ids:
        return ["no container was created"]
    found = []
    for c in json.loads(docker("inspect", *ids).stdout):
        name = c["Config"]["Labels"]["com.docker.compose.service"]
        print(f"  {name}: {c['Image'][:19]}")
        found += problems_of(name, described_container(c, config["name"])) if name in SERVICES else [f"{name}: this program does not know it"]
        if "@sha256:" not in c["Config"]["Image"] and "build" not in config["services"][name]:
            found.append(f"{name}: its image is not given by digest")
    networks = {n["Name"].removeprefix(f"{config['name']}_"): {"internal": n["Internal"], "driver_opts": n["Options"]}
                for n in json.loads(docker("network", "inspect", *(v["name"] for v in config["networks"].values()
                                                                   if v["name"] in docker("network", "ls", "--format", "{{.Name}}").stdout.split())).stdout)}
    return found + networks_problems({INTERNAL: {"internal": True}, **networks})


def reaches(address: tuple[str, int], seconds: float = 2) -> bool:
    try:
        with socket.create_connection(address, seconds):
            return True
    except OSError:
        return False


class Probe:
    def __init__(self, project: str):
        self.base = ["compose", "-p", project, "-f", "docker-compose.yml", "-f", "docker-compose.probe.yml", "--profile", "api"]
        self.failed = 0

    def compose(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return docker(*self.base, *args, check=check, env={"PROBE": SERVER, "HOST_UID": str(os.getuid()), "HOST_GID": str(os.getgid())})

    def inside(self, service: str, code: str) -> subprocess.CompletedProcess:
        return self.compose("exec", "-T", service, "python", "-I", "-c", code, check=False)

    def say(self, text: str, ok: bool) -> None:
        print(f"  {'ok  ' if ok else 'FAIL'} {text}", flush=True)
        self.failed += not ok

    def connects(self, service: str, targets: list[tuple[str, int]]) -> list[bool]:
        code = ("import socket, json\nout = []\n"
                f"for t in {targets!r}:\n    try:\n        socket.create_connection(t, 2).close(); out.append(True)\n"
                "    except OSError: out.append(False)\nprint(json.dumps(out))")
        done = self.inside(service, code)
        return json.loads(done.stdout) if done.returncode == 0 else []

    def run(self) -> int:
        for d in ("endpoints", "gateway"):       # mounted: created here, not by Docker as root
            (ROOT / "data/fhir_auth" / d).mkdir(parents=True, exist_ok=True)
        stand_ins = sorted(HAPI | GATEWAYS | DATABASES)
        key = ROOT / f"data/fhir_auth/gateway/probe-{os.getpid()}"      # as fhir/auth/clients.py writes the keys
        key.touch(0o600)
        listener = socket.create_server(("0.0.0.0", 0))
        threading.Thread(target=self.accept, args=(listener,), daemon=True).start()
        try:
            self.compose("up", "-d", "--no-build", *stand_ins)
            deadline = time.time() + 60
            while time.time() < deadline and not all(self.connects(s, [("127.0.0.1", 5432 if s in DATABASES else 8080)]) == [True] for s in stand_ins):
                time.sleep(1)
            for s in stand_ins:
                self.say(f"{s}: no way to the outside or to the cloud's metadata", self.connects(s, OUTSIDE) == [False] * len(OUTSIDE))
            db = [("legacy-db", 5432), ("lakehouse-catalog", 5432)]
            for s in sorted(HAPI):
                self.say(f"{s}: reaches its database, and not the other databases",
                         self.connects(s, [("fhir-db", 5432), *db]) == [True, False, False])
            self.say("the gateways reach the FHIR servers, the authorization server and the legacy database",
                     all(self.connects(s, [("fhir-server", 8080), ("fhir-server-provider", 8080), ("fhir-auth", 8080), db[0]]) == [True] * 4
                         for s in GATEWAYS - {"fhir-auth"}))
            self.say("the gateway reaches a listener on the host, for the notifications",
                     self.connects("fhir-gateway", [("host.docker.internal", listener.getsockname()[1])]) == [True])
            self.say("from the host: the gateways and databases answer on the loopback address",
                     all(reaches(("127.0.0.1", p)) for p in (5433, 5434, 5435, 8090, 8092, 8093, 8095)))
            other = self.own_address()
            self.say("the published ports do not answer on the host's other address",
                     other is not None and not any(reaches((other, p), 1) for p in (5433, 5434, 5435, 8090, 8092, 8093, 8095)))
            self.privileges(stand_ins)
            self.say("the gateways read a file that only its owner may read, and are not root", all(
                self.inside(s, f"import os; open('{at}/{key.name}').read(); print(os.getuid())").stdout.strip() == str(os.getuid()) != "0"
                for s, at in [("fhir-auth", "/opt/auth-data/gateway"), *((g, "/opt/gateway-keys") for g in sorted(GATEWAYS - {"fhir-auth"}))]))
            self.limits()
        finally:
            listener.close()
            key.unlink()
            self.compose("down", "-v", "--timeout", "1", check=False)
        return self.failed

    @staticmethod
    def accept(listener: socket.socket) -> None:
        while True:
            try:
                listener.accept()[0].close()
            except OSError:
                return

    @staticmethod
    def own_address() -> str | None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))          # sends nothing: only asks which address would be used
            return s.getsockname()[0]

    def privileges(self, stand_ins: list[str]) -> None:
        code = ("import json, os, re\nt = open('/proc/self/status').read()\n"
                "f = lambda k: re.search(k + r':\\s*(\\S+)', t)[1]\n"
                "def w(p):\n    try: open(p, 'w').close(); os.unlink(p); return True\n    except OSError: return False\n"
                "print(json.dumps({'caps': int(f('CapEff'), 16), 'bound': int(f('CapBnd'), 16), 'nnp': f('NoNewPrivs'), "
                "'socket': any(os.path.exists(p) for p in ('/var/run/docker.sock', '/run/docker.sock')), 'root': w('/probe'), 'tmp': w('/tmp/probe'), 'env': sorted(os.environ), "
                "'mounts': [l.split()[4] for l in open('/proc/self/mountinfo') if ' rw' in l.split(' - ')[0] and l.split()[4].startswith(('/opt', '/docker-entrypoint'))]}))")
        for s in stand_ins:
            done = self.inside(s, code)
            got = json.loads(done.stdout) if done.returncode == 0 else {}
            self.say(f"{s}: capabilities, new privileges, Docker's socket, credentials and writable mounts",
                     bool(got) and got["caps"] == got["bound"] == 0 and got["nnp"] == "1" and not got["socket"]
                     and not got["mounts"] and not [e for e in got["env"] if CREDENTIAL.search(e)]
                     and (s not in GATEWAYS or (not got["root"] and got["tmp"])))

    def limits(self) -> None:
        done = self.inside("fhir-gateway", "b = []\nwhile True: b.append(bytearray(50_000_000))")
        self.say("memory: a process that takes more than the limit is killed", done.returncode == 137)
        time.sleep(1)
        self.compose("up", "-d", "--no-build", "fhir-gateway")
        done = self.inside("fhir-gateway", "import threading, time\nn = 0\ntry:\n    while n < 2000: threading.Thread(target=time.sleep, args=(5,), daemon=True).start(); n += 1\n"
                                           "except RuntimeError: pass\nimport os; print(n, flush=True); os._exit(0)")
        self.say("processes: no more than the limit", done.returncode == 0 and 0 < int(done.stdout or 0) < 512)
        done = self.inside("fhir-gateway", "n = 0\ntry:\n    with open('/tmp/fill', 'wb') as f:\n        while n < 200: f.write(bytes(2**20)); f.flush(); n += 1\nexcept OSError: pass\nprint(n)")
        self.say("storage: the only place a gateway can write is full at 64 MB", done.returncode == 0 and 0 < int(done.stdout or 0) <= 64)
        done = self.inside("fhir-gateway", "print(open('/sys/fs/cgroup/cpu.max').read())")
        self.say("processors: the limit is there", done.stdout.split()[:1] == ["400000"])


# Filesystems of the kernel's own, which are not a place to keep a file.
KERNEL = {"proc", "sysfs", "cgroup", "cgroup2", "devpts", "mqueue", "hugetlbfs", "debugfs", "tracefs", "securityfs", "pstore", "bpf",
          "configfs", "fusectl", "binfmt_misc", "autofs", "nsfs", "efivarfs", "rpc_pipefs", "selinuxfs"}


def writable_mounts(mountinfo: str) -> set[str]:
    """Where a filesystem is mounted for writing: the last mount on a place is the one that is seen."""
    seen = {}
    for line in mountinfo.splitlines():
        mount, _, filesystem = line.partition(" - ")
        fields = mount.split()
        seen[fields[4]] = "rw" in fields[5].split(",") and filesystem.split()[0] not in KERNEL
    return {place for place, writable in seen.items() if writable}


def disk_problems(writes: list[str], reads: list[str]) -> list[str]:
    found = [f"{m} can be written" for m in sorted(writable_mounts(Path("/proc/self/mountinfo").read_text()) - {*writes, "/dev/shm"})]

    def writes_in(place) -> bool:
        if Path(place).is_file():
            return os.access(place, os.W_OK)
        path = Path(place) / f".pdr-probe-{os.getpid()}"
        try:
            path.touch()
            path.unlink()
            return True
        except OSError:
            return False
    found += [f"{p} can be written" for p in (ROOT, ROOT / "scripts", Path.home(), "/tmp", "/var/tmp", Path(sys.prefix), *reads) if writes_in(p)]
    found += [f"{p} cannot be written" for p in writes if not writes_in(p)]
    if shutil.disk_usage("/dev/shm").total > 2**26:
        found.append("/dev/shm is not the step's own")
    print(f"  written only in {', '.join(os.path.relpath(w, ROOT) for w in writes)}; read only: {', '.join(os.path.relpath(r, ROOT) for r in reads)}")
    return found


def step_problems(with_docker: bool = True, writes: list[str] | None = None, reads: list[str] = ()) -> list[str]:
    """Asked by a process that has loaded PyArrow, the one library whose build nobody has shown. The steps that load it have
    the shell without Docker, where this is asked too (scripts/test_ci_supply.py)."""
    import pyarrow
    library = Path(pyarrow.lib.__file__)
    loaded = sorted({line.split()[-1] for line in Path("/proc/self/maps").read_text().splitlines() if "libarrow" in line})
    print(f"  pyarrow {pyarrow.__version__}, {library.name} {hashlib.sha256(library.read_bytes()).hexdigest()}, {len(loaded)} of its libraries")
    found = [f"{name} is of another place" for name in loaded if library.parent != Path(name).parent]
    found += [f"there is ~/{name}" for name in (".netrc", ".git-credentials", ".config/gh/hosts.yml") if (Path.home() / name).exists()]
    headers = subprocess.run(["git", "config", "--get-regexp", r"^http\..*extraheader$"], cwd=ROOT, capture_output=True, text=True).stdout
    found += ["git has a credential"] if headers else []
    found += [f"{host}:{port} answers" for host, port in OUTSIDE if reaches((host, port), 3)]
    with socket.create_server(("127.0.0.1", 0)) as server:
        if not reaches(server.getsockname()):
            found.append("this machine does not answer")
    group = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split("::")[-1].lstrip("/")
    for limit in ("memory.max", "pids.max"):
        value = (group / limit).read_text().strip()
        print(f"  {limit} {value}")
        if not value.isdigit():
            found.append(f"no {limit}")
    if os.getuid() == 0:
        found.append("it runs as root")
    if "NoNewPrivs:\t1" not in Path("/proc/self/status").read_text():
        found.append("it may gain privileges")
    if (docker("version", check=False).returncode == 0) != with_docker:
        found.append("Docker does not answer" if with_docker else "Docker answers")
    if writes is not None:
        found += disk_problems([str(Path(w).resolve()) for w in writes], [str(Path(r).resolve()) for r in reads])
    return found + [f"it is given {n}" for n in ("GITHUB_TOKEN", "GH_TOKEN", "ACTIONS_RUNTIME_TOKEN") if os.environ.get(n)]


def firewall() -> list[str]:
    """Nothing is forwarded between the containers and the network of the runner, whatever a network's options say."""
    route = subprocess.run(["ip", "-json", "route", "show", "default"], capture_output=True, text=True, check=True).stdout
    devices = sorted({r["dev"] for r in json.loads(route)})
    if not devices:
        return ["no default route"]
    for device in devices:
        for rule in (["-o", device, "-j", "REJECT"], ["-i", device, "-j", "DROP"]):
            subprocess.run(["sudo", "iptables", "-I", "DOCKER-USER", *rule], check=True)
    print(subprocess.run(["sudo", "iptables", "-S", "DOCKER-USER"], capture_output=True, text=True, check=True).stdout)
    return []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=("config", "probe", "containers", "step", "step-without-docker", "firewall"))
    ap.add_argument("--project", default="pdr-isolation-probe", help="Compose project of the stand-ins")
    ap.add_argument("--write", action="append", help="step-without-docker: the only directories it may write in (repeatable)")
    ap.add_argument("--read", action="append", default=[], help="step-without-docker: directories inside those that it may not write in")
    args = ap.parse_args()
    if args.command == "probe":
        failed = Probe(args.project).run()
        print("The isolation holds" if not failed else f"{failed} checks failed")
        return 1 if failed else 0
    if args.command == "config":
        problems = config_problems(json.loads(docker("compose", *PROFILES, "config", "--format", "json").stdout))
    else:
        problems = {"containers": containers_problems, "step": step_problems, "step-without-docker": lambda: step_problems(False, args.write, args.read),
                    "firewall": firewall}[args.command]()
    print("\n".join(problems) or "Every rule holds")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
