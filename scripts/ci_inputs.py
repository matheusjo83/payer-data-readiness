"""What a CI job brings in from outside, before it works without network (item 13.4).

    python scripts/ci_inputs.py fetch GROUP...    download what is missing, check all of it, and put it in place
    python scripts/ci_inputs.py place GROUP...    the same without network: a missing file is an error

Groups: terminology (ICD-10-CM), ndc, conformance (the SQL on FHIR tests),
validator (the HL7 validator), packages (the FHIR packages it reads) and control (the extensions of the published DuckDB
that a scale campaign's control runs with; the one built here has them inside).

scripts/ci_inputs.json has the digest of every file, but for the ICD-10-CM releases and the validator, which are
where they are used. A file with another digest is refused, also when it comes from a cache. The FDA replaces its
NDC directory every day and keeps no old ones, so that one has rules instead of a digest: ndc_problems() tells an
update from a file that is not what it should be. Every job of a run uses the one copy the job `inputs` took. With NDC_SHA256
in the environment only the directory with that digest is taken: two campaigns that are compared have to read the same one.

data/ci_inputs/manifest.json says where each file came from, its version, its digest and how it was accepted."""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ingestion"), str(ROOT / "fhir")]
PINS = json.loads((ROOT / "scripts/ci_inputs.json").read_text())
STORE = ROOT / "data/ci_inputs/pinned"
MANIFEST = ROOT / "data/ci_inputs/manifest.json"
REGISTRIES = ("https://packages.fhir.org", "https://packages2.fhir.org/packages")
GROUPS = ("terminology", "ndc", "conformance", "validator", "packages", "control")
AGENT = {"User-Agent": "Mozilla/5.0 (payer-data-readiness reference data loader)"}


class InputError(Exception):
    pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def get(url: str) -> tuple[bytes, str | None]:
    last = None
    for _ in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=120) as response:
                return response.read(), response.headers.get("Last-Modified")
        except OSError as e:
            last = e
    raise InputError(f"{url} could not be downloaded ({type(last).__name__})")


