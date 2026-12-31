"""Durable archive of the data quality history, on the orphan branch quality-history.

GitHub keeps a run's artifacts 90 days, and the history (scripts/quality_history.py)
is rebuilt from them. This script copies each finished run the history collects
(every CI run of main started by a push, every run of the scale benchmark) to the
branch, once, so that the history can be rebuilt without the artifacts:

    ci/<run id>/      run.json        the run as GitHub describes it, and every artifact
                                      of it (id, name, size, digest, expiry), archived or
                                      not and why
                      snapshot.json   the run's snapshot, as the collector builds it
                      <artifact>.zip  byte copies, checked against GitHub's SHA-256 digest
                      SHA256SUMS      the SHA-256 of every other file of the directory
    scale/<run id>/   the same, with snapshots.json (one record per scale factor)

The rules: a run's directory is added in one commit of its own and never changed;
the branch only ever receives commits that add files (`verify` checks it, and a
repository ruleset refuses force pushes and deleting the branch); only the Quality
history archive workflow (.github/workflows/quality-history.yml) writes to it.

    sweep     archive every finished run that is not on the branch yet, into the
              clone in data/quality_history/archive/ (or --dir), one commit per run;
              with --push, push it, rebasing on a concurrent writer's commits and
              trying again. Running it again archives nothing new and commits nothing.
    verify    check a clone: every directory's SHA256SUMS lists exactly its files,
              with their hashes; every archived zip matches the digest in run.json;
              every snapshot equals the one rebuilt from the archived zips; every
              commit adds the files of one run and changes or removes nothing.
    selftest  the rules above, on temporary repositories and a simulated GitHub.

The GitHub token comes from GITHUB_TOKEN or GH_TOKEN, or `gh auth token`; it is sent
to git as an HTTP header in the environment, never written to the clone's config.
"""

import argparse
import base64
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import quality_history as qh  # noqa: E402

BRANCH = "quality-history"
WORKFLOW = ".github/workflows/quality-history.yml"
ARCHIVE_DIR = qh.HISTORY / "archive"
KINDS = ("ci", "scale")
SUMS = "SHA256SUMS"
RUN_FILE = "run.json"
SNAPSHOT_FILE = {"ci": "snapshot.json", "scale": "snapshots.json"}
# What run.json keeps of the run: the fields the snapshot's metadata comes from
# (quality_history.run_meta) and the ones that identify it.
RUN_FIELDS = ["id", "name", "path", "head_sha", "head_branch", "event", "status", "conclusion",
              "run_attempt", "run_number", "created_at", "run_started_at", "updated_at", "html_url"]
ARTIFACT_FIELDS = ["id", "name", "size_in_bytes", "digest", "created_at", "expires_at"]
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
LISTED_AT = "Listed-at"

README = """# Data quality history archive

This branch keeps, for good, what the data quality history of
[payer-data-readiness](../../tree/main) is rebuilt from: each finished CI run of
`main` and each run of the scale benchmark, with its quality snapshot and a byte
copy of its artifacts, which GitHub deletes after 90 days.

- `ci/<run id>/` and `scale/<run id>/`: `run.json` (the run and its artifacts, as
  GitHub described them), `snapshot.json` or `snapshots.json`, the artifacts as
  `<name>.zip`, and `SHA256SUMS`.
- Written only by the Quality history archive workflow
  (`.github/workflows/quality-history.yml`, `scripts/quality_archive.py`), one
  commit per run. A run's directory is never changed once added; a repository
  ruleset refuses force pushes and deleting this branch.
- `python scripts/quality_archive.py verify` (or `make dq-archive-verify`), run
  from `main`, checks the hashes, the digests, the snapshots and that no commit
  changed or removed a file.

It shares no history with `main`. A plain `git clone` fetches it too (a few MB);
`git clone --single-branch` does not.
"""


class ArchiveError(Exception):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dumps(obj) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode()


# --- git ------------------------------------------------------------------------

