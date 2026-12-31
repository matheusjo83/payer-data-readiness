"""Is a directory that Synthea has just written complete? (item 13.2)

    python3 scripts/check_synthea_output.py DIR [--population N --seed N --clinician-seed N --reference-date D --end-date D]

generate_synthea.sh asks before the directory takes the dataset's name: Synthea can end with exit code
0 after an error in one of its threads. It compares what Synthea says it did (metadata/*.json and
fhir/parameters.json) with the files. Read-only, standard library only; it says nothing about the
content of the records."""

import argparse
import json
import sys
from pathlib import Path

# Written once per run, not listed in parameters.json; the patients' resources point to them.
PROVIDERS = ("Location", "Organization", "Practitioner", "PractitionerRole")


def read(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def count_records(path: Path) -> tuple[int, str | None]:
    """(lines, what is wrong with the file). Only the ends are parsed: that is where a cut shows."""
    lines, first, last = 0, b"", b""
    with path.open("rb") as f:
        for line in f:
            lines += 1
            first = first or line
            last = line
    kind = path.name.split(".")[0]
    if not lines:
        return 0, f"{path.name} is empty"
    if not last.endswith(b"\n"):
        return lines, f"{path.name} does not end with a complete line"
    for line in (first, last):
        try:
            if json.loads(line)["resourceType"] != kind:
                return lines, f"{path.name} has a resource of another type"
        except (ValueError, KeyError, TypeError):
            return lines, f"{path.name} has a line that is not a resource"
    return lines, None


def problems(directory: Path, population: int | None = None, expected: dict | None = None) -> tuple[list[str], dict]:
    """What is missing or does not agree, and the records by resource type."""
    found, counts = [], {}
    for path in sorted((directory / "fhir").glob("*.ndjson")):
        lines, problem = count_records(path)
        kind = path.name.split(".")[0]
        counts[kind] = counts.get(kind, 0) + lines
        if problem:
            found.append(problem)
    if not counts:
        return ["Synthea ended without writing any NDJSON file"], counts
    parameters = read(directory / "fhir/parameters.json")
    try:
        listed = {part["valueString"] for p in parameters["parameter"] if p["name"] == "input"
                  for part in p["part"] if part["name"] == "type"}
    except (KeyError, TypeError):
        listed = set()
    if not listed:
        found.append("fhir/parameters.json is missing or lists no resource type")
    found += [f"no {kind} file" for kind in sorted((listed | set(PROVIDERS) | {"Patient"}) - set(counts))]
    records = [read(p) for p in sorted((directory / "metadata").glob("*.json"))]
    if len(records) != 1 or not isinstance(records[0], dict):
        return found + [f"{len(records)} files in metadata/, one readable file expected"], counts
    run = records[0]
    if run.get("patientCount") != counts.get("Patient"):
        found.append(f"Synthea generated {run.get('patientCount')} patients, the file has {counts.get('Patient')}")
    # The population is of living patients; the ones who died in the simulation come on top.
    if population is not None and counts.get("Patient", 0) < population:
        found.append(f"{counts.get('Patient', 0)} patients, at least {population} asked for")
    found += [f"Synthea ran with {key} {run.get(key)}, not {value}" for key, value in (expected or {}).items()
              if str(run.get(key)) != str(value)]
    return found, counts


def main() -> int:
    ap = argparse.ArgumentParser(description="Check that the output of a Synthea run is complete.")
    ap.add_argument("directory", type=Path)
    ap.add_argument("--population", type=int)
    ap.add_argument("--seed", dest="seed")
    ap.add_argument("--clinician-seed", dest="clinicianSeed")
    ap.add_argument("--reference-date", dest="referenceTime")
    ap.add_argument("--end-date", dest="endTime")
    args = ap.parse_args()
    expected = {k: v for k in ("seed", "clinicianSeed", "referenceTime", "endTime") if (v := getattr(args, k)) is not None}
    found, counts = problems(args.directory, args.population, expected)
    for problem in found:
        print(f"Not complete: {problem}", file=sys.stderr)
    if not found:
        print(f"Complete: {sum(counts.values())} records of {len(counts)} resource types")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
