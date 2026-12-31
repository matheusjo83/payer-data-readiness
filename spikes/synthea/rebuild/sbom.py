"""The CycloneDX SBOM of the rebuilt Synthea, from what the build resolved and not from what a tool finds
in the JAR: Gradle's lock file gives the versions, its verification file the digests, the POMs the licences.

    python sbom.py SOURCE_DIR JAR GRADLE_HOME [RESOURCES_MANIFEST] > synthea-rebuild.cdx.json

The same inputs give the same bytes. Two libraries come as files and not as dependencies: SBSCL, in the
source tree, and what the source itself is."""

import hashlib
import json
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

COMMIT = "0185c09ea9d10a822c6f5f3ef9bdcbcbe960c813"


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def tag(node) -> str:
    return node.tag.rpartition("}")[2]


def pom(home: Path, group: str, name: str, version: str):
    path = next((home / "caches/modules-2/files-2.1" / group / name / version).glob("*/*.pom"), None)
    return ET.parse(path).getroot() if path else None


def licences(home: Path, group: str, name: str, version: str) -> list[str]:
    """Those of the POM, or of the nearest parent that states one."""
    for _ in range(6):
        root = pom(home, group, name, version)
        if root is None:
            return []
        parent = None
        for child in root:
            if tag(child) == "licenses":
                found = [" ".join(t.text.split()) for lic in child for t in lic if tag(t) == "name" and t.text]
                if found:
                    return sorted(set(found))
            if tag(child) == "parent":
                parent = {tag(t): (t.text or "").strip() for t in child}
        if not parent:
            return []
        group, name, version = parent["groupId"], parent["artifactId"], parent["version"]
    return []


def main() -> int:
    source, jar, home = map(Path, sys.argv[1:4])
    ns = {"v": "https://schema.gradle.org/dependency-verification"}
    digests = {}
    for c in ET.parse(source / "gradle/verification-metadata.xml").getroot().iterfind(".//v:component", ns):
        for a in c.iterfind("v:artifact", ns):
            if a.get("name").endswith(".jar"):
                digests.setdefault((c.get("group"), c.get("name"), c.get("version")), []).append(a.find("v:sha256", ns).get("value"))
    # The dependencies stated in the build file; the others come with them.
    direct = set(re.findall(r"^  implementation (?:platform\()?['\"]([^:'\"]+:[^:'\"]+)", (source / "build.gradle").read_text(), re.M))
    components = []
    for line in (source / "gradle.lockfile").read_text().splitlines():
        what, _, configurations = line.partition("=")
        if line.startswith("#") or "runtimeClasspath" not in configurations.split(","):
            continue
        group, name, version = what.split(":")
        # A module without a JAR (a BOM, or one that points to its variant for the JVM) brings no code.
        if not (files := digests.get((group, name, version))):
            continue
        purl = f"pkg:maven/{group}/{name}@{version}"
        components.append({
            "type": "library", "bom-ref": purl, "group": group, "name": name, "version": version, "purl": purl,
            "hashes": [{"alg": "SHA-256", "content": d} for d in sorted(files)],
            "licenses": [{"license": {"name": n}} for n in licences(home, group, name, version)],
            "properties": [{"name": "pdr:dependency", "value": "direct" if f"{group}:{name}" in direct else "transitive"}]})
    sbscl = source / "lib/sbscl/SimulationCoreLibrary_v1.5_slim.jar"
    components.append({"type": "library", "bom-ref": "sbscl", "name": "SimulationCoreLibrary", "version": "1.5",
                       "hashes": [{"alg": "SHA-256", "content": sha256(sbscl)}],
                       "licenses": [{"license": {"name": "GNU LESSER GENERAL PUBLIC LICENSE Version 3"}}],
                       "properties": [{"name": "pdr:dependency", "value": "file in the source tree"}]})
    revision = 1
    if len(sys.argv) > 4:   # the second rebuild: resources of the official JAR, as one component
        revision, given = 2, json.loads(Path(sys.argv[4]).read_text())
        inside = zipfile.ZipFile(jar)
        for f in given["files"]:
            if hashlib.sha256(inside.read(f["name"])).hexdigest() != f["sha256"]:
                raise SystemExit(f"{f['name']} in the JAR is another file")
        components.append({"type": "data", "bom-ref": "official-resources", "name": "simulation resources of the official Synthea JAR",
                           "version": "4.0.0", "hashes": [{"alg": "SHA-256", "content": given["set_sha256"]}],
                           "properties": [{"name": "pdr:files", "value": str(given["count"])},
                                          {"name": "pdr:origin", "value": f"JAR {given['origin']['sha256']}; in no public commit"},
                                          {"name": "pdr:licence", "value": "not settled; not for distribution"}]})
    main_ = {"type": "application", "bom-ref": "synthea", "name": "synthea", "version": f"4.0.0-pdr-rebuild.{revision}",
             "description": "Unofficial rebuild of Synthea v4.0.0 with updated libraries",
             "hashes": [{"alg": "SHA-256", "content": sha256(jar)}], "licenses": [{"license": {"id": "Apache-2.0"}}],
             "externalReferences": [{"type": "vcs", "url": f"https://github.com/synthetichealth/synthea/tree/{COMMIT}"}]}
    json.dump({"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1, "metadata": {"component": main_},
               "components": sorted(components, key=lambda c: c["bom-ref"])}, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
