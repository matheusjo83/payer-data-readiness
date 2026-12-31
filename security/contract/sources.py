"""Does an artifact correspond to its authors' source? The evidence of level P2 (ADR 0013), found again in each evaluation.

policy.py calls it with the artifact's bytes. Two ways:

  files-equal   every file of a package is in the source archive, byte for byte but for line endings, or is one of the files
                that trust.json explains, by path and digest. For packages without compiled code.
  rebuild       the artifact is what the project's own recipe gives (security/rebuilds/): the report of the two builds names
                its digest, the source's and the recipe's.

The archive is read and never unpacked, and nothing in it runs. What does not match is listed, never left out."""

import hashlib
import re
import tarfile
import zipfile
from collections import defaultdict
from pathlib import Path

# What the packaging program writes. Any other file in the same directory has to be explained like the rest.
WRITTEN = re.compile(r"[^/]+\.dist-info/(?:METADATA|WHEEL|RECORD|INSTALLER|top_level\.txt|entry_points\.txt|zip-safe|"
                     r"(?:licenses/.+|(?:LICEN[CS]E|COPYING|NOTICE|AUTHORS)[^/]*))")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def lines(data: bytes) -> str:
    return digest(data.replace(b"\r\n", b"\n"))


def source_files(path: Path) -> dict[str, set[str]]:
    """Content to the names it has in the source."""
    found = defaultdict(set)
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for item in z.infolist():
                if not item.is_dir():
                    found[lines(z.read(item))].add(item.filename)
    else:
        with tarfile.open(path) as t:
            for item in t:
                if item.isfile():
                    found[lines(t.extractfile(item).read())].add(item.name)
    return found


def files_equal(artifact: Path, source: Path, expected: dict) -> dict:
    there = source_files(source)
    explained = {(e["path"], e["sha256"]) for e in expected["explained"]}
    unexplained = []
    with zipfile.ZipFile(artifact) as z:
        for item in z.infolist():
            if item.is_dir() or WRITTEN.fullmatch(item.filename):
                continue
            data = z.read(item)
            name = item.filename.rsplit("/", 1)[-1]
            same = any(n.rsplit("/", 1)[-1] == name for n in there.get(lines(data), ()))
            if data.strip() and not same and (item.filename, digest(data)) not in explained:
                unexplained.append(item.filename)
    return {"source_sha256": digest(source.read_bytes()), "recipe_sha256": None, "unexplained": unexplained}


def rebuilt(sha256: str, builds: dict) -> dict:
    """From the report of `security/rebuilds/rebuild.py prove`."""
    build = next((b for b in builds.values() if b["sha256"] == sha256), None)
    if build is None:
        return {"error": "no build gave this file"}
    if build["equal_but_for_the_place"] is not True:
        return {"error": "two builds gave different files"}
    return {"source_sha256": build["source_sha256"], "recipe_sha256": build["recipe_sha256"], "unexplained": []}


def compare(artifact: Path, expected: dict, archives: dict[str, Path], builds: dict) -> dict:
    """{subject_sha256, method, source_sha256, recipe_sha256, unexplained}, or {error}."""
    sha256 = digest(artifact.read_bytes())
    try:
        if expected["method"] == "rebuild":
            found = rebuilt(sha256, builds)
        elif expected["source_sha256"] not in archives:
            return {"error": "the source archive is not there"}
        else:
            found = files_equal(artifact, archives[expected["source_sha256"]], expected)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile, tarfile.TarError) as exc:
        return {"error": f"not readable ({type(exc).__name__})"}
    return found if "error" in found else {"subject_sha256": sha256, "method": expected["method"]} | found
