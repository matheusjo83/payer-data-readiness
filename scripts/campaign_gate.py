"""Whether the scale campaign of this content exists (item 13.4). The CI's job `campaign` runs it.

    python scripts/campaign_gate.py            looks for the campaign on GitHub (GITHUB_TOKEN)
    python scripts/campaign_gate.py DIR SHA    checks an evidence package already here, of a run on commit SHA

The benchmark at 1x, 10x and 30x takes hours, so it is run by hand, once, on the commit that is the candidate.
Its evidence counts for another commit only if every file that changed between them is on the CI's short
list of files the pipeline does not read (ci_jobs.is_light): the campaign is not repeated for prose, and
any other change asks for a new one. What it must be:

    a run of scale.yml of this repository, started by hand, in which every job succeeded
    whole: SHA256SUMS and the manifest of each package hold (scripts/evidence.py)
    the three factors, once each, of that run and commit, without local changes or another ref's pipeline
    the standard configuration: seeds, names, volumes and change batch
    the packages of requirements.lock, and the canonical Synthea files (scripts/synthea_dataset.json)
    every step isolated: without network, Docker or credentials (scale_benchmark.py --isolated)
    one dataset and one set of dbt rules, those of this commit, all of it recorded by the run itself

Anything missing, unreadable or unknown is a failure, and says what. There is no option to pass without it."""

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_jobs  # noqa: E402
import evidence  # noqa: E402

WORKFLOW = "scale.yml"
FACTORS = {1, 10, 30}
SEEDS = {"seeds.legacy": 42, "seeds.pbm": 42, "seeds.change_batch": 42}
BASE = {"members": 5000, "claims": 25000, "prior-auths": 3000, "providers": 300}
# Facts a campaign cannot do without: a value, written down by the run while it ran.
RECORDED = ["git.commit", "git.pipeline_commit", "git.dirty", "run.event", "run.ci_run_id", "parameters.factor", "parameters.volumes",
            "parameters.names", "versions.packages", "versions.containers", "versions.synthea", "parameters.synthea",
            "dataset.synthea_ndjson", "dataset.legacy_tables", "dataset.pbm_files", "dataset.terminology", "dataset.fingerprint",
            "rules_version", "limits.isolation", *SEEDS]


def locked(path: Path | None = None) -> dict[str, str]:
    text = (path or ROOT / "requirements.lock").read_text()
    return {name: version for name, version in re.findall(r"^([a-z0-9-]+)==(\S+) --hash=sha256:[0-9a-f]{64}$", text, re.M)}


def package_problems(manifest: dict, commit: str, run_id: int | None, rules: str) -> list[str]:
    """What is wrong with one factor's package, but for its files."""
    facts, problems = manifest.get("facts", {}), []
    for name in RECORDED:
        f = facts.get(name) or {}
        if f.get("provenance") != "recorded" or f.get("value") in (None, "", {}, []):
            problems.append(f"{name} was not recorded by the run")
    if problems:
        return problems

    def want(name, expected, shown=None):
        if facts[name]["value"] != expected:
            problems.append(f"{name} is not {shown or expected}")
    want("git.commit", commit, "the run's commit")
    want("git.pipeline_commit", commit, "the run's commit: another ref's pipeline")
    want("git.dirty", False)
    want("limits.isolation", "isolated")
    want("run.event", "workflow_dispatch")
    if run_id is not None:
        want("run.ci_run_id", run_id)
    want("parameters.names", "original")
    for name, seed in SEEDS.items():
        want(name, seed)
    factor = facts["parameters.factor"]["value"]
    want("parameters.volumes", {k: v * factor for k, v in BASE.items()} if isinstance(factor, int) else None, "the base volumes times the factor")
    want("rules_version", rules, "that of this commit's dbt project")
    versions = locked()
    for name, version in facts["versions.packages"]["value"].items():
        if version is not None and versions.get(name.lower()) != version:
            problems.append(f"{name} {version} is not the version of requirements.lock")
    for name in ("duckdb", "dbt-core", "dbt-duckdb", "splink", "pyarrow"):
        if not facts["versions.packages"]["value"].get(name):
            problems.append(f"the version of {name} is not known")
    dataset = json.loads(ci_jobs.DATASET.read_text())
    want("versions.synthea", dataset["settings"]["version"])
    want("parameters.synthea", {k: v for k, v in dataset["settings"].items() if k != "version"}, "the canonical settings")
    files = {n: (f.get("lines"), f.get("sorted_lines_sha256")) for n, f in facts["dataset.synthea_ndjson"]["value"].items()}
    if files != {n: (f["lines"], f["sorted_lines_sha256"]) for n, f in dataset["files"].items()}:
        problems.append("dataset.synthea_ndjson is not the canonical data")
    return problems


