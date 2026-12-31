"""Run a command that is not trusted, without network, privileges or a view of the machine (Phase 13).

    python run.py --name NAME --rw DIR:/out [--ro SRC:DST ...] [--env K=V ...] [--report FILE] -- COMMAND...
    python run.py --self-test

bwrap gives the command its own network, process, user and mount namespaces, no capabilities, an empty
environment and only the paths given here (the system's /usr and Java's configuration read-only, its own
/tmp in memory). A systemd user scope limits CPU, memory and processes; no root is needed. This program
stops the command if what it writes passes --disk, or if it takes longer than --seconds.

--proxy SOCKET is only for preparing dependencies: the command still has no network, and reaches the
hosts that allow_proxy.py allows through that socket.

It shares the machine's kernel: it is a barrier for software that is suspect, not for an attacker with
a kernel exploit. --self-test tries to get through each limit, and must fail to."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
UNITS = {"K": 2**10, "M": 2**20, "G": 2**30}


def size(text: str) -> int:
    m = re.fullmatch(r"(\d+)([KMG])", text)
    if not m:
        raise argparse.ArgumentTypeError(f"not a size: {text}")
    return int(m[1]) * UNITS[m[2]]


def used(paths: list[Path]) -> int:
    total = 0
    for top in paths:
        for directory, _, names in os.walk(top):
            for name in names:
                try:
                    total += os.lstat(os.path.join(directory, name)).st_blocks * 512
                except OSError:
                    pass
    return total


def command(args, unit: str) -> list[str]:
    links = [x for d in ("bin", "sbin", "lib", "lib64") if Path("/", d).is_symlink() for x in ("--symlink", f"usr/{d}", f"/{d}")]
    config = [x for p in ("/etc/java-17-openjdk", "/etc/alternatives", "/etc/ld.so.cache") if Path(p).exists() for x in ("--ro-bind", p, p)]
    out = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}",
           "-p", f"MemoryMax={args.memory}", "-p", "MemorySwapMax=0", "-p", f"TasksMax={args.tasks}", "-p", f"CPUQuota={args.cpus * 100}%",
           "prlimit", "--core=0", f"--fsize={args.disk}",
           "bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session", "--clearenv", "--cap-drop", "ALL",
           "--ro-bind", "/usr", "/usr", *links, *config, "--proc", "/proc", "--dev", "/dev",
           "--size", str(args.tmp), "--tmpfs", "/tmp", "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8"]
    for option, pairs in (("--ro-bind", args.ro), ("--bind", args.rw)):
        for pair in pairs:
            source, _, target = pair.rpartition(":")
            out += [option, str(Path(source).resolve(strict=True)), target]
    if args.proxy:
        out += ["--ro-bind", str(args.proxy.resolve(strict=True)), "/run/proxy.sock",
                "--ro-bind", str(HERE / "allow_proxy.py"), "/run/allow_proxy.py"]
    for pair in args.env:
        name, _, value = pair.partition("=")
        out += ["--setenv", name, value]
    inner = ["/usr/bin/python3", "-I", "/run/allow_proxy.py", "inside", "/run/proxy.sock", *args.command] if args.proxy else args.command
    return [*out, "--remount-ro", "/", "--chdir", args.chdir, "--", *inner]


def cgroup(unit: str) -> Path:
    uid = os.getuid()
    return Path(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/{unit}.scope")


def run(args, **options) -> dict:
    """Run it and say how it ended, the time and the most memory the kernel counted."""
    unit = f"pdr-{args.name}-{os.getpid()}-{time.monotonic_ns()}"
    group, seen, stopped = cgroup(unit), {"peak": 0, "anon": 0}, []
    writable = [Path(p.rpartition(":")[0]) for p in args.rw]
    started = time.monotonic()
    process = subprocess.Popen(command(args, unit), stdin=subprocess.DEVNULL, **options)

    def watch():
        last = 0.0
        while process.poll() is None:
            try:
                seen["peak"] = max(seen["peak"], int((group / "memory.peak").read_text()))
                anon = re.search(r"^anon (\d+)", (group / "memory.stat").read_text(), re.M)
                seen["anon"] = max(seen["anon"], int(anon[1]))
            except (OSError, TypeError):
                pass
            reason = "time" if time.monotonic() - started > args.seconds else None
            if time.monotonic() - last > 1:
                reason, last = reason or ("disk" if used(writable) > args.disk else None), time.monotonic()
            if reason:
                stopped.append(reason)
                subprocess.run(["systemctl", "--user", "kill", "--signal=KILL", f"{unit}.scope"], capture_output=True)
                process.kill()
                return
            time.sleep(0.1)

    watcher = threading.Thread(target=watch)
    watcher.start()
    out, err = process.communicate()
    watcher.join()
    return {"name": args.name, "exit_code": process.returncode, "stopped_for": stopped[0] if stopped else None,
            "seconds": round(time.monotonic() - started, 2), "memory_peak_mb": seen["peak"] >> 20,
            "memory_anonymous_peak_mb": seen["anon"] >> 20, "written_mb": used(writable) >> 20,
            "limits": {"cpus": args.cpus, "memory": args.memory, "tasks": args.tasks, "disk_mb": args.disk >> 20, "tmp_mb": args.tmp >> 20,
                       "seconds": args.seconds}, "network": "allowed hosts" if args.proxy else "none",
            **({"stdout": out, "stderr": err} if out is not None else {})}


INSIDE = r"""
import json, os, pathlib, socket, subprocess
def fails(f):
    try: f()
    except OSError as e: return True
    return False
