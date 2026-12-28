"""What a CI job used (item 13.4): the runner's memory, processors and disk, and each container's memory and CPU.

    python scripts/ci_watch.py start     samples every 3 seconds, in the background, until the job ends
    python scripts/ci_watch.py report    the most seen until now, in the log and in the run's summary

It is also the limit of storage that Docker does not have for a container's own layer: if less than 4 GB of the
runner's disk are left, it stops the project's containers, and the job fails."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

FILE = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "ci_watch.json"
SLICE = Path("/sys/fs/cgroup/system.slice")
LEAST_DISK = 4 * 2**30


def number(path: Path) -> int:
    try:
        return int(path.read_text())
    except (OSError, ValueError):
        return 0


def names() -> dict[str, str]:
    done = subprocess.run(["docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"], capture_output=True, text=True)
    return dict(line.split() for line in done.stdout.splitlines())


def cpu_seconds(directory: Path) -> float:
    try:
        return int((directory / "cpu.stat").read_text().split()[1]) / 1e6
    except (OSError, IndexError, ValueError):
        return 0.0


def host() -> dict:
    memory = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":") for line in Path("/proc/meminfo").read_text().splitlines())}
    ticks = [int(x) for x in Path("/proc/stat").read_text().split("\n")[0].split()[1:]]
    disk = os.statvfs("/")
    return {"memory": memory["MemTotal"] - memory["MemAvailable"], "busy": sum(ticks) - ticks[3] - ticks[4], "ticks": sum(ticks),
            "disk_free": disk.f_bavail * disk.f_frsize, "tasks": int(Path("/proc/loadavg").read_text().split()[3].split("/")[1])}


def sample(seen: dict) -> None:
    now = host()
    if "last" in seen:
        spent = now["ticks"] - seen["last"]["ticks"]
        busy = 100 * (now["busy"] - seen["last"]["busy"]) / spent if spent else 0
        seen["cpu_busy"] = seen.get("cpu_busy", 0) + busy
        seen["samples"] = seen.get("samples", 0) + 1
    seen["last"] = now
    for key in ("memory", "tasks"):
        seen[f"most_{key}"] = max(seen.get(f"most_{key}", 0), now[key])
    seen["least_disk"] = min(seen.get("least_disk", now["disk_free"]), now["disk_free"])
    seen["first_disk"] = seen.get("first_disk", now["disk_free"])
    for container, name in names().items():
        directory = SLICE / f"docker-{container}.scope"
        c = seen.setdefault("containers", {}).setdefault(name, {"most_memory": 0, "cpu": {}, "most_tasks": 0})
        c["most_memory"] = max(c["most_memory"], number(directory / "memory.current"), number(directory / "memory.peak"))
        c["most_tasks"] = max(c["most_tasks"], number(directory / "pids.current"))
        c["cpu"][container[:12]] = max(c["cpu"].get(container[:12], 0), cpu_seconds(directory))
    if now["disk_free"] < LEAST_DISK and not seen.get("stopped"):
        seen["stopped"] = sorted(names().values())
        subprocess.run(["docker", "compose", "--profile", "api", "--profile", "dashboard", "kill"], capture_output=True)


def watch() -> None:
    seen: dict = {}
    while True:
        sample(seen)
        partial = FILE.with_suffix(".part")
        partial.write_text(json.dumps(seen))
        partial.replace(FILE)
        time.sleep(3)


def report() -> int:
    if not FILE.exists():
        print("No samples")
        return 1
    seen = json.loads(FILE.read_text())
    gb = 2**30
    lines = [f"| The runner: most memory {seen['most_memory'] / gb:.1f} GB, processors {seen.get('cpu_busy', 0) / max(seen.get('samples', 0), 1):.0f}% busy, "
             f"{(seen['first_disk'] - seen['least_disk']) / gb:.1f} GB written, {seen['least_disk'] / gb:.0f} GB left, {seen['most_tasks']} threads |", "|---|"]
    lines += [f"| {n}: {c['most_memory'] / gb:.2f} GB, {sum(c['cpu'].values()):.0f} s of CPU, {c['most_tasks']} threads |"
              for n, c in sorted(seen.get("containers", {}).items())]
    print("RESOURCES " + json.dumps({k: v for k, v in seen.items() if k != "last"}))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as f:
            f.write("\n".join(lines) + "\n\n")
    if seen.get("stopped"):
        print("The disk was almost full: the containers were stopped", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["start"]:
        subprocess.Popen([sys.executable, __file__, "watch"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    elif sys.argv[1:] == ["watch"]:
        watch()
    elif sys.argv[1:] == ["report"]:
        sys.exit(report())
    else:
        sys.exit(__doc__)
