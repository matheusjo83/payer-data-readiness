"""Leaves files out of a package built here, and says so in the package itself.

    leave_out.py source PACKAGE DIRECTORY    delete from the source what inputs.json lists for the package, and nothing else
    leave_out.py mark PACKAGE WHEEL          write PROJECT_BUILD.json in the wheel, and a build number in its name

The list is explicit. A path that is not there is an error, and so is a file of these kinds that nobody listed: a new
version may bring another. PROJECT_BUILD.json stays with the package after it is installed. With it, and with the build number
(`1pdr` in the name of the file and in WHEEL), nobody takes this build for its authors'."""

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD = "1pdr"
# What a browser or a Java machine runs. No file of these kinds stays in a package from which files are left out.
KINDS = (".html", ".htm", ".js", ".mjs", ".css", ".map", ".wasm", ".jar", ".class")
MARK = "PROJECT_BUILD.json"


def listed(package: str) -> dict[str, str]:
    groups = json.loads((HERE / "inputs.json").read_text())["left_out"][package]
    return {path: group["why"] for group in groups for path in group["paths"]}


def remaining(names) -> list[str]:
    """By the end of the name, or by a version in the place of it, as in `vega@5.31.0`."""
    return sorted(n for n in names if n.lower().endswith(KINDS) or "@" in n.rsplit("/", 1)[-1])


def source(package: str, directory: Path) -> None:
    for path in listed(package):
        (directory / path).unlink()     # an error if it is not there
    if found := remaining(p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()):
        raise SystemExit(f"{package}: files for a browser or for Java that nobody listed: {found}")


def mark(package: str, wheel: Path) -> None:
    item = json.loads((HERE / "inputs.json").read_text())["files"][package]
    temp = Path("/tmp/marked")
    subprocess.run([sys.executable, "-m", "wheel", "unpack", "--dest", temp, wheel], check=True, stdout=subprocess.DEVNULL)
    tree, = temp.iterdir()
    info, = tree.glob("*.dist-info")
    (info / MARK).write_text(json.dumps({
        "about": "Built by the project payer-data-readiness from its authors' source, and not by its authors. The files below were left out; no other was changed.",
        "source": {k: item[k] for k in ("pypi", "file", "sha256")}, "left_out": listed(package)}, indent=1) + "\n")
    wheel.unlink()
    subprocess.run([sys.executable, "-m", "wheel", "pack", "--build-number", BUILD, "--dest-dir", wheel.parent, tree], check=True, stdout=subprocess.DEVNULL)
    made, = wheel.parent.glob("*.whl")
    with zipfile.ZipFile(made) as z:
        check(z)


def check(z: zipfile.ZipFile) -> None:
    """RECORD names each file, with its digest, and nothing that was left out is there."""
    import base64
    import csv
    record, = (n for n in z.namelist() if n.endswith(".dist-info/RECORD"))
    rows = {name: (digest, size) for name, digest, size in csv.reader(z.read(record).decode().splitlines())}
    if rows.keys() != set(z.namelist()) or remaining(rows):
        raise SystemExit("RECORD and the files of the wheel differ, or a file for a browser or for Java stayed")
    for name, (digest, size) in rows.items():
        data = z.read(name)
        expected = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        if name != record and (digest, int(size)) != (expected, len(data)):
            raise SystemExit(f"{name}: not what RECORD says")


if __name__ == "__main__":
    {"source": source, "mark": mark}[sys.argv[1]](sys.argv[2], Path(sys.argv[3]))
