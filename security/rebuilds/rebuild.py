"""Python packages this project builds from their authors' source, because no published file has any proof of its build
(docs/provenance-policy-proposal.md, level P2). Needs Docker; the outside world only in `fetch`.

    python security/rebuilds/rebuild.py ensure           the wheels in data/wheels/: checked, or built if one is not there
    python security/rebuilds/rebuild.py prove [--report FILE]   build each one twice, in two places, and compare the bytes

What comes in is in inputs.json, by digest, and what has to come out in manifest.json. A wheel with another digest is not
used: pip refuses it too, because the lock files name the same digest. No wheel is in the repository."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA = ROOT / "data"
INPUTS = json.loads((HERE / "inputs.json").read_text())
PACKAGES = tuple(INPUTS["packages"])
# Built only to compare with what their authors publish, which is what is used.
PROOFS = tuple(INPUTS["proofs"])
LIMITS = ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only", "--memory=6g", "--memory-swap=6g",
          "--pids-limit=1024", "--tmpfs=/tmp:exec,size=5g,mode=1777")
# These take more memory to compile, and DuckDB's files do not fit there: they go to the disk.
LARGE = {p: ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only", "--memory=10g", "--memory-swap=10g", "--pids-limit=1024")
         for p in ("duckdb", "rapidfuzz")}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest() -> dict:
    return json.loads((HERE / "manifest.json").read_text())["wheels"]


def location(item: dict) -> str:
    """The address of a file: PyPI's own index has it by name, version and file."""
    if "url" in item:
        return item["url"]
    name, version = item["pypi"].split("==")
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as answer:
        urls = {u["filename"]: u["url"] for u in json.load(answer)["urls"]}
    return urls[item["file"]]


def download(url: str, expected: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "rebuild"}), timeout=300) as answer:
        data = answer.read()
    if hashlib.sha256(data).hexdigest() != expected:
        raise SystemExit(f"{url}: what came is not the file expected")
    return data


def needs(package: str) -> list[str]:
    return INPUTS["packages"].get(package) or INPUTS["proofs"][package]["needs"]


def fetch(target: Path, packages: tuple = PACKAGES) -> None:
    """The files of inputs.json that these packages need, and the Rust libraries by the digests of each Cargo.lock. Nothing of
    what is brought runs here."""
    target.mkdir(parents=True, exist_ok=True)
    for name in sorted({n for p in packages for n in needs(p)}):
        item = INPUTS["files"][name]
        path = target / item["file"]
        if not path.is_file() or digest(path) != item["sha256"]:
            path.write_bytes(download(location(item), item["sha256"]))
    for package in packages:
        if "rust" in needs(package):
            libraries(target, package)


def libraries(files: Path, package: str) -> None:
    """The Rust libraries of a Cargo.lock, by its digests, as the directory Cargo takes them from instead of the network."""
    source, target = files / INPUTS["files"][package]["file"], files / "crates"
    target.mkdir(exist_ok=True)
    with tarfile.open(source) as archive:
        name = next(n for n in archive.getnames() if re.fullmatch(r"[^/]+/Cargo\.lock", n))
        listed = tomllib.loads(archive.extractfile(name).read().decode())["package"]
    commits = [i["url"].rpartition("/")[2] for n, i in INPUTS["files"].items() if n in needs(package) and "url" in i]
    wanted = {}
    for item in listed:
        if "source" not in item:        # the package itself
            continue
        if item["source"] == "registry+https://github.com/rust-lang/crates.io-index":
            wanted[f"{item['name']}-{item['version']}.crate"] = (item["name"], item["checksum"])
        elif item["source"].rpartition("#")[2] not in commits:
            raise SystemExit(f"{item['name']}: not from the registry, and its commit is not one of the inputs")

    def one(file: str) -> None:
        name, checksum = wanted[file]
        path = target / file
        if not path.is_file() or digest(path) != checksum:
            path.write_bytes(download(f"https://static.crates.io/crates/{name}/{file}", checksum))

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, wanted))
    (target / f"{package}.json").write_text(json.dumps({f: c for f, (_, c) in wanted.items()}, indent=1, sort_keys=True) + "\n")


def build(package: str, files: Path, out: Path, place: str) -> list[Path]:
    """What one build gives: a wheel, or a proof's libraries."""
    out.mkdir(parents=True)
    names = out.with_name(f"{out.name}-names")
    names.write_text("".join(f"{n} {INPUTS['files'][n]['file']}\n" for n in needs(package)))
    volumes = [f"--volume={files}:/in:ro", f"--volume={HERE}:/recipe:ro", f"--volume={names}:/names:ro", f"--volume={out}:/out"]
    if package in LARGE:
        scratch = out.with_name(f"{out.name}-tmp")
        scratch.mkdir()
        volumes.append(f"--volume={scratch}:/tmp")
    image = INPUTS["proofs"][package]["image"] if package in PROOFS else INPUTS["image"]
    subprocess.run(["docker", "run", "--rm", "--network=none", f"--user={os.getuid()}:{os.getgid()}", *LARGE.get(package, LIMITS), *volumes,
                    image, "bash", "/recipe/build.sh", package, place], check=True)
    made = sorted(p for p in out.iterdir() if p.suffix in (".whl", ".jar"))
    if not made or package in PACKAGES and len(made) != 1:
        raise SystemExit(f"{package}: {len(made)} files, one expected")
    return made


