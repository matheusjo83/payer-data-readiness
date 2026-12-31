"""The digest of an image's content: of everything that matters for security, and of nothing that changes with the hour of its build.

    python scripts/image_content.py IMAGE...             print it for each
    python scripts/image_content.py --check ROLE...      compare the images of local_sandbox/expected.json, by role, with it

Of each path: kind, mode with setuid, setgid and sticky, owner and group, target of the link, extended attributes and SHA-256 of the
content. Of the image: what it runs as, and its architecture. Left out: times, the division in layers, the history.
Python's own library only."""

import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

EXPECTED = Path(__file__).resolve().parents[1] / "local_sandbox/expected.json"
RUNS_AS = ("User", "Env", "Entrypoint", "Cmd", "WorkingDir", "Volumes", "ExposedPorts", "StopSignal")


def content(saved: bytes) -> str:
    """The digest, from what `docker save` gives. Anything not understood is an error, and not another digest."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(saved)) as image:
        manifest = json.load(image.extractfile("manifest.json"))
        if len(manifest) != 1:
            raise ValueError("more than one image")
        config = json.load(image.extractfile(manifest[0]["Config"]))
        for layer in manifest[0]["Layers"]:
            with tarfile.open(fileobj=io.BytesIO(image.extractfile(layer).read())) as entries:
                for e in entries:
                    name = e.name.removeprefix("./").rstrip("/")
                    folder, _, base = name.rpartition("/")
                    if base == ".wh..wh..opq":
                        raise ValueError(f"{name}: a layer that hides a whole directory is not read here")
                    if base.startswith(".wh."):
                        gone = f"{folder}/{base[4:]}".lstrip("/")
                        files = {k: v for k, v in files.items() if k != gone and not k.startswith(gone + "/")}
                        continue
                    files[name] = [e.type.decode(), oct(e.mode), e.uid, e.gid, e.linkname,
                                   hashlib.sha256(entries.extractfile(e).read()).hexdigest() if e.isfile() else None,
                                   sorted((k, v) for k, v in e.pax_headers.items() if "xattr" in k or "acl" in k.lower())]
    runs = {k: config["config"].get(k) for k in RUNS_AS} | {"architecture": config["architecture"], "os": config["os"]}
    return hashlib.sha256(json.dumps([sorted(files.items()), runs], sort_keys=True).encode()).hexdigest()


def of(image: str) -> str:
    return content(subprocess.run(["docker", "save", image], check=True, capture_output=True).stdout)


def main() -> int:
    if sys.argv[1:2] != ["--check"]:
        for image in sys.argv[1:]:
            print(of(image), image)
        return 0
    expected, bad = json.loads(EXPECTED.read_text())["images"], 0
    for role in sys.argv[2:]:
        found = of(expected[role]["tag"])
        bad += (wrong := found != expected[role]["content_sha256"])
        print(f"{role}: {found} {'IS NOT ' + expected[role]['content_sha256'] if wrong else 'as expected'}")
    return 1 if bad or not sys.argv[2:] else 0


if __name__ == "__main__":
    sys.exit(main())