def auth_env(tok: str | None, base: str = "https://github.com/") -> dict:
    """The environment for git: the token as an HTTP header for `base` (github.com), added
    to any configuration the environment already passes (GIT_CONFIG_COUNT). An
    empty value first resets the headers configured before it: actions/checkout
    leaves its own in the checkout's .git/config, and GitHub refuses a request
    with two Authorization headers."""
    env = dict(os.environ)
    if tok:
        n = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
        basic = base64.b64encode(f"x-access-token:{tok}".encode()).decode()
        key = f"http.{base}.extraheader"
        env[f"GIT_CONFIG_KEY_{n}"] = key
        env[f"GIT_CONFIG_VALUE_{n}"] = ""
        env[f"GIT_CONFIG_KEY_{n + 1}"] = key
        env[f"GIT_CONFIG_VALUE_{n + 1}"] = f"AUTHORIZATION: basic {basic}"
        env["GIT_CONFIG_COUNT"] = str(n + 2)
    return env


def git(cwd: Path, *args, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if check and r.returncode:
        raise ArchiveError(f"git {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()}")
    return r


def out(cwd: Path, *args, env: dict | None = None) -> str:
    return git(cwd, *args, env=env).stdout.strip()


def remote_url(repo: str) -> str:
    return os.environ.get("QUALITY_ARCHIVE_REMOTE") or f"https://github.com/{repo}.git"


def remote_has_branch(url: str, env: dict) -> bool:
    return bool(out(ROOT, "ls-remote", "--heads", url, f"refs/heads/{BRANCH}", env=env))


def open_clone(path: Path, url: str, env: dict, create: bool) -> bool:
    """Make `path` a clone of the branch, up to date with the remote. A clone that
    is already there is only fast-forwarded, so commits not pushed yet are never
    thrown away. Without the branch on the remote, `create` starts it (a README,
    no history shared with main); otherwise the answer is False."""
    if (path / ".git").is_dir():
        if remote_has_branch(url, env):
            git(path, "fetch", "-q", "origin", BRANCH, env=env)
            r = git(path, "merge", "-q", "--ff-only", "FETCH_HEAD", env=env, check=False)
            if r.returncode:
                raise ArchiveError(f"{path}: the clone has commits the remote branch does not have "
                                   "and cannot be fast-forwarded; push or remove them first")
        return True
    if path.exists() and any(path.iterdir()):
        raise ArchiveError(f"{path} exists and is not a clone of {BRANCH}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if remote_has_branch(url, env):
        git(path.parent, "clone", "-q", "--branch", BRANCH, "--single-branch", url, str(path), env=env)
        return True
    if not create:
        return False
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", BRANCH, env=env)
    git(path, "remote", "add", "origin", url, env=env)
    (path / "README.md").write_text(README)
    git(path, "add", "README.md", env=env)
    git(path, "commit", "-q", "-m", "Start the data quality history archive", env=env)
    return True


def push(path: Path, env: dict, attempts: int = 3) -> None:
    """Push the clone's commits. When another writer pushed first, rebase on its
    commits and try again: archives only add their own directories, so the rebase
    conflicts only if both archived the same run, and then only if the files differ
    (identical ones make the commit empty, and the rebase drops it)."""
    for _ in range(attempts):
        if git(path, "push", "-q", "origin", f"HEAD:refs/heads/{BRANCH}", env=env, check=False).returncode == 0:
            return
        git(path, "fetch", "-q", "origin", BRANCH, env=env)
        if git(path, "rebase", "-q", "FETCH_HEAD", env=env, check=False).returncode:
            git(path, "rebase", "--abort", env=env, check=False)
            raise ArchiveError("another writer archived the same run with different files; nothing pushed")
        problems = verify(path)
        if problems:
            raise ArchiveError("after rebasing on the remote branch: " + "; ".join(problems[:5]))
    raise ArchiveError(f"push refused {attempts} times")


# --- Archiving ------------------------------------------------------------------

def run_artifacts(gh, run_id: int) -> list[dict]:
    """Every artifact of a run, the expired ones too."""
    found, page = [], 1
    while True:
        batch = gh.json(f"actions/runs/{run_id}/artifacts?per_page=100&page={page}")["artifacts"]
        found += batch
        if len(batch) < 100:
            return found
        page += 1


def run_files(gh, kind: str, run: dict) -> dict[str, bytes]:
    """The files of a run's directory, apart from SHA256SUMS."""
    entries, zips = [], {}
    for a in sorted(run_artifacts(gh, run["id"]), key=lambda a: a["name"]):
        name = a["name"]
        if not SAFE_NAME.fullmatch(name) or name in zips:
            raise ArchiveError(f"run {run['id']}: artifact name {name!r} cannot be a file name")
        entry = {k: a.get(k) for k in ARTIFACT_FIELDS}
        if a.get("expired"):
            entry.update(archived=False, reason="expired before it was archived")
        else:
            data = gh.download(a["id"])
            if a.get("digest") and a["digest"] != f"sha256:{sha256(data)}":
                raise ArchiveError(f"run {run['id']}: artifact {name} does not match GitHub's digest")
            zips[name] = data
            entry.update(archived=True, file=f"{name}.zip")
        entries.append(entry)

    snapshot = qh.ci_record_from(run, zips) if kind == "ci" else qh.scale_records_from(run, zips)
    files = {f"{n}.zip": data for n, data in zips.items()}
    if snapshot:
        files[SNAPSHOT_FILE[kind]] = dumps(snapshot)
    files[RUN_FILE] = dumps({"kind": kind, "run": {k: run.get(k) for k in RUN_FIELDS},
                             "artifacts": entries, "snapshot": SNAPSHOT_FILE[kind] if snapshot else None})
    return files


def add_run(path: Path, kind: str, run: dict, files: dict[str, bytes], listed_at: str, env: dict) -> None:
    """Write a run's directory and commit it; refused if the directory exists."""
    rel = f"{kind}/{run['id']}"
    d = path / rel
    if d.exists():
        raise ArchiveError(f"{rel} is already archived: an archived run is never changed")
    d.mkdir(parents=True)
    for name, data in files.items():
        (d / name).write_bytes(data)
    (d / SUMS).write_text("".join(f"{sha256(data)}  {name}\n" for name, data in sorted(files.items())))
    problems = verify_dir(d, kind)
    if problems:
        shutil.rmtree(d)
        raise ArchiveError(f"{rel}: " + "; ".join(problems))
    git(path, "add", "--", rel, env=env)
    message = (f"Archive {kind} run {run['id']} ({str(run.get('head_sha'))[:7]}, {run.get('conclusion')})\n\n"
               f"{LISTED_AT}: {listed_at}\n")
    git(path, "commit", "-q", "-m", message, env=env)


def sweep(gh, path: Path, env: dict, do_push: bool) -> list[str]:
    """Archive every finished run not on the branch yet; the directories added."""
    listed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    runs = [("ci", r) for r in gh.main_runs()] + [("scale", r) for r in gh.scale_runs()]
    added = []
    for kind, run in sorted(runs, key=lambda kr: (kr[1]["id"], kr[0])):
        if (path / kind / str(run["id"])).exists():
            continue
        add_run(path, kind, run, run_files(gh, kind, run), listed_at, env)
        added.append(f"{kind}/{run['id']}")
    if do_push:
        push(path, env)
    return added


# --- Reading and verifying ------------------------------------------------------

def run_dirs(path: Path):
    for kind in KINDS:
        for d in sorted((path / kind).glob("*")) if (path / kind).is_dir() else []:
            yield kind, d


def records(path: Path) -> list[dict]:
    """The archived snapshots, as the collector reads them."""
    out_ = []
    for kind, d in run_dirs(path):
        f = d / SNAPSHOT_FILE[kind]
        if f.is_file():
            content = json.loads(f.read_text())
            out_ += content if isinstance(content, list) else [content]
    return out_


def verify_dir(d: Path, kind: str) -> list[str]:
    """What is wrong with a run's directory (nothing: an empty list)."""
    rel = f"{kind}/{d.name}"
    sums = d / SUMS
    if not sums.is_file():
        return [f"{rel}: no {SUMS}"]
    listed = {}
    for line in sums.read_text().splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (\S+)", line)
        if not m:
            return [f"{rel}: {SUMS} line not understood: {line!r}"]
        listed[m.group(2)] = m.group(1)
    present = {p.name for p in d.iterdir()} - {SUMS}
    problems = []
    if present != set(listed):
        problems.append(f"{rel}: files {sorted(present)} but {SUMS} lists {sorted(listed)}")
    for name in sorted(present & set(listed)):
        p = d / name
        if not p.is_file() or sha256(p.read_bytes()) != listed[name]:
            problems.append(f"{rel}/{name}: SHA-256 differs from {SUMS}")
    if problems:
        return problems
    if not (d / RUN_FILE).is_file():
        return [f"{rel}: no {RUN_FILE}"]

    meta = json.loads((d / RUN_FILE).read_text())
    run = meta["run"]
    if meta.get("kind") != kind or str(run.get("id")) != d.name:
        problems.append(f"{rel}: {RUN_FILE} describes {meta.get('kind')} run {run.get('id')}")
    zips = {}
    for a in meta["artifacts"]:
        if not a.get("archived"):
            continue
        data = (d / a["file"]).read_bytes() if (d / a["file"]).is_file() else None
        if data is None:
            problems.append(f"{rel}: {a['file']} missing")
        elif a.get("digest") and a["digest"] != f"sha256:{sha256(data)}":
            problems.append(f"{rel}/{a['file']}: does not match GitHub's digest")
        else:
            zips[a["name"]] = data
    if problems:
        return problems
    rebuilt = qh.ci_record_from(run, zips) if kind == "ci" else qh.scale_records_from(run, zips)
    f = d / SNAPSHOT_FILE[kind]
    stored = json.loads(f.read_text()) if f.is_file() else None
    if (rebuilt or None) != stored or meta.get("snapshot") != (f.name if stored else None):
        problems.append(f"{rel}: {f.name} differs from the snapshot rebuilt from the archived artifacts")
    return problems


def verify_history(path: Path) -> list[str]:
    """Every commit adds files, under one run's directory (the first: the README),
    and changes, removes or renames none; nothing else is tracked."""
    problems = []
    if out(path, "status", "--porcelain"):
        problems.append("the clone has uncommitted changes")
    log = out(path, "log", "--no-renames", "--name-status", "--format=@%H")
    commits, current = {}, None
    for line in log.splitlines():
        if line.startswith("@"):
            current = line[1:]
            commits[current] = []
        elif line.strip():
            status, name = line.split("\t", 1)
            commits[current].append((status, name))
    for sha, changes in commits.items():
        bad = [f"{s} {n}" for s, n in changes if s != "A"]
        if bad:
            problems.append(f"commit {sha[:9]} does not only add files: {', '.join(bad[:3])}")
        dirs = {"/".join(n.split("/")[:2]) if n.startswith(tuple(f"{k}/" for k in KINDS)) else n for _, n in changes}
        if len(dirs) > 1:
            problems.append(f"commit {sha[:9]} touches more than one run: {', '.join(sorted(dirs)[:3])}")
    for name in out(path, "ls-files").splitlines():
        if name != "README.md" and not re.fullmatch(rf"(?:{'|'.join(KINDS)})/\d+/[^/]+", name):
            problems.append(f"{name}: not part of the archive's layout")
    return problems


def verify(path: Path) -> list[str]:
    problems = verify_history(path)
    for kind, d in run_dirs(path):
        problems += verify_dir(d, kind)
    return problems


def listed_at(path: Path) -> datetime | None:
    """When the latest sweep that archived something listed the runs."""
    values = out(path, "log", f"--format=%(trailers:key={LISTED_AT},valueonly,separator=)").split()
    return max((datetime.fromisoformat(v) for v in values), default=None)


def expected_runs(gh, path: Path, now: datetime | None = None) -> list[str]:
    """The directories the archive must have: the finished runs the history collects,
    finished before the latest sweep listed them, or more than 26 hours ago (the
    workflow also runs daily, so an older run missing means it stopped working)."""
    now = now or datetime.now(timezone.utc)
    bound = max(filter(None, [listed_at(path), now - timedelta(hours=26)]))
    runs = [("ci", r) for r in gh.main_runs()] + [("scale", r) for r in gh.scale_runs()]
    return sorted(f"{kind}/{r['id']}" for kind, r in runs
                  if datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00")) < bound)


# --- What the check compares with GitHub again ---

def archive_dir(run_key):
    """The archive directory a collected CI run comes from: ci-<id> is a run of
    main, ci-<id>-<factor> one factor of a scale benchmark run."""
    m = re.fullmatch(r"ci-(\d+)(-.+)?", run_key)
    return None if m is None else f"{'scale' if m.group(2) else 'ci'}/{m.group(1)}"


def archived_attempt(clone, run_key):
    """The attempt of a CI run of main the archive holds (None: not archived)."""
    d = archive_dir(run_key)
    f = clone / d / RUN_FILE if d and d.startswith("ci/") else None
    return json.loads(f.read_text())["run"].get("run_attempt") if f and f.is_file() else None


def reports_zip(gh, run_id):
    """A run's reports artifact: from GitHub while it keeps it, then the archive's
    copy. A run re-run after it was archived is collected from the archive, the
    earlier attempt, while GitHub serves the later attempt's: the archive's copy."""
    archived_at = archived_attempt(ARCHIVE_DIR, f"ci-{run_id}")
    if archived_at is not None and gh.json(f"actions/runs/{run_id}").get("run_attempt") != archived_at:
        return (ARCHIVE_DIR / "ci" / str(run_id) / "reports.zip").read_bytes()
    live = [a for a in gh.json(f"actions/runs/{run_id}/artifacts")["artifacts"]
            if a["name"] == "reports" and not a["expired"]]
    if live:
        return gh.download(live[0]["id"])
    return (ARCHIVE_DIR / "ci" / str(run_id) / "reports.zip").read_bytes()


def workflow_on_main(gh):
    """Whether the archive's workflow is on main: until it is, nothing can have
    written the branch (a pull request's CI runs before the merge)."""
    try:
        gh.json(f"contents/{WORKFLOW}?ref=main")
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def live_ends(gh, clone: Path) -> dict[int, dict]:
    """The newest and the oldest archived runs of main whose artifacts GitHub still has, by their id. A run
    re-run after it was archived has the later attempt's artifacts on GitHub: passed over."""
    if not (clone / ".git").is_dir():
        return {}
    archived = {r["run_key"] for r in records(clone)}
    live, now = [], datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for kind, d in run_dirs(clone):
        meta = json.loads((d / RUN_FILE).read_text())
        if kind == "ci" and f"ci-{d.name}" in archived and any(
                a["archived"] and (a.get("expires_at") or "") > now for a in meta["artifacts"]):
            live.append((int(d.name), meta["run"].get("run_attempt")))
    live.sort()
    picked = {}
    for order in (live[::-1], live):
        for run_id, archived_at in order:
            run = picked.get(run_id) or gh.json(f"actions/runs/{run_id}")
            if run.get("run_attempt") == archived_at:
                picked[run_id] = run
                break
    return picked


# --- Self-test ------------------------------------------------------------------

def _zip(files: dict[str, object]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name, json.dumps(content))
    return buf.getvalue()


class FakeGitHub:
    """Just what sweep and expected_runs ask of quality_history.GitHub."""

    def __init__(self):
        self.ci, self.scale, self.arts, self.blobs = [], [], {}, {}

    def add_run(self, kind, run_id, artifacts, updated_at="2026-11-01T10:00:00Z", bad_digest=False):
        run = {"id": run_id, "name": kind, "path": f".github/workflows/{kind}.yml", "head_sha": f"{run_id:040x}",
               "head_branch": "main", "event": "push", "status": "completed", "conclusion": "success",
               "run_attempt": 1, "run_number": run_id, "created_at": "2026-11-01T09:00:00Z",
               "run_started_at": "2026-11-01T09:00:00Z", "updated_at": updated_at, "html_url": ""}
        (self.ci if kind == "ci" else self.scale).append(run)
        self.arts[run_id] = []
        for i, (name, data) in enumerate(sorted(artifacts.items())):
            aid = run_id * 100 + i
            expired = data is None
            digest = None if expired else f"sha256:{sha256(b'x' if bad_digest else data)}"
            self.arts[run_id].append({"id": aid, "name": name, "size_in_bytes": len(data or b""), "digest": digest,
                                      "created_at": "2026-11-01T09:30:00Z", "expires_at": "2027-01-30T09:30:00Z",
                                      "expired": expired})
            self.blobs[aid] = data
        return run

    def main_runs(self):
        return list(self.ci)

    def scale_runs(self):
        return list(self.scale)

    def json(self, path):
        run_id = int(re.match(r"actions/runs/(\d+)/artifacts", path).group(1))
        return {"artifacts": self.arts[run_id] if "page=1" in path else []}

    def download(self, artifact_id):
        return self.blobs[artifact_id]


def selftest() -> None:
    results = []

    def expect(name, ok):
        results.append((name, bool(ok)))
        print(f"  {'ok' if ok else 'FAILED'}  {name}")

    def raises(fn):
        try:
            fn()
        except ArchiveError as e:
            return str(e)
        return None

    def ci_artifacts(run_id, passed=5):
        snap = {"run_key": f"ci-{run_id}", "run_at": "2026-11-01T09:20:00+00:00", "commit": "x", "branch": "main",
                "scenario": "base", "source": "ci", "metrics_from": "snapshot",
                "metrics": [qh.metric("fhir", "api_checks_passed", passed, "patient-access")]}
        return {"quality-snapshot": _zip({"data/quality_snapshot.json": snap}),
                "reports": _zip({"data/fhir_api.json": {"passed": passed, "total": passed}})}

    tmp = Path(tempfile.mkdtemp(prefix="quality-archive-"))
    gitconfig = tmp / "gitconfig"
    gitconfig.write_text("")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "selftest", "GIT_AUTHOR_EMAIL": "selftest@example.invalid",
           "GIT_COMMITTER_NAME": "selftest", "GIT_COMMITTER_EMAIL": "selftest@example.invalid"}
    for k in [k for k in env if k.startswith("GIT_CONFIG_KEY_") or k.startswith("GIT_CONFIG_VALUE_")]:
        del env[k]
    env.pop("GIT_CONFIG_COUNT", None)
    remote = tmp / "remote.git"
    git(tmp, "init", "-q", "--bare", "-b", BRANCH, str(remote), env=env)
    url = str(remote)

    def clone(name):
        return tmp / name

    def head(path):
        return out(path, "rev-parse", "HEAD", env=env)

    def remote_head():
        return out(tmp, "--git-dir", str(remote), "rev-parse", f"refs/heads/{BRANCH}", env=env)

    try:
        gh = FakeGitHub()
        gh.add_run("ci", 1001, ci_artifacts(1001))
        gh.add_run("ci", 1002, {"reports": _zip({"data/fhir_api.json": {"passed": 3, "total": 4}}),
                                "quality-snapshot": None})
        scale_snap = {"run_key": "local-x-1x", "run_at": "2026-11-01T09:20:00+00:00", "scenario": "1x",
                      "source": "ci", "metrics_from": "snapshot", "metrics": [qh.metric("scale", "total_seconds", 255)]}
        gh.add_run("scale", 2001, {"scale-results-1x": _zip({"data/scale/quality_snapshot_1x.json": scale_snap})})

        print("first sweep, idempotence")
        expect("no branch on the remote: a reader gets False", open_clone(clone("r0"), url, env, create=False) is False)
        a = clone("a")
        open_clone(a, url, env, create=True)
        added = sweep(gh, a, env, do_push=True)
        expect("three runs archived and pushed", added == ["ci/1001", "ci/1002", "scale/2001"]
               and remote_head() == head(a))
        expect("verify finds nothing wrong", verify(a) == [])
        meta = json.loads((a / "ci/1002" / RUN_FILE).read_text())
        expect("an expired artifact is recorded as not archived, with the reason",
               [x.get("reason") for x in meta["artifacts"] if not x["archived"]] == ["expired before it was archived"])
        rec = json.loads((a / "ci/1002/snapshot.json").read_text())
        expect("a run without its snapshot artifact is rebuilt from its reports", rec["metrics_from"] == "reports")
        live = {x["name"]: gh.blobs[x["id"]] for x in gh.arts[1002] if not x["expired"]}
        expect("snapshot equal to the collector's", rec == qh.ci_record_from(gh.ci[1], live))
        before = head(a)
        expect("a second sweep archives nothing and commits nothing",
               sweep(gh, a, env, do_push=True) == [] and head(a) == before == remote_head())
        expect("records read back: two CI snapshots and one scale factor",
               sorted(r["run_key"] for r in records(a)) == ["ci-1001", "ci-1002", "ci-2001-1x"])
        expect("an archived run cannot be written again",
               raises(lambda: add_run(a, "ci", gh.ci[0], {RUN_FILE: b"{}"}, "x", env)) is not None)
        b = clone("b")
        open_clone(b, url, env, create=False)
        expect("a fresh clone verifies", verify(b) == [] and head(b) == before)

        print("integrity")
        gh.add_run("ci", 1003, ci_artifacts(1003), bad_digest=True)
        err = raises(lambda: sweep(gh, a, env, do_push=False))
        expect("an artifact that does not match GitHub's digest is refused, nothing written",
               err and "digest" in err and not (a / "ci/1003").exists() and head(a) == before)
        gh.ci.pop()
        target = b / "ci/1001/reports.zip"
        original = target.read_bytes()
        target.write_bytes(original + b"x")
        expect("a modified file is found", any("SHA-256 differs" in p for p in verify(b)))
        target.unlink()
        expect("a removed file is found", any("files" in p for p in verify(b)))
        target.write_bytes(original)
        (b / "ci/1001/extra.json").write_text("{}")
        expect("a file the sums do not list is found", any("lists" in p for p in verify(b)))
        (b / "ci/1001/extra.json").unlink()
        snap_path = b / "ci/1001/snapshot.json"
        forged = json.loads(snap_path.read_text())
        forged["metrics"][0]["value"] = 99.0
        snap_path.write_bytes(dumps(forged))
        sums = (b / "ci/1001" / SUMS).read_text()
        (b / "ci/1001" / SUMS).write_text(re.sub(r"\S{64}(  snapshot\.json)", sha256(dumps(forged)) + r"\1", sums))
        expect("a snapshot that differs from its artifacts is found, even with matching sums",
               any("differs from the snapshot rebuilt" in p for p in verify(b)))
        git(b, "checkout", "-q", "--", ".", env=env)
        expect("restored, it verifies again", verify(b) == [])
        (b / "ci/1001/reports.zip").write_bytes(original + b"y")
        git(b, "commit", "-q", "-am", "change an archived file", env=env)
        expect("a commit that changes a file is found", any("does not only add" in p for p in verify(b)))

        print("concurrent writers")
        c, d = clone("c"), clone("d")
        open_clone(c, url, env, create=False)
        open_clone(d, url, env, create=False)
        gh_c, gh_d = FakeGitHub(), FakeGitHub()
        for g in (gh_c, gh_d):
            g.ci, g.scale, g.arts, g.blobs = list(gh.ci), list(gh.scale), dict(gh.arts), dict(gh.blobs)
        gh_c.add_run("ci", 1004, ci_artifacts(1004))
        gh_d.add_run("ci", 1005, ci_artifacts(1005))
        sweep(gh_c, c, env, do_push=True)
        sweep(gh_d, d, env, do_push=True)
        e = clone("e")
        open_clone(e, url, env, create=False)
        expect("two writers on different runs: both pushed, after a rebase",
               (e / "ci/1004").is_dir() and (e / "ci/1005").is_dir() and verify(e) == [])
        gh_c.add_run("ci", 1006, ci_artifacts(1006))
        gh_d.add_run("ci", 1006, ci_artifacts(1006))
        sweep(gh_c, c, env, do_push=True)
        before = remote_head()
        sweep(gh_d, d, env, do_push=True)
        expect("two writers on the same run, same files: one commit for it",
               remote_head() == before and head(d) == before)
        gh_c.add_run("ci", 1007, ci_artifacts(1007, passed=5))
        gh_d.add_run("ci", 1007, ci_artifacts(1007, passed=6))
        sweep(gh_c, c, env, do_push=True)
        before = remote_head()
        err = raises(lambda: sweep(gh_d, d, env, do_push=True))
        expect("two writers on the same run, different files: refused, nothing pushed",
               err and "different files" in err and remote_head() == before)

        print("authentication")
        checkout = clone("checkout")
        git(tmp, "init", "-q", str(checkout), env=env)
        seen = []

        class Recorder(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get_all("Authorization") or [])
                self.send_response(404)
                self.end_headers()

            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}/"
        try:
            # what actions/checkout leaves in the checkout's .git/config
            git(checkout, "config", f"http.{base}.extraheader", "AUTHORIZATION: basic from-checkout", env=env)
            auth = {**env, **{k: v for k, v in auth_env("tok", base).items() if k.startswith("GIT_CONFIG_")}}
            git(checkout, "ls-remote", f"{base}repo.git", env=auth, check=False)
        finally:
            server.shutdown()
        ours = "basic " + base64.b64encode(b"x-access-token:tok").decode()
        expect("a header the checkout left is replaced by the token's, not sent with it",
               seen and all(h == [ours] for h in seen))

        print("expected runs")
        f = clone("f")
        open_clone(f, url, env, create=False)
        gh_c.add_run("ci", 1008, ci_artifacts(1008), updated_at="2099-01-01T00:00:00Z")
        expected = expected_runs(gh_c, f)
        expect("a run finished after the latest sweep is not expected yet", "ci/1008" not in expected)
        missing = [r for r in expected if not (f / r).is_dir()]
        expect("every run finished before it is archived", missing == [])
        late = expected_runs(gh_c, f, now=datetime(2099, 1, 3, tzinfo=timezone.utc))
        expect("26 hours after a run finished, it is expected", "ci/1008" in late)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [n for n, ok in results if not ok]
    print(f"{len(results) - len(failed)}/{len(results)} self-test checks passed")
    if failed:
        raise SystemExit(1)


# --- Command line ---------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sweep")
    s.add_argument("--dir", type=Path, default=ARCHIVE_DIR)
    s.add_argument("--push", action="store_true", help="push the new commits to the remote branch")
    v = sub.add_parser("verify")
    v.add_argument("--dir", type=Path, default=ARCHIVE_DIR)
    v.add_argument("--fetch", action="store_true", help="clone or update the branch first")
    sub.add_parser("selftest")
    args = parser.parse_args()

    if args.command == "selftest":
        return selftest()
    repo, tok = qh.repository(), qh.token()
    if not repo:
        raise SystemExit("no GitHub repository (GITHUB_REPOSITORY or the origin remote)")
    env = auth_env(tok)
    try:
        if args.command == "sweep":
            if not tok:
                raise SystemExit("sweep needs a GitHub token (GITHUB_TOKEN, GH_TOKEN or gh auth login)")
            open_clone(args.dir, remote_url(repo), env, create=True)
            added = sweep(qh.GitHub(repo, tok), args.dir, env, args.push)
            print(f"{len(added)} run(s) archived{' and pushed' if args.push else ''}: {', '.join(added) or 'none'}")
        else:
            if args.fetch and not open_clone(args.dir, remote_url(repo), env, create=False):
                raise SystemExit(f"no branch {BRANCH} on the remote")
            problems = verify(args.dir)
            runs = sum(1 for _ in run_dirs(args.dir))
            for p in problems:
                print(f"  {p}")
            print(f"{runs} archived runs, {len(problems)} problem(s)")
            if problems:
                raise SystemExit(1)
    except ArchiveError as e:
        raise SystemExit(f"quality archive: {e}")


if __name__ == "__main__":
    main()