def missing(target: Path, expected: dict) -> list[str]:
    return [p for p, w in expected.items() if not (target / w["file"]).is_file() or digest(target / w["file"]) != w["sha256"]]


def ensure(target: Path) -> int:
    expected = manifest()
    absent = missing(target, expected)
    if absent:
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=DATA) as temp:
            files = DATA / "rebuild_inputs"
            fetch(files, tuple(absent))
            for package in absent:
                wheel, = build(package, files, Path(temp) / package, "/tmp/build")
                if (wheel.name, digest(wheel)) != (expected[package]["file"], expected[package]["sha256"]):
                    print(f"{package}: the build gave another file, {digest(wheel)}: it is not used")
                    return 1
                shutil.copyfile(wheel, target / wheel.name)
    for path in target.glob("*.whl"):       # nothing else for pip to find
        if path.name not in {w["file"] for w in expected.values()}:
            path.unlink()
    # With the digests in the links pip takes these files. In a plain directory they have none, and pip prefers PyPI's file of
    # the same version, only to refuse it for its digest.
    links = "".join(f'<a href="{w["file"]}#sha256={w["sha256"]}">{w["file"]}</a>\n' for w in expected.values())
    (target / "index.html").write_text(f"<!DOCTYPE html>\n{links}")
    print("\n".join(f"{w['sha256']}  {w['file']}" for w in expected.values()))
    return 0


def members(wheel: Path, place: str) -> dict[str, bytes]:
    """The files of a wheel, but for its own list of digests, with the build directory's name written the same."""
    with zipfile.ZipFile(wheel) as z:
        return {n: z.read(n).replace(place.encode(), b"/PLACE") for n in z.namelist() if not n.endswith(".dist-info/RECORD")}


def recipe() -> str:
    """One digest for what decides the result: the inputs and the three programs."""
    return hashlib.sha256("".join(digest(HERE / n) for n in ("inputs.json", "build.sh", "leave_out.py", "rebuild.py")).encode()).hexdigest()


def prove(report: Path | None, keep: Path | None, packages: tuple = PACKAGES + PROOFS) -> int:
    with tempfile.TemporaryDirectory(dir=DATA) as temp:
        files = DATA / "rebuild_inputs"
        fetch(files, packages)
        places = {"a": "/tmp/build", "b": "/tmp/another/place"}
        one = lambda job: build(job[0], files, Path(temp) / job[1] / job[0], places[job[1]])     # noqa: E731
        jobs = [(p, side) for p in packages for side in places]
        large = [j for j in jobs if j[0] in LARGE]
        # Two at a time: the largest of these takes one processor and about 3 GB. Then those that need the machine.
        with ThreadPoolExecutor(2) as pool:
            made = dict(zip([j for j in jobs if j not in large], pool.map(one, [j for j in jobs if j not in large])))
        made |= {j: one(j) for j in large}
        found = {}
        for p in packages:
            for a, b in zip(made[p, "a"], made[p, "b"], strict=True):
                name = p if p in PACKAGES else a.stem
                found[name] = {"file": a.name, "sha256": digest(a), "second_build_sha256": digest(b), "equal": a.read_bytes() == b.read_bytes(),
                               # A wheel may write down where it was built, as pydantic-core's own list of its libraries does.
                               "equal_but_for_the_place": members(a, places["a"]) == members(b, places["b"]),
                               "source_sha256": INPUTS["files"][p]["sha256"], "recipe_sha256": recipe()}
                listed = a.with_name("libraries.txt")
                if listed.is_file():
                    found[name]["libraries"] = listed.read_text().split("\n")[:-1]
                if keep:
                    keep.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(a, keep / a.name)
                    shutil.copyfile(b, keep / f"second-{b.name}")
    if report:
        report.write_text(json.dumps(found, indent=1) + "\n")
    print(json.dumps({p: {k: v for k, v in f.items() if k != "libraries"} for p, f in found.items()}, indent=1))
    return 0 if all(f["equal_but_for_the_place"] for f in found.values()) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Python packages built from their authors' source.")
    ap.add_argument("command", choices=("ensure", "prove"))
    ap.add_argument("--target", type=Path, default=DATA / "wheels")
    ap.add_argument("--report", type=Path)
    ap.add_argument("--only", nargs="+", choices=PACKAGES + PROOFS, default=PACKAGES + PROOFS, help="prove: these packages")
    ap.add_argument("--keep", type=Path, help="prove: where to leave both builds")
    args = ap.parse_args()
    DATA.mkdir(exist_ok=True)
    return ensure(args.target) if args.command == "ensure" else prove(args.report, args.keep and args.keep.resolve(), tuple(args.only))


if __name__ == "__main__":
    sys.exit(main())
