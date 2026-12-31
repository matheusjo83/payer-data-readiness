"""Whether what is installed is what was built: every file of each package built here (manifest.json), byte by byte.

    python security/rebuilds/installed.py                  this Python's packages, and which Python it is
    python security/rebuilds/installed.py image NAME...    the packages inside images: read, not run
    python security/rebuilds/installed.py extensions       that DuckDB has its extensions inside, with nothing to download or read
    python security/rebuilds/installed.py control          for a scale campaign's control: the published DuckDB, with the pinned files

pip checks the digest of a package when it installs it. This looks at what is there afterwards, which is what runs, and prints
the digest of each native library: a decision about a library names that digest. A package that a place does not have is not
an error there, but a place with none of them is."""

import hashlib
import io
import json
import subprocess
import sys
import sysconfig
import tarfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WHEELS = HERE.parents[1] / "data/wheels"
SITE = "/usr/local/lib/python3.12/site-packages"
# pip writes these itself.
OWN = {"RECORD", "INSTALLER", "REQUESTED", "direct_url.json"}


def built() -> dict[str, dict[str, str]]:
    """The files of each package, from the wheel that has the digest of the manifest."""
    out = {}
    for name, wheel in json.loads((HERE / "manifest.json").read_text())["wheels"].items():
        data = (WHEELS / wheel["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != wheel["sha256"]:
            raise SystemExit(f"{wheel['file']} is not the file of the manifest")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            out[name] = {i.filename: hashlib.sha256(z.read(i)).hexdigest() for i in z.infolist()
                         if not i.is_dir() and i.filename.rsplit("/", 1)[-1] not in OWN and ".data/" not in i.filename}
    return out


def of_directory(root: Path, names: set[str]) -> dict[str, str]:
    return {n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in names if (root / n).is_file()}


def of_image(image: str, names: set[str]) -> dict[str, str]:
    container = subprocess.run(["docker", "create", "--network", "none", image], capture_output=True, text=True, check=True).stdout.strip()
    try:
        files = subprocess.run(["docker", "cp", f"{container}:{SITE}/.", "-"], capture_output=True, check=True).stdout
    finally:
        subprocess.run(["docker", "rm", container], capture_output=True, check=True)
    with tarfile.open(fileobj=io.BytesIO(files)) as tar:
        return {n: hashlib.sha256(tar.extractfile(m).read()).hexdigest() for m in tar if m.isfile() and (n := m.name.removeprefix("./")) in names}


def interpreter() -> list[str]:
    """The Python that runs the pipeline is the machine's and not one of this project's images: what it is, and what it brings."""
    import pyexpat
    import sqlite3
    import ssl
    shared = Path(sysconfig.get_config_var("LIBDIR") or "", sysconfig.get_config_var("INSTSONAME") or "")
    files = [Path(sys.executable).resolve(), *([shared] if shared.is_file() and ".so" in shared.name else [])]
    return [f"Python {sys.version.split()[0]}, {pyexpat.EXPAT_VERSION}, {ssl.OPENSSL_VERSION}, SQLite {sqlite3.sqlite_version}",
            *(f"  {hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}" for f in files)]


def extensions() -> dict[str, str]:
    """How each extension that the lakehouse needs came, in a DuckDB that may neither download nor look for one."""
    import duckdb
    con = duckdb.connect(config={"autoinstall_known_extensions": "false", "autoload_known_extensions": "false"})
    for name in ("ducklake", "postgres_scanner"):
        con.execute(f"LOAD {name}")
    return dict(con.execute("SELECT extension_name, install_mode FROM duckdb_extensions() "
                            "WHERE loaded AND extension_name IN ('ducklake', 'postgres_scanner')").fetchall())


def control_problems(home: Path | None = None) -> list[str]:
    """The published DuckDB of the control loads its extensions from the files that are pinned, and does not download any."""
    import duckdb
    control = json.loads((HERE.parents[1] / "scripts/ci_inputs.json").read_text())["control"]
    problems = [] if duckdb.__version__ == control["version"] else [f"DuckDB {duckdb.__version__} is not the control"]
    place = (home or Path.home()) / f".duckdb/extensions/v{control['version']}/linux_amd64"
    for name, (_, sha256) in control["files"].items():
        if not (place / name).is_file() or hashlib.sha256((place / name).read_bytes()).hexdigest() != sha256:
            problems.append(f"{name} is not the pinned file")
    if not problems and set(extensions()) != {"ducklake", "postgres_scanner"}:
        problems.append("the extensions do not load")
    return problems


def compare(packages: dict[str, dict[str, str]], found: dict[str, str]) -> tuple[list[str], list[str]]:
    """The packages that are there, and what is wrong with their files."""
    present = [name for name, files in packages.items() if any(f in found for f in files)]
    problems = [f"{name}: {f} is {'missing' if f not in found else 'another file'}" for name in present
                for f, digest in sorted(packages[name].items()) if found.get(f) != digest]
    return present, problems or ([] if present else ["none of the packages built here is there"])


def main() -> int:
    if sys.argv[1:] == ["extensions"]:
        found = extensions()
        print(f"DuckDB's extensions: {found}")
        return int(found != {"ducklake": "STATICALLY_LINKED", "postgres_scanner": "STATICALLY_LINKED"})
    if sys.argv[1:] == ["control"]:
        problems = control_problems()
        print("; ".join(problems) or "The control's DuckDB has its own extensions, by digest")
        return int(bool(problems))
    packages = built()
    names = {f for files in packages.values() for f in files}
    places = {i: of_image(i, names) for i in sys.argv[2:]} if sys.argv[1:2] == ["image"] else {"this Python": of_directory(Path(sysconfig.get_paths()["platlib"]), names)}
    failed = False
    if sys.argv[1:2] != ["image"]:
        print("\n".join(interpreter()))
    for place, found in places.items():
        present, problems = compare(packages, found)
        failed |= bool(problems)
        print(f"{place}: {len(present)} packages, {sum(len(packages[n]) for n in present)} files: {'; '.join(problems[:20]) or 'every one is the file that was built'}")
        for name in present:
            for f in sorted(packages[name]):
                if ".so" in f.rsplit("/", 1)[-1] and f in found:
                    print(f"  {found[f]}  {f}")
    return int(failed or not places)


if __name__ == "__main__":
    sys.exit(main())