def pinned(name: str, urls: list[str], sha256: str, network: bool, store: Path | None = None) -> bytes:
    """A file with this digest, from the store or, with network, from its source."""
    path = (store or STORE) / name
    if path.is_file():
        data = path.read_bytes()
        if digest(data) == sha256:
            return data
        path.unlink()
        if not network:
            raise InputError(f"{name} in the store has another digest")
    if not network:
        raise InputError(f"{name} is not in the store")
    problem = None
    for url in urls:
        try:
            data, _ = get(url)
        except InputError as e:
            problem = e
            continue
        if digest(data) != sha256:
            raise InputError(f"{url} gives a file with another digest: {digest(data)}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return data
    raise problem or InputError(f"{name}: no source")


def ndc_problems(data: bytes, published: datetime | None, now: datetime, rules: dict = PINS["ndc"]) -> list[str]:
    """[] for the reviewed directory, or for a plausible update of it."""
    reviewed = rules["reviewed"]
    before = datetime.fromisoformat(reviewed["published"])
    if published is None:
        return ["no publication date"]
    problems = []
    if published > now + timedelta(days=1):
        problems.append("published in the future")
    if published < before:
        problems.append("older than the reviewed one")
    if (published == before) != (digest(data) == reviewed["sha256"]):
        problems.append("the content changed and the date did not, or the date alone")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sorted(z.namelist()) != rules["members"]:
                return [*problems, "other files inside"]
            text = z.read("package.txt")
    except (zipfile.BadZipFile, OSError, KeyError) as e:
        return [*problems, f"not a readable zip ({type(e).__name__})"]
    lines = text.splitlines()
    if not lines or lines[0].decode("latin-1").rstrip("\r").split("\t") != rules["columns"]:
        return [*problems, "other columns"]
    if any(line.count(b"\t") != len(rules["columns"]) - 1 for line in lines[1:]):
        problems.append("rows with another number of columns")
    if abs(len(lines) - 1 - reviewed["packages"]) > rules["largest_change"] * reviewed["packages"]:
        problems.append(f"{len(lines) - 1} packages, and the reviewed one has {reviewed['packages']}")
    return problems


def suite(data: bytes) -> dict[str, bytes]:
    """The test files of the archive. GitHub may compress it in another way, so what is pinned is their content."""
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {Path(m.name).name: tar.extractfile(m).read() for m in tar
                if m.isfile() and re.fullmatch(r"[^/]+/tests/[\w-]+\.json", m.name)}


def suite_digest(files: dict[str, bytes]) -> str:
    return digest("".join(f"{digest(files[n])}  {n}\n" for n in sorted(files)).encode())


def place(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def take_terminology(network: bool, seen: list) -> None:
    from load_terminology import CACHE_DIR, ICD10CM_RELEASES
    for year, (url, sha256) in ICD10CM_RELEASES.items():
        name = f"icd10cm_fy{year}.zip"
        place(ROOT / CACHE_DIR / name, pinned(name, [url], sha256, network))
        seen.append({"name": f"icd-10-cm/{year}", "version": f"FY{year}", "source": url, "sha256": sha256, "accepted": "digest"})


def take_ndc(network: bool, seen: list) -> None:
    target = ROOT / "data/terminology/ndctext.zip"
    stamp = target.with_suffix(".modified")
    if network:
        data, modified = get(PINS["ndc"]["url"])
        place(target, data)
        place(stamp, (modified or "").encode())
    if not target.is_file() or not stamp.is_file():
        raise InputError("no NDC directory")
    data = target.read_bytes()
    try:
        published = parsedate_to_datetime(stamp.read_text())
    except ValueError:
        published = None
    if problems := ndc_problems(data, published, datetime.now(timezone.utc)):
        target.unlink()
        raise InputError("the NDC directory is not the reviewed one nor an update of it: " + "; ".join(problems))
    if (wanted := os.environ.get("NDC_SHA256", "")) and digest(data) != wanted:
        raise InputError(f"the NDC directory is {digest(data)}, and this run asks for {wanted}")
    same = digest(data) == PINS["ndc"]["reviewed"]["sha256"]
    seen.append({"name": "ndc", "version": published.isoformat(), "source": PINS["ndc"]["url"], "sha256": digest(data),
                 "accepted": "digest" if same else "rules: an update since the reviewed one"})


def take_conformance(network: bool, seen: list) -> None:
    commit, expected = PINS["conformance"]["commit"], PINS["conformance"]["tests_sha256"]
    url = f"https://codeload.github.com/FHIR/sql-on-fhir.js/tar.gz/{commit}"
    path = STORE / f"sql-on-fhir-{commit}.tar.gz"
    if not path.is_file():
        if not network:
            raise InputError("the SQL on FHIR tests are not in the store")
        place(path, get(url)[0])
    files = suite(path.read_bytes())
    if suite_digest(files) != expected:
        path.unlink()
        raise InputError("the SQL on FHIR tests have another content")
    for name, data in files.items():
        place(ROOT / "data/sof_tests" / name, data)
    seen.append({"name": "sql-on-fhir tests", "version": commit, "source": url, "sha256": expected, "accepted": "digest of the test files"})


def take_validator(network: bool, seen: list) -> None:
    import validate
    name = validate.VALIDATOR_JAR.name
    pinned(name, [validate.VALIDATOR_URL], validate.VALIDATOR_SHA256, network)
    target = ROOT / validate.VALIDATOR_JAR
    target.parent.mkdir(exist_ok=True)
    shutil.copyfile(STORE / name, target)
    seen.append({"name": "hl7 validator", "version": validate.VALIDATOR_VERSION, "source": validate.VALIDATOR_URL,
                 "sha256": validate.VALIDATOR_SHA256, "accepted": "digest"})


def unpack_package(archive: Path, target: Path) -> None:
    """As published, but for an index that does not list the package's files: the validator would believe it and not see
    them. (That of hl7.fhir.uv.subscriptions-backport.r4 1.1.0 is empty.) Without one, the validator makes its own, as it
    does when it installs a package itself."""
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter="data")
    index = target / "package/.index.json"
    if index.exists():
        listed = {f.get("filename") for f in json.loads(index.read_text()).get("files", [])}
        if {p.name for p in index.parent.glob("*.json")} - {"package.json", ".index.json"} - listed:
            index.unlink()


def take_packages(network: bool, seen: list, home: Path | None = None) -> None:
    """Into an empty package cache: the validator reads these and no others."""
    cache = (home or Path.home()) / ".fhir/packages"
    if cache.exists() and any(cache.iterdir()):
        raise InputError(f"{cache} has packages already")
    cache.mkdir(parents=True, exist_ok=True)

    def bring(item):
        package, sha256 = item
        name, _, version = package.partition("#")
        pinned(f"packages/{package}.tgz", [f"{r}/{name}/{version}" for r in REGISTRIES], sha256, network)
        return {"name": package, "version": version, "source": REGISTRIES[0], "sha256": sha256, "accepted": "digest"}
    with ThreadPoolExecutor(6) as pool:
        seen += list(pool.map(bring, PINS["fhir_packages"].items()))
    # 150,000 small files: in processes, because Python's threads would take turns.
    with ProcessPoolExecutor(4) as pool:
        for done in [pool.submit(unpack_package, STORE / f"packages/{p}.tgz", cache / p) for p in PINS["fhir_packages"]]:
            done.result()


def take_control(network: bool, seen: list, home: Path | None = None) -> None:
    """Where DuckDB looks for its extensions, which it then does not download. It checks their signature when it loads them."""
    control = PINS["control"]
    target = (home or Path.home()) / f".duckdb/extensions/v{control['version']}/linux_amd64"
    for name, (packed, sha256) in control["files"].items():
        data = gzip.decompress(pinned(f"control/{name}.gz", [f"{control['source']}{name}.gz"], packed, network))
        if digest(data) != sha256:
            raise InputError(f"{name} has another content")
        place(target / name, data)
        seen.append({"name": name, "version": control["version"], "source": control["source"], "sha256": sha256, "accepted": "digest"})


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=("fetch", "place"))
    ap.add_argument("groups", nargs="+", choices=GROUPS)
    args = ap.parse_args()
    seen = []
    try:
        for group in args.groups:
            globals()[f"take_{group}"](args.command == "fetch", seen)
    except InputError as e:
        print(f"Not used: {e}", file=sys.stderr)
        return 1
    place(MANIFEST, (json.dumps({"inputs": seen}, indent=1) + "\n").encode())
    print("\n".join(f"{i['sha256'][:12]}  {i['name']} {i['version']} ({i['accepted']})" for i in seen))
    return 0


if __name__ == "__main__":
    sys.exit(main())
