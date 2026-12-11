"""Verify the reference inventory against snapshots from the pinned FHIR packages."""
import argparse
import hashlib
import json
from pathlib import Path

from reference_integrity import CONTRACT, CONTRACT_DIGEST, REPORT_DIR
from validate import CARIN_PACKAGE, PDEX_PACKAGE

CORE = "http://hl7.org/fhir/StructureDefinition/"
ATR = "http://hl7.org/fhir/us/davinci-atr/StructureDefinition/"
US_CORE_PACKAGE = "hl7.fhir.us.core#7.0.0"
HREX_PACKAGE = "hl7.fhir.us.davinci-hrex#1.1.0"


def read_profiles(cache):
    definitions = {}
    packages = {}
    pinned = [*CONTRACT["packages"].values(), US_CORE_PACKAGE, HREX_PACKAGE]
    for package in pinned:
        directory = cache / package / "package"
        metadata = json.loads((directory / "package.json").read_text())
        if f"{metadata['name']}#{metadata['version']}" != package:
            raise ValueError(f"Package metadata differs from pin: {package}")
        packages[package] = metadata
        for path in sorted(directory.glob("StructureDefinition-*.json")):
            contents = path.read_bytes()
            definition = json.loads(contents)
            definitions[definition["url"]] = (package, definition, hashlib.sha256(contents).hexdigest())
    pdex = packages[PDEX_PACKAGE]["dependencies"]
    for package in (CONTRACT["packages"]["atr"], US_CORE_PACKAGE, HREX_PACKAGE):
        name, version = package.split("#")
        if pdex.get(name) != version:
            raise ValueError(f"{PDEX_PACKAGE} does not pin {package}")
    return definitions


def reference_elements(definition, path):
    return [
        node for node in definition["snapshot"]["element"]
        if node["path"] == path and node.get("max") != "0"
        and any(kind["code"] == "Reference" for kind in node.get("type", []))
    ]


def check_path(definitions, definition, path, target):
    source_path, _, extension = path.partition("@")
    element = source_path.removeprefix("$").removesuffix(".identifier").removesuffix(".reference")
    if source_path.endswith(".reference.identifier"):
        element += ".reference"
    element = element.replace("[*]", "").replace(".valueReference", ".value[x]")
    element = definition["type"] + element
    if extension:
        extension_url = ATR + extension
        if not any(
            extension_url in kind.get("profile", [])
            for node in definition["snapshot"]["element"]
            if node["path"] == "Group.member.extension" and node.get("max") != "0"
            for kind in node.get("type", [])
        ):
            raise ValueError(f"{extension_url} is not allowed on {definition['url']} at Group.member.extension")
        _, extension_definition, _ = definitions[extension_url]
        elements = reference_elements(extension_definition, "Extension.value[x]")
    else:
        elements = reference_elements(definition, element)
    if not elements:
        raise ValueError(f"{definition['url']} does not allow Reference at {element}")
    allowed = sorted({
        url for node in elements for kind in node["type"] if kind["code"] == "Reference"
        for url in kind.get("targetProfile", [])
    })
    # R4 Reference and unconstrained Resource targets permit any resource type.
    allowed_types = set()
    for url in allowed:
        canonical, _, version = url.partition("|")
        if canonical in definitions:
            _, target_definition, _ = definitions[canonical]
            if not version or version == target_definition["version"]:
                allowed_types.add(target_definition["type"])
    unrestricted = any(kind["code"] == "Reference" and not kind.get("targetProfile")
                       for node in elements for kind in node["type"])
    if target != "identifier" and not unrestricted and target not in allowed_types and "Resource" not in allowed_types:
        raise ValueError(f"{definition['url']} {element} does not allow {target}: {allowed}")
    return {"path": path, "contract_target": target, "snapshot_element": element, "target_profiles": allowed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".fhir/packages")
    parser.add_argument("--output", type=Path, default=REPORT_DIR / "fhir_reference_profiles.json")
    args = parser.parse_args()
    if (CONTRACT["packages"]["carin"], CONTRACT["packages"]["pdex"]) != (CARIN_PACKAGE, PDEX_PACKAGE):
        raise ValueError("Reference contract packages differ from the HL7 validator package pins")
    definitions = read_profiles(args.cache)
    checks = []
    for server, models in CONTRACT["servers"].items():
        scoped_models = models + [("search_parameters", "SearchParameter", [], [])]
        for model, resource_type, profiles, paths in scoped_models:
            for declaration in profiles or [CORE + resource_type]:
                canonical, _, version = declaration.partition("|")
                package, definition, digest = definitions[canonical]
                if definition["type"] != resource_type or (version and version != definition["version"]):
                    raise ValueError(f"{model}: {declaration} has unexpected type or version")
                checks.append({
                    "server": server, "model": model, "profile": declaration,
                    "package": package, "profile_version": definition["version"], "sha256": digest,
                    "paths": [check_path(definitions, definition, path, target) for path, target, _ in paths],
                })
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"contract_sha256": CONTRACT_DIGEST, "checks": checks}, indent=2) + "\n")
    print(f"{len(checks)} destination/model/profile combinations verified against cached snapshots")


if __name__ == "__main__":
    main()
