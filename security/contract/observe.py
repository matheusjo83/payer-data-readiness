"""What the bytes of an artifact say it has inside, read without asking the inventory (ADR 0013).

    python security/contract/observe.py ARTIFACTS OUTPUT    write one observation for each file of ARTIFACTS, by digest

An inventory is written by somebody, with the lists that they had. This reads the file itself, and policy.py compares the two:

  names   what names itself: the metadata of Python packages, embedded SBOMs, lists of vendored packages, Java's pom.properties,
          the installed packages of an image, JavaScript files and banners with a version, paths of Rust's libraries, and, in machine
          code, texts that only one library leaves (marks.json)
  files   what has to be looked at by other means: machine code, Java, JavaScript, archives, directories of vendored code or data. Each
          has to be explained in the content record, with the components it has or the reason why it has none

It finds what it knows how to read. Nothing here shows that a file has nothing else: a library without a mark, linked into another,
goes unseen if nobody names it. So machine code is never explained by silence: somebody has to say what is in each file.

Only Python's own library. Nothing that is read runs."""

import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARKS, FOLDERS = (json.loads((HERE / "marks.json").read_text())[k] for k in ("marks", "folders"))
MOST, DEPTH = 6 * 2**30, 3       # bytes read of one artifact, and archives inside archives
NATIVE = (b"\x7fELF", b"MZ", b"!<arch>\n", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
VENDORED = re.compile(r"(?:^|.*/)(?:_?vendor(?:ed)?|third_party|_?extern(?:al)?" + "".join(f"|{re.escape(f)}" for f in FOLDERS) + ")(?=/)")
RUST = re.compile(rb"[/\\]([A-Za-z][A-Za-z0-9_]*(?:-[A-Za-z][A-Za-z0-9_]*)*)-(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?)[/\\]src[/\\]")
BANNER = re.compile(r"/\*!?[\s*]*(?:@license\s+)?@?([A-Za-z][\w./-]*?)(?:\.js|JS)?\s+[vV]?(\d+\.\d+\.\d+[\w.-]*)")
AT_VERSION = re.compile(r"(?:^|/)(@?[A-Za-z][\w.-]*)@(\d[\w.-]*?)(?:\.min)?(?:\.m?js)?$")


class Unreadable(Exception):
    """Nothing can be said about what the artifact has."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normal(name: str) -> str:
    return re.sub(r"[-_. ]+", "-", name.lower()).strip("-")


def members(data: bytes) -> Iterator[tuple[str, bytes]] | None:
    """The files of an archive, or None if it is not one."""
    if zipfile.is_zipfile(io.BytesIO(data)):
        def zipped():
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for i in z.infolist():
                    if not i.is_dir():
                        yield i.filename, z.read(i)
        return zipped()
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data))
    except tarfile.TarError:
        return None

    def tarred():
        with archive:
            for m in archive:
                if m.isfile():
                    yield m.name.removeprefix("./"), archive.extractfile(m).read()
    return tarred()


def kind(path: str, data: bytes) -> str | None:
    """Why a file has to be explained, if it has to."""
    name = path.lower()
    if name.endswith((".jar", ".class", ".war")):
        return "java"
    if data.startswith(NATIVE) or name.endswith((".wasm", ".pyd", ".dll")) or data.startswith(b"\0asm"):
        return "native"
    if name.endswith((".js", ".mjs", ".cjs")) or AT_VERSION.search(path) or (name.endswith((".html", ".htm")) and b"<script" in data.lower()):
        return "web"
    if name.endswith((".zip", ".whl", ".egg", ".tar", ".tgz", ".gz", ".xz", ".bz2", ".zst", ".7z")):
        return "archive"
    return None


def field(text: str, name: str, mark: str = ": ") -> str | None:
    found = re.search(rf"^{re.escape(name + mark)}\s*(\S.*?)\s*$", text, re.M)
    return found[1] if found else None


def names_in(path: str, data: bytes, what: str | None) -> Iterator[tuple[str, str | None]]:
    def text() -> str:
        return data.decode(errors="replace")
    last = path.rsplit("/", 1)[-1]
    if path.endswith((".dist-info/METADATA", ".egg-info/PKG-INFO")):
        head = text().split("\n\n", 1)[0]
        if not field(head, "Name"):
            raise Unreadable(f"{path}: metadata without a name")
        yield field(head, "Name"), field(head, "Version")
    elif ".dist-info/sboms/" in path and last.endswith(".json"):
        try:
            for c in json.loads(data).get("components", []):
                yield c["name"], c.get("version")
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise Unreadable(f"{path}: an embedded SBOM that was not understood") from e
    elif last == "vendor.txt":
        yield from re.findall(r"^\s*([A-Za-z0-9][\w.-]*)==([^\s#;]+)", text(), re.M)
    elif last == "pom.properties":
        yield field(text(), "artifactId", "=") or path, field(text(), "version", "=")
    elif path.endswith("apk/db/installed"):
        for p in text().split("\n\n"):
            if name := field(p, "P", ":"):
                yield name, field(p, "V", ":")
    elif last == "package.json" and "/" in path:
        try:
            said = json.loads(data)
        except ValueError:
            said = None
        if isinstance(said, dict) and isinstance(said.get("name"), str) and isinstance(said.get("version"), str):
            yield said["name"], said["version"]
    if named := AT_VERSION.search(path):
        yield named[1], named[2]
    if what == "web":
        yield from BANNER.findall(text())
    if what == "native":
        for name, version in set(RUST.findall(data)):
            yield name.decode(), version.decode()
        for name, mark in MARKS.items():
            if mark["text"].encode("latin-1") in data:
                found = {v.decode() for v in re.findall(mark["version"].encode("latin-1"), data)} if "version" in mark else set()
                yield from ((name, v) for v in found or (() if mark.get("only_with_version") else {None}))


def read(path: Path, others: dict[str, Path] | None = None) -> dict:
    """The observation of one artifact. `others`: files by digest, for an image, whose manifest only names its layers."""
    data, names, files, vendored, total = path.read_bytes(), set(), {}, {}, 0

    def look(place: str, content: bytes, depth: int) -> None:
        nonlocal total
        total += len(content)
        if total > MOST or depth > DEPTH:
            raise Unreadable("too large, or too many archives inside one another")
        what = kind(place.rsplit("!", 1)[-1], content)
        if what and depth == 0:
            files[place] = (what, digest(content))
        if depth == 0 and (folder := VENDORED.match(place)):
            vendored.setdefault(folder[0], []).append(f"{place} {digest(content)}")
        for name, version in names_in(place.rsplit("!", 1)[-1], content, what):
            names.add((name, version, place))
        if what in ("java", "archive"):
            inside = members(content)
            if inside is None and content[:2] == b"\x1f\x8b":
                inside = iter([(place.rsplit("/", 1)[-1].removesuffix(".gz"), gzip.decompress(content))])
            for name, part in inside or ():
                look(f"{place}!{name}", part, depth + 1)

    try:
        inside = members(data)
        if inside is None and data.lstrip()[:1] == b"{":
            layers = json.loads(data).get("layers")
            if not layers:
                raise Unreadable("neither an archive nor the manifest of an image")

            def each():
                for layer in layers:
                    found = (others or {}).get(layer["digest"].removeprefix("sha256:"))
                    part = members(found.read_bytes()) if found else None
                    if part is None:
                        raise Unreadable(f"the layer {layer['digest'][:19]} was not given")
                    yield from part
            inside = each()
        if inside is None:
            inside = iter([(path.name, data)])
        for name, content in inside:
            look(name, content, 0)
    except (OSError, EOFError, zipfile.BadZipFile, tarfile.TarError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as e:
        raise Unreadable(f"{type(e).__name__}") from e
    for folder, listed in vendored.items():
        files[folder + "/"] = ("vendored", digest("\n".join(sorted(listed)).encode()))
    if not total:
        raise Unreadable("nothing inside")
    return {"subject_sha256": digest(data), "names": [{"name": n, "version": v, "where": w} for n, v, w in sorted(names, key=lambda x: (x[0], x[1] or "", x[2]))],
            "files": [{"path": p, "kind": k, "sha256": d} for p, (k, d) in sorted(files.items())]}


def read_all(files: dict[str, Path], wanted: set[str]) -> dict[str, dict]:
    out = {}
    for sha256 in sorted(wanted & files.keys()):
        try:
            out[sha256] = read(files[sha256], files)
        except Unreadable as e:
            out[sha256] = {"error": str(e)}
    return out


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    files = {digest(p.read_bytes()): p for p in sorted(Path(sys.argv[1]).iterdir()) if p.is_file()}
    out = read_all(files, set(files))
    Path(sys.argv[2]).write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    for sha256, seen in out.items():
        print(files[sha256].name, seen.get("error") or f"{len(seen['names'])} names, {len(seen['files'])} files to explain")
    return 0


if __name__ == "__main__":
    sys.exit(main())