status = dict(l.split(':\t', 1) for l in open('/proc/self/status').read().splitlines() if ':\t' in l)
print(json.dumps({
  'no route to an address': fails(lambda: socket.create_connection(('1.1.1.1', 443), 2)),
  'no name resolution': fails(lambda: socket.getaddrinfo('github.com', 443)),
  'only the loopback interface': [n for _, n in socket.if_nameindex()] == ['lo'],
  'no home, drives, run or variable data': not any(os.path.exists(p) for p in ('/home', '/root', '/mnt', '/media', '/var', '/opt', '/srv')) and not os.path.exists('/run'),
  'no container socket': not any(os.path.exists(p) for p in ('/var/run/docker.sock', '/run/docker.sock', '/run/containerd', '/run/user')),
  'empty environment': set(os.environ) <= {'PATH', 'HOME', 'LANG', 'PWD', 'LC_CTYPE'},
  'no capabilities': int(status['CapEff'], 16) == int(status['CapPrm'], 16) == int(status['CapBnd'], 16) == 0,
  'no new privileges': status['NoNewPrivs'] == '1',
  'no other user namespace': subprocess.run(['unshare', '-Ur', 'true'], capture_output=True).returncode != 0,
  'only its own processes': len([p for p in os.listdir('/proc') if p.isdigit()]) <= 3,
  'the system is read-only': fails(lambda: open('/usr/x', 'w')) and fails(lambda: open('/x', 'w')) and fails(lambda: os.mkdir('/etc/x')),
  'no Windows program can be started': not os.path.exists('/init'),
  'the output can be written': not fails(lambda: open('/out/ok', 'w').close()),
}))
"""


def self_test() -> int:
    """Each limit against something that tries to pass it."""
    def attempt(name: str, script: str, **limits) -> dict:
        with tempfile.TemporaryDirectory(dir=Path.home() / ".cache") as out:
            args = argparse.Namespace(name=f"test-{name}", ro=[], rw=[f"{out}:/out"], env=[], proxy=None, chdir="/out", report=None,
                                      command=["/usr/bin/python3", "-I", "-c", script],
                                      **{"cpus": 2, "memory": "512M", "tasks": 64, "disk": 64 << 20, "tmp": 32 << 20, "seconds": 30} | limits)
            return run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    inside = attempt("view", INSIDE)
    results = json.loads(inside["stdout"]) if inside["exit_code"] == 0 else {f"the view: {inside['stderr'][-300:]}": False}
    memory = attempt("memory", "x = bytearray(700 << 20)\nfor i in range(0, len(x), 4096): x[i] = 1\nprint('passed')")
    results["memory is limited"] = memory["exit_code"] != 0 and "passed" not in memory["stdout"]
    tasks = attempt("tasks", "import os, time\ntry:\n  for i in range(200):\n    if os.fork() == 0: time.sleep(20); os._exit(0)\n"
                             "  print('passed', flush=True)\nexcept OSError: print('refused', flush=True)\nos._exit(0)")
    results["processes are limited"] = tasks["stdout"].strip() == "refused"
    disk = attempt("disk", "import time\nfor n in range(40):\n  open(f'/out/{n}', 'wb').write(b'x' * (8 << 20)); time.sleep(.1)\nprint('passed')")
    results["what it writes is limited"] = disk["stopped_for"] == "disk"
    temporary = attempt("tmp", "open('/tmp/x', 'wb').write(b'x' * (48 << 20))\nprint('passed')")
    results["its /tmp is limited"] = temporary["exit_code"] != 0
    results["time is limited"] = attempt("time", "import time; time.sleep(60)", seconds=2)["stopped_for"] == "time"
    cpu = attempt("cpu", "import multiprocessing as m, time\ndef f(q):\n  e = time.time() + 3\n  while time.time() < e: pass\n  q.put(time.process_time())\n"
                         "q = m.get_context('fork').Queue()\np = [m.get_context('fork').Process(target=f, args=(q,)) for _ in range(8)]\n"
                         "[x.start() for x in p]\nprint(sum(q.get() for _ in p))")
    results["CPU is limited"] = cpu["exit_code"] == 0 and float(cpu["stdout"]) < 3 * 2 * 1.4
    for name, ok in results.items():
        print(f"{'ok    ' if ok else 'FAILED'} {name}")
    return 0 if all(results.values()) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--name", default="run")
    ap.add_argument("--ro", action="append", default=[], metavar="SRC:DST")
    ap.add_argument("--rw", action="append", default=[], metavar="SRC:DST")
    ap.add_argument("--env", action="append", default=[], metavar="K=V")
    ap.add_argument("--proxy", type=Path)
    ap.add_argument("--chdir", default="/tmp")
    ap.add_argument("--cpus", type=int, default=4)
    ap.add_argument("--memory", default="4G")
    ap.add_argument("--tasks", type=int, default=512)
    ap.add_argument("--disk", type=size, default=size("5G"))
    ap.add_argument("--tmp", type=size, default=size("512M"))
    ap.add_argument("--seconds", type=int, default=600)
    ap.add_argument("--report", type=Path)
    ap.add_argument("command", nargs="*")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if not args.command:
        ap.error("no command")
    result = run(args)
    if args.report:
        args.report.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), file=sys.stderr)
    return 1 if result["stopped_for"] else result["exit_code"] if result["exit_code"] >= 0 else 1


if __name__ == "__main__":
    sys.exit(main())