def problems_of(directory: Path, commit: str, run_id: int | None = None, rules: str | None = None) -> list[str]:
    """What is wrong with a campaign's evidence, for a run on COMMIT."""
    problems = evidence.verify(directory)
    if problems:
        return problems
    if json.loads((directory / evidence.MANIFEST).read_text()).get("problems_found"):
        return ["the campaign found problems in its own packages"]
    rules = rules or evidence.rules_version()
    manifests = {p: json.loads((p / evidence.MANIFEST).read_text()) for p in evidence.scale_packages(directory)}
    factors = sorted(str(evidence.value(m, "parameters.factor")) for m in manifests.values())
    if factors != sorted(str(f) for f in FACTORS):
        return [f"the factors are {', '.join(factors) or 'none'}, not 1, 10 and 30 once each"]
    for path, manifest in manifests.items():
        problems += [f"{path.name}: {p}" for p in package_problems(manifest, commit, run_id, rules)]
    # The terminology releases are the one input that changes by the week: the same in the three.
    if len({json.dumps(evidence.value(m, "dataset.terminology"), sort_keys=True) for m in manifests.values()}) != 1:
        problems.append("the factors did not use the same code system releases")
    return problems


def heavy_changes(commit: str, root: Path = ROOT) -> list[str] | None:
    """The files that differ between COMMIT and this one and that the pipeline may read. None if git cannot say."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None
    if git("cat-file", "-e", f"{commit}^{{commit}}").returncode and git("fetch", "--quiet", "--depth", "1", "origin", commit).returncode:
        return None
    done = git("diff", "--name-only", "--no-renames", "-z", commit, "HEAD")
    return None if done.returncode else [p for p in done.stdout.split("\0") if p and not ci_jobs.is_light(p)]


class GitHub:
    def __init__(self):
        self.base = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{os.environ['GITHUB_REPOSITORY']}"

    def get(self, path: str) -> bytes:
        request = urllib.request.Request(f"{self.base}/{path}", headers={"Accept": "application/vnd.github+json"})
        # Not sent on to the storage an artifact is redirected to.
        request.add_unredirected_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()

    def runs(self) -> list[dict]:
        return json.loads(self.get(f"actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&status=success&per_page=50"))["workflow_runs"]

    def evidence(self, run_id: int, target: Path) -> str | None:
        """Put the run's evidence in TARGET; or why not."""
        found = [a for a in json.loads(self.get(f"actions/runs/{run_id}/artifacts?per_page=100"))["artifacts"] if a["name"] == "scale-evidence"]
        if len(found) != 1 or found[0]["expired"]:
            return "its evidence is not there any more" if found else "it left no evidence"
        with zipfile.ZipFile(io.BytesIO(self.get(f"actions/artifacts/{found[0]['id']}/zip"))) as z:
            z.extractall(target)
        return None


def search(github, root: Path = ROOT) -> list[str]:
    """[] if some campaign counts for this commit; or why each one does not."""
    said = []
    for run in github.runs():
        # The API was asked for these; an answer with others is not relied on.
        if (run.get("event"), run.get("conclusion")) != ("workflow_dispatch", "success"):
            continue
        name = f"run {run['id']} on {run['head_sha'][:7]}"
        changed = heavy_changes(run["head_sha"], root)
        if changed is None:
            said.append(f"{name}: its commit cannot be compared")
        elif changed:
            said.append(f"{name}: {len(changed)} files of the pipeline changed since, such as {changed[0]}")
        else:
            with tempfile.TemporaryDirectory() as temp:
                why = github.evidence(run["id"], Path(temp))
                problems = [why] if why else problems_of(Path(temp), run["head_sha"], run["id"])
            if not problems:
                print(f"The campaign of {name} counts for this commit")
                return []
            said += [f"{name}: {p}" for p in problems]
    return said or ["no campaign was run by hand on this repository"]


def main() -> int:
    try:
        problems = problems_of(Path(sys.argv[1]), sys.argv[2]) if len(sys.argv) == 3 else search(GitHub())
    except Exception as e:  # noqa: BLE001 - whatever stops the check, there is no evidence
        problems = [f"the evidence could not be read ({type(e).__name__})"]
    if problems:
        print("No scale campaign for this content. Run the workflow `Scale benchmark` by hand on this commit.", file=sys.stderr)
        print("\n".join(problems[:20]), file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
