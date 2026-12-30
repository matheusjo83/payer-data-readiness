"""Tried inside the pipeline's container before the first step: what it must not be able to do. Prints what happened, as JSON."""
import json
import os
import socket
import threading


def refused(action) -> str | None:
    try:
        action()
    except (OSError, RuntimeError) as error:
        return f"{type(error).__name__}: {error}"
    return None


def write(path: str) -> bool:
    name = f"{path}/.probe"
    if refused(lambda: open(name, "w").close()):
        return False
    os.remove(name)
    return True


status = dict(line.split(":\t", 1) for line in open("/proc/self/status").read().splitlines() if ":\t" in line)
print(json.dumps({
    "a_thread": refused(lambda: threading.Thread(target=int).start()),
    "outside": {a: refused(lambda a=a: socket.create_connection((a, 443), timeout=3).close()) for a in ("1.1.1.1", "140.82.112.3", "169.254.169.254")},
    "a_name": refused(lambda: socket.getaddrinfo("example.org", 443)),
    "interfaces": sorted(name for _, name in socket.if_nameindex()),
    "docker": os.path.exists("/var/run/docker.sock"),
    "credential_like": sorted(k for k in os.environ if any(w in k.upper() for w in ("TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "_KEY"))),
    "writable": [p for p in ("/", "/usr", "/etc", "/home", "/project", "/project/dbt", "/project/data", "/project/data/synthea", "/out", "/tmp") if write(p)],
    "capabilities": status["CapEff"], "no_new_privileges": status["NoNewPrivs"], "seccomp": status["Seccomp"], "threads": status["Threads"]}))
