"""Runs one step of the scale benchmark and measures it, inside the isolation (scripts/ci_offline.sh).

    python scripts/scale_step.py RESULT.json COMMAND...

The measure is taken here so that it has the step alone, without the time the isolation takes to be made and tried. RESULT.json
first has the step's process group, by which the benchmark can stop it, and at the end its time, processor time, peak memory
(the largest resident set of the process and of every descendant it waited for, from the kernel) and exit status."""

import json
import os
import subprocess
import sys
import time


def main() -> int:
    target, command = sys.argv[1], sys.argv[2:]

    def write(result: dict) -> None:
        with open(f"{target}.new", "w") as f:
            json.dump(result, f)
        os.replace(f"{target}.new", target)
    start = time.monotonic()
    process = subprocess.Popen(command, start_new_session=True)
    write({"group": process.pid})
    _, status, usage = os.wait4(process.pid, 0)
    seconds = time.monotonic() - start
    process.returncode = os.waitstatus_to_exitcode(status)
    write({"group": process.pid, "seconds": seconds, "cpu_seconds": usage.ru_utime + usage.ru_stime, "peak_rss_kib": usage.ru_maxrss,
           "exit_code": process.returncode})
    return process.returncode if process.returncode >= 0 else 128 - process.returncode


if __name__ == "__main__":
    sys.exit(main())
