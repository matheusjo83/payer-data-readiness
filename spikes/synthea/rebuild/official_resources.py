"""Take from the official Synthea JAR the simulation resources that its public source does not have, for the
second rebuild (local use only: neither these files nor the JAR made with them are published).

    python -I official_resources.py OFFICIAL_JAR SOURCE_DIR OUTPUT

OUTPUT must be new, outside the repository. It gets files/ and manifest.json, with the digest, the type and the
references of each file. Only the expected set is taken: the JAR, the number of files and the digest of
the whole set are fixed here, and each file has to be a module of Synthea's format and nothing else."""

import hashlib
import json
import sys
import zipfile
from pathlib import Path

JAR = "ed43c20ad40ba5c3bc724503a5af032715fe3c491620b766148e7c2361e6ecc1"
COUNT = 294
SET = "ac84ea34ca6f4c26aa6e124835cfe817194d0bd8c6f549c47f8074ad8278ee94"   # SHA-256 of the lines "digest  name", sorted by name
KEYS = {"name", "remarks", "states", "gmf_version"}
STATES = {"Initial", "Terminal", "Simple", "Guard", "Delay", "SetAttribute", "Counter", "CallSubmodule", "ConditionOnset",
          "ConditionEnd", "Procedure", "Encounter", "EncounterEnd"}


class Refused(Exception):
    pass


def references(value, found: dict) -> dict:
    """What a module points to: other modules, tables, and the systems of its codes."""
    if isinstance(value, dict):
        for key, group in (("submodule", "modules"), ("lookup_table_name", "tables")):
            if key in value:
                found[group].add(value[key])
        if "code" in value and isinstance(value.get("system"), str):
            found["code_systems"].add(value["system"])
        for v in value.values():
            references(v, found)
    elif isinstance(value, list):
        for v in value:
            references(v, found)
    return found


def described(name: str, data: bytes) -> dict:
    if not name.startswith("modules/") or not name.endswith(".json") or ".." in name.split("/"):
        raise Refused(f"{name}: not a module")
    try:
        module = json.loads(data.decode("utf-8"))
    except ValueError as e:
        raise Refused(f"{name}: not JSON") from e
    if not isinstance(module, dict) or module.keys() != KEYS:
        raise Refused(f"{name}: not only the parts of a module")
    types = {s.get("type") for s in module["states"].values()}
    if not types <= STATES:
        raise Refused(f"{name}: states not reviewed: {sorted(types - STATES)}")
    found = references(module, {"modules": set(), "tables": set(), "code_systems": set()})
    return {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "type": "Synthea module (JSON)",
            "states": len(module["states"]), "state_types": sorted(types), "refers_to": {k: sorted(v) for k, v in found.items()}}


def set_digest(files: list[dict]) -> str:
    return hashlib.sha256("".join(f"{f['sha256']}  {f['name']}\n" for f in sorted(files, key=lambda f: f["name"])).encode()).hexdigest()


def take(jar: Path, source: Path, expected_jar: str = JAR, count: int = COUNT, expected_set: str = SET) -> tuple[list[dict], dict]:
    with jar.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected_jar:
            raise Refused("another JAR")
    public = source / "src/main/resources"
    with zipfile.ZipFile(jar) as z:
        names = [n for n in z.namelist() if n.startswith("modules/") and not n.endswith("/") and not (public / n).exists()]
        if len(names) != len(set(names)):
            raise Refused("a name twice")
        data = {n: z.read(n) for n in names}
        known = {n[8:-5] for n in z.namelist() if n.startswith("modules/") and n.endswith(".json")}
    files = [described(n, data[n]) for n in sorted(data)]
    if len(files) != count or set_digest(files) != expected_set:
        raise Refused(f"not the expected set: {len(files)} files, {set_digest(files)}")
    if missing := {m for f in files for m in f["refers_to"]["modules"]} - known:
        raise Refused(f"modules that do not exist: {sorted(missing)[:3]}")
    return files, data


def main() -> int:
    jar, source, output = map(Path, sys.argv[1:4])
    try:
        files, data = take(jar, source)
    except Refused as e:
        print(f"Not taken: {e}", file=sys.stderr)
        return 1
    output.mkdir()
    for name, content in data.items():
        path = output / "files" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (output / "manifest.json").write_text(json.dumps({
        "origin": {"file": "synthea-with-dependencies.jar of release v4.0.0", "sha256": JAR},
        "method": "read from the JAR with Python's zipfile, unchanged; those under modules/ that the public source does not have",
        "limits": ["In no commit of the public repository: who wrote them, and from what, was not shown.",
                   "Their terms are not stated in the files, and were not settled. They use licensed code systems.",
                   "For local comparison only. Not to be published or distributed."],
        "set_sha256": SET, "count": len(files), "files": files}, indent=1) + "\n")
    print(f"{len(files)} files, set {SET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
