"""Offline tests of what the CI brings in (item 13.4): packages, images, the generator's data and the
validator are pinned by digest and checked, also when they come from a cache; and how the scripts read
DuckDB's results, which DuckDB 2.0 made stricter."""

import ast
import gzip
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import campaign_gate  # noqa: E402
import ci_inputs  # noqa: E402
import ci_isolation  # noqa: E402
import ci_jobs  # noqa: E402

COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
# psycopg's connections and cursors, by the names the scripts give them. Its fetchone() ends nothing early.
POSTGRES_NAMES = {"pg", "conn", "cur"}


class Pins(unittest.TestCase):
    def test_the_lock_has_what_is_required(self):
        locked = campaign_gate.locked()
        lines = [l for l in (ROOT / "requirements.lock").read_text().splitlines() if l and not l.startswith("#")]
        self.assertEqual(len(lines), len(locked), "a line that is not name==version --hash=sha256:digest, or a package twice")
        for name, version in re.findall(r"^([\w-]+)(?:\[\w+\])?==(\S+)$", (ROOT / "requirements.txt").read_text(), re.M):
            self.assertEqual(locked.get(name.lower()), version, name)
        # Native copies of other libraries that nothing here needs (docs/provenance-policy-proposal.md).
        for path in (".", "fhir/gateway", "dashboard"):
            self.assertFalse({"psycopg-binary", "watchdog", "pillow", "pydeck"} & campaign_gate.locked(ROOT / path / "requirements.lock").keys(), path)
        self.assertFalse([n for n in locked if n.startswith("dbt") and "parser" in n])

    def test_the_ci_installs_only_the_lock(self):
        action = (ROOT / ".github/actions/stack/action.yml").read_text()
        self.assertEqual(re.findall(r"pip install.*", action), ["pip install --no-deps --require-hashes --find-links data/wheels/index.html -r requirements.lock"])
        # The manual workflows too. scale.yml may run an earlier version, which has no lock of its own.
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            for line in re.findall(r"^.*pip install .*$", path.read_text(), re.M):
                self.assertRegex(line, r"--no-deps --require-hashes (--find-links data/wheels/index\.html -r requirements|-r scripts/scale_control)\.lock", f"{path.name}: {line.strip()}")
        # The control changes the engine and nothing else, and the gate does not take it for the campaign.
        control, lock = campaign_gate.locked(ROOT / "scripts/scale_control.lock"), campaign_gate.locked()
        self.assertEqual(list(control), ["duckdb"])
        self.assertNotEqual(control["duckdb"], lock["duckdb"])
        # The control's engine is in its own list and nowhere else that something is installed from.
        for path in subprocess.run(["git", "ls-files", "*.lock", "*Dockerfile", "*requirements*.txt", "*.yml", "*.yaml", "*.sh"], cwd=ROOT,
                                   capture_output=True, text=True, check=True).stdout.split():
            if path != "scripts/scale_control.lock":
                self.assertNotRegex((ROOT / path).read_text(), rf"duckdb[=~><]+{re.escape(control['duckdb'])}\b", path)
        self.assertEqual([p.name for p in sorted((ROOT / ".github/workflows").glob("*.yml")) if "scale_control.lock" in p.read_text()], ["scale.yml"])

    def test_images_by_digest(self):
        for name, service in COMPOSE.items():
            if "build" not in service:
                self.assertRegex(service["image"], r"@sha256:[0-9a-f]{64}$", name)
        for path in subprocess.run(["git", "ls-files", "*Dockerfile"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split():
            if not path.startswith("spikes/"):
                stages = set()
                for image, stage in re.findall(r"^FROM (\S+)(?: AS (\S+))?", (ROOT / path).read_text(), re.M):
                    # A stage already defined in the same file is one of those images.
                    self.assertTrue(image in stages or re.search(r"@sha256:[0-9a-f]{64}$", image), f"{path}: {image}")
                    stages.add(stage)

    def test_the_fhir_servers_have_no_way_out(self):
        whole = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
        self.assertIs(whole["networks"]["fhir-internal"]["internal"], True)
        for name in ("fhir-server", "fhir-server-provider"):
            self.assertEqual((COMPOSE[name]["networks"], COMPOSE[name].get("ports")), (["fhir-internal"], None), name)

    def test_the_validator(self):
        sys.path.insert(0, str(ROOT / "fhir"))
        import validate
        with tempfile.TemporaryDirectory() as temp:
            jar = Path(temp) / "validator.jar"
            jar.write_bytes(b"another program")
            with self.assertRaises(SystemExit):
                validate.verify_validator(jar)
            with patch.object(validate, "VALIDATOR_SHA256", hashlib.sha256(b"another program").hexdigest()):
                validate.verify_validator(jar)


class Dataset(unittest.TestCase):
    """The generated data handed from the one job that makes it to those that use it."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.made, self.used = self.root / "made", self.root / "used"
        self.used.mkdir()
        (self.made / "data/synthea/fhir").mkdir(parents=True)
        files = {"Patient.ndjson": b'{"id":"1"}\n', "Claim.ndjson": b'{"id":"2"}\n'}
        for name, content in files.items():
            (self.made / "data/synthea/fhir" / name).write_bytes(content)
        (self.made / "data/synthea/settings.json").write_text('{"seed": 42}')
        self.expected = self.root / "expected.json"
        self.expected.write_text(json.dumps({"settings": {"seed": 42}, "files": {n: {"sha256": hashlib.sha256(c).hexdigest()} for n, c in files.items()}}))
        self.archive = self.root / "synthea.tar"
        given = patch.object(ci_jobs, "promised", lambda job: ci_jobs.sha256(self.archive))
        given.start()
        self.addCleanup(given.stop)

    def take(self):
        ci_jobs.pack("synthea", self.archive, self.made)
        ci_jobs.take_dataset(self.archive, self.used, self.expected)

    def refused(self, text):
        with self.assertRaisesRegex(ci_jobs.JobError, text):
            self.take()
        self.assertFalse((self.used / "data/synthea").exists())

    def test_it_arrives(self):
        self.take()
        self.assertEqual((self.used / "data/synthea/fhir/Claim.ndjson").read_bytes(), b'{"id":"2"}\n')
        with self.assertRaisesRegex(ci_jobs.JobError, "has files already"):
            self.take()

    def test_other_data(self):
        fhir = self.made / "data/synthea/fhir"
        (fhir / "Claim.ndjson").write_bytes(b'{"id":"3"}\n')
        self.refused("Claim.ndjson has other content")
        (fhir / "Claim.ndjson").unlink()
        self.refused("Claim.ndjson is missing")
        (fhir / "Claim.ndjson").write_bytes(b'{"id":"2"}\n')
        (fhir / "New.ndjson").write_bytes(b"")
        self.refused("New.ndjson is not one of its files")
        (fhir / "New.ndjson").unlink()
        (self.made / "data/synthea/settings.json").write_text('{"seed": 7}')
        self.refused("other settings")
        (self.made / "data/synthea/settings.json").unlink()
        self.refused("no readable settings.json")

    def test_an_archive_that_is_missing_of_another_run_or_changed(self):
        with self.assertRaisesRegex(ci_jobs.JobError, "nothing from synthea"):
            ci_jobs.take_dataset(self.archive, self.used, self.expected)
        with patch.object(ci_jobs, "this_run", lambda: {"commit": "other", "run": "1"}):
            ci_jobs.pack("synthea", self.archive, self.made)
        with self.assertRaisesRegex(ci_jobs.JobError, "of another job, commit or run"):
            ci_jobs.take_dataset(self.archive, self.used, self.expected)
        ci_jobs.pack("synthea", self.archive, self.made)
        with tarfile.open(self.archive, "a") as tar:
            tar.add(self.expected, arcname="requirements.txt")
        with self.assertRaisesRegex(ci_jobs.JobError, "not a file the job hands over"):
            ci_jobs.take_dataset(self.archive, self.used, self.expected)

    def test_a_digest_that_is_not_the_jobs(self):
        ci_jobs.pack("synthea", self.archive, self.made)
        with patch.object(ci_jobs, "promised", lambda job: "0" * 64), self.assertRaisesRegex(ci_jobs.JobError, "not the file the job wrote"):
            ci_jobs.take_dataset(self.archive, self.used, self.expected)
        self.assertFalse((self.used / "data/synthea").exists())

    def test_the_canonical_data_is_that_of_the_generator(self):
        """The settings of the list are the generator's defaults: a change of one needs the other."""
        settings = json.loads(ci_jobs.DATASET.read_text())["settings"]
        script = (ROOT / "scripts/generate_synthea.sh").read_text()
        for name, key in (("SYNTHEA_VERSION", "version"), ("SYNTHEA_SHA256", "jar_sha256"), ("POPULATION", "population"), ("SEED", "seed"),
                          ("REFERENCE_DATE", "reference_date"), ("STATE", "state"), ("CITY", "city")):
            self.assertEqual(re.search(rf'^{name}="\$\{{{name}:?-([^}}]*)\}}"', script, re.M)[1], str(settings[key]))
        self.assertEqual((settings["clinician_seed"], settings["end_date"], settings["timezone"]), (settings["seed"], settings["reference_date"], "UTC"))


class Inputs(unittest.TestCase):
    """What a job brings in before it works without network."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Path(temp.name)
        self.right = hashlib.sha256(b"right").hexdigest()

    def test_a_pinned_file(self):
        with patch.object(ci_inputs, "get", side_effect=AssertionError("the network")):
            with self.assertRaisesRegex(ci_inputs.InputError, "not in the store"):
                ci_inputs.pinned("a", ["u"], self.right, False, self.store)
            (self.store / "a").write_bytes(b"right")
            self.assertEqual(ci_inputs.pinned("a", ["u"], self.right, False, self.store), b"right")
            (self.store / "a").write_bytes(b"wrong")
            with self.assertRaisesRegex(ci_inputs.InputError, "another digest"):
                ci_inputs.pinned("a", ["u"], self.right, False, self.store)
        self.assertFalse((self.store / "a").exists())
        with patch.object(ci_inputs, "get", return_value=(b"wrong", None)), self.assertRaisesRegex(ci_inputs.InputError, "another digest"):
            ci_inputs.pinned("a", ["u"], self.right, True, self.store)
        self.assertFalse((self.store / "a").exists())
        (self.store / "a").write_bytes(b"wrong")     # a cache with another content: the source is asked again
        with patch.object(ci_inputs, "get", return_value=(b"right", None)):
            self.assertEqual(ci_inputs.pinned("a", ["u"], self.right, True, self.store), b"right")

    def ndc(self, rows=100, columns=None, date="2026-01-02", members=None, now="2026-01-03", reviewed=None, extra=b""):
        rules = {**ci_inputs.PINS["ndc"], "reviewed": {"published": "2026-01-01T00:00:00+00:00", "sha256": reviewed or "0" * 64, "packages": 100}}
        columns = columns or rules["columns"]
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for name in members or rules["members"]:
                z.writestr(zipfile.ZipInfo(name), b"\t".join(c.encode() for c in columns) + b"\r\n" + (b"\t" * (len(columns) - 1) + b"x\r\n") * rows + extra)
        when = {None: None}.get(date, date and datetime.fromisoformat(f"{date}T00:00:00+00:00"))
        self.data = out.getvalue()
        return ci_inputs.ndc_problems(self.data, when, datetime.fromisoformat(f"{now}T00:00:00+00:00"), rules)

    def test_an_update_of_the_ndc_directory_and_what_is_not_one(self):
        self.assertEqual(self.ndc(), [])
        self.assertEqual(self.ndc(rows=104), [])
        same = hashlib.sha256(self.data).hexdigest()
        self.assertEqual(self.ndc(rows=104, date="2026-01-01", reviewed=same), [])
        for said, options in (("the date did not", {"date": "2026-01-01"}), ("or the date alone", {"rows": 104, "reviewed": same}), ("older", {"date": "2025-12-31"}),
                              ("future", {"date": "2026-02-01"}), ("no publication date", {"date": None}), ("120 packages", {"rows": 120}),
                              ("90 packages", {"rows": 90}), ("other columns", {"columns": ["A", "B"]}), ("other files", {"members": ["package.txt"]}),
                              ("number of columns", {"extra": b"a\tb\r\n"})):
            with self.subTest(said):
                self.assertIn(said, "; ".join(self.ndc(**options)))
        rules = ci_inputs.PINS["ndc"]
        self.assertIn("not a readable zip", "; ".join(ci_inputs.ndc_problems(b"<html>", datetime.fromisoformat("2027-01-01T00:00:00+00:00"),
                                                                             datetime.fromisoformat("2027-01-01T00:00:00+00:00"), rules)))

    def test_a_campaign_takes_only_the_ndc_directory_it_names(self):
        self.assertEqual(self.ndc(), [])
        data, seen = self.data, []
        (self.store / "data/terminology").mkdir(parents=True)
        zipped = self.store / "data/terminology/ndctext.zip"

        def take(network, **environment):
            zipped.write_bytes(data)
            zipped.with_suffix(".modified").write_text("Sat, 02 Jan 2027 09:00:00 GMT")
            with patch.object(ci_inputs, "ROOT", self.store), patch.object(ci_inputs, "ndc_problems", return_value=[]), \
                    patch.object(ci_inputs, "get", return_value=(data, "Sat, 02 Jan 2027 09:00:00 GMT")), patch.dict("os.environ", environment):
                ci_inputs.take_ndc(network, seen)
        for network in (True, False):       # downloaded, or from the cache of the week
            take(network)
            take(network, NDC_SHA256="")
            take(network, NDC_SHA256=hashlib.sha256(data).hexdigest())
            with self.assertRaisesRegex(ci_inputs.InputError, "this run asks for"):
                take(network, NDC_SHA256="0" * 64)
        self.assertEqual({s["sha256"] for s in seen}, {hashlib.sha256(data).hexdigest()})
        self.assertEqual(len(seen), 6)
        inputs = yaml.safe_load((ROOT / ".github/workflows/scale.yml").read_text())["jobs"]["inputs"]["steps"]
        step = next(s for s in inputs if s.get("name") == "The NDC directory, by its rules")
        self.assertEqual(step["env"]["NDC_SHA256"], "${{ inputs.ndc_sha256 }}")

    def test_a_package_with_an_index_that_leaves_files_out(self):
        for listed, kept in ((["a.json"], True), ([], False)):
            archive, target = self.store / "p.tgz", self.store / f"cache-{kept}"
            with tarfile.open(archive, "w:gz") as tar:
                for name, data in (("package.json", {}), ("a.json", {}), (".index.json", {"index-version": 2, "files": [{"filename": f} for f in listed]})):
                    info, body = tarfile.TarInfo(f"package/{name}"), json.dumps(data).encode()
                    info.size = len(body)
                    tar.addfile(info, io.BytesIO(body))
            ci_inputs.unpack_package(archive, target)
            self.assertEqual((target / "package/.index.json").exists(), kept)
            self.assertTrue((target / "package/a.json").exists())

    def test_the_pins(self):
        pins = ci_inputs.PINS
        conformance = (ROOT / "fhir/conformance.py").read_text()
        self.assertIn(pins["conformance"]["commit"], conformance)
        sys.path.insert(0, str(ROOT / "fhir"))
        import validate
        wanted = {p for packages, _ in validate.IGS.values() for p in packages if "#" in p}
        self.assertLessEqual(wanted, set(pins["fhir_packages"]))
        for digest in [*pins["fhir_packages"].values(), pins["conformance"]["tests_sha256"], pins["ndc"]["reviewed"]["sha256"]]:
            self.assertRegex(digest, r"^[0-9a-f]{64}$")


class Isolation(unittest.TestCase):
    """The rules for the services, and that no step that works on data keeps a way out. The isolation itself is tried
    on the runner (scripts/ci_isolation.py probe)."""
    def service(self, name="fhir-gateway", **change):
        good = {"cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"], "mem_limit": 2**30, "memswap_limit": 2**30, "pids_limit": 512,
                "cpus": 4, "read_only": True, "user": "1001:1001", "networks": {"default": None, "fhir-internal": None}, "environment": {"TOKEN_AUDIENCE": "x"},
                "ports": [{"host_ip": "127.0.0.1", "published": "8092"}], "volumes": [{"type": "bind", "source": str(ROOT / "fhir"), "target": "/x", "read_only": True}]}
        return ci_isolation.problems_of(name, ci_isolation.described({**good, **change}))

    def test_each_rule(self):
        self.assertEqual(self.service(), [])
        mount = {"type": "bind", "source": str(ROOT / "fhir"), "target": "/x", "read_only": True}
        for change in ({"cap_drop": []}, {"cap_add": ["CHOWN"]}, {"privileged": True}, {"pid": "host"}, {"network_mode": "host"}, {"devices": ["/dev/kvm"]},
                       {"security_opt": []}, {"mem_limit": 0}, {"mem_limit": 2**40, "memswap_limit": 2**40}, {"memswap_limit": -1}, {"pids_limit": None}, {"cpus": None},
                       {"ports": [{"published": "1"}]}, {"ports": [{"host_ip": "0.0.0.0", "published": "1"}]},
                       {"volumes": [{**mount, "source": "/var/run/docker.sock"}]}, {"volumes": [{**mount, "read_only": False}]},
                       {"volumes": [{**mount, "source": "/home"}]}, {"volumes": [{**mount, "source": str(ROOT)}]},
                       {"environment": {"GITHUB_TOKEN": "x"}}, {"environment": {"CLIENT_SECRET": "x"}}, {"networks": {"outside": None}}, {"read_only": False}, {"user": "0:0"}, {"user": None}):
            with self.subTest(change=change):
                self.assertTrue(self.service(**change))
        internal = {"networks": {"fhir-internal": None}, "ports": []}
        self.assertEqual(self.service("fhir-server", **internal), [])
        for change in ({"networks": {"default": None}}, {"ports": [{"host_ip": "127.0.0.1", "published": "8080"}]}):
            self.assertTrue(self.service("fhir-server", **{**internal, **change}))
        threads = ["no-new-privileges:true", "seccomp:./local_sandbox/seccomp.json"]
        self.assertEqual(self.service("fhir-db", read_only=False, security_opt=threads), [])
        self.assertTrue(self.service("fhir-db", cap_add=["CHOWN"], read_only=False, security_opt=threads))

    def test_no_database_creates_threads(self):
        """By the content of the profile, as Compose names it and as Docker keeps it."""
        content = (ROOT / "local_sandbox/seccomp.json").read_text()
        weaker = json.loads(content)
        weaker["syscalls"].append({"names": ["clone"], "action": "SCMP_ACT_ALLOW"})
        for name in ci_isolation.DATABASES:
            self.assertEqual(self.service(name, security_opt=["no-new-privileges:true", "seccomp=" + json.dumps(json.loads(content))]), [])
            for options in ([], ["seccomp:unconfined"], ["seccomp:local_sandbox/none.json"], ["seccomp={}"], ["seccomp:docker-compose.yml"],
                            ["seccomp=" + json.dumps(weaker)], ["seccomp=" + content, "seccomp:unconfined"]):
                self.assertEqual(self.service(name, security_opt=["no-new-privileges:true", *options]), [f"{name}: may create threads"])
            self.assertIn("seccomp:./local_sandbox/seccomp.json", COMPOSE[name]["security_opt"])

    def test_the_databases_images_are_the_evaluated_ones(self):
        text = (ROOT / "scripts/ci_images.sh").read_text()
        self.assertLess(text.index(" build --quiet"), text.index("python scripts/image_content.py --check source catalog"))
        for role, service in (("source", "legacy-db"), ("catalog", "lakehouse-catalog")):
            self.assertEqual(json.loads((ROOT / "local_sandbox/expected.json").read_text())["images"][role]["tag"], COMPOSE[service]["image"])
        self.assertIn("bash scripts/ci_images.sh $profile", (ROOT / ".github/actions/stack/action.yml").read_text())
        self.assertIn("bash scripts/ci_images.sh api dashboard", (ROOT / ".github/workflows/scale.yml").read_text())

    def test_the_networks_and_unknown_services(self):
        good = {"fhir-internal": {"internal": True}, "default": {"driver_opts": {"com.docker.network.bridge.enable_ip_masquerade": "false"}}}
        self.assertEqual(ci_isolation.networks_problems(good), [])
        self.assertEqual(len(ci_isolation.networks_problems({})), 2)
        self.assertEqual(len(ci_isolation.networks_problems({**good, "fhir-internal": {}})), 1)
        self.assertIn("new: not checked, because this program does not know it", ci_isolation.config_problems({"services": {"new": {}}, "networks": good}))

    def test_the_stand_ins_change_only_the_program(self):
        text = (ROOT / "docker-compose.probe.yml").read_text()
        services = yaml.compose(text).value[-1][1].value
        self.assertEqual({k.value for k, _ in services}, ci_isolation.SERVICES - {"quality-dashboard"})
        for name, service in services:      # an anchor's !reset is ignored by the Compose of the runners
            resets = {k.value for k, v in service.value if v.tag == "!reset"}
            self.assertEqual(resets, {"build", "container_name", "healthcheck", "depends_on"}, name.value)
        self.assertNotRegex(text, r"(?m)^\s*(networks|ports|volumes|mem_limit|pids_limit|cap_\w+|security_opt|read_only|tmpfs|cpus|privileged):")

    def test_after_the_way_out_is_closed(self):
        """Every step of the heavy jobs that works on data has the shell without network, but the one named here, which reads GitHub
        and computes nothing."""
        action = yaml.safe_load((ROOT / ".github/actions/stack/action.yml").read_text())["runs"]["steps"]
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        closed = next(i for i, s in enumerate(action) if s.get("name", "").startswith("Close the way out"))
        self.assertFalse([s["name"] for s in action[:closed] if "make " in s.get("run", "") or "compose create" in s.get("run", "")])
        offline = "bash scripts/ci_offline.sh {0}"
        steps = action[closed + 1:] + [s for j in ("data", "provider-api", "prior-auth", "validation", "closing") for s in jobs[j]["steps"]]
        online = ["Runs of main, from GitHub"]
        computing = "bash scripts/ci_offline.sh --without-docker {0}"
        network = [s["name"] for s in steps if "make " in s.get("run", "") and s.get("shell") not in (offline, computing)]
        self.assertEqual(network, online)
        self.assertEqual([s["name"] for s in steps if "token" in str(s.get("env", "")).lower()], online)
        self.assertEqual([s["run"] for s in steps if s.get("name") in online], ["make dq-fetch"])
        self.assertEqual([s["name"] for s in steps if s.get("env", {}).get("QUALITY_GITHUB") == "fetched"],
                         ["Data quality history", "Quality snapshot, history, report and dashboard against their sources"])
        # PyArrow is loaded by the targets below, and by no other: their steps do not have Docker, which none of them uses.
        loads = {"fhir/reference_audit.py", "ingestion/load_terminology.py", "scripts/quality_history.py"}
        code = {str(p.relative_to(ROOT)): p.read_text() for d in ("fhir", "ingestion", "scripts", "legacy_db") for p in (ROOT / d).rglob("*.py")
                if not p.name.startswith("test_")}
        elsewhere = {"scripts/ci_isolation.py", "scripts/quality_check.py", "scripts/scale_benchmark.py"}      # the probe, a program for the dashboard's container, the benchmark
        self.assertEqual({p for p, text in code.items() if re.search(r"(?m)^\s*import pyarrow|to_arrow_table\(", text)}, loads | elsewhere)
        self.assertFalse([p for p in loads if '"docker"' in code[p]])
        targets = r"\bmake (ingest|dbt|fhir-reference-audit|dq-snapshot|dq-history|dq-report)\b"
        apart = [s["name"] for s in steps if s.get("shell") == computing]
        self.assertEqual(apart, [s["name"] for s in steps if re.search(targets, s.get("run", ""))])
        self.assertEqual(len(apart), 8)
        self.assertFalse([s["name"] for s in steps if s.get("name") in apart and s["run"].count("make ") != 1] if apart else ["none"])
        self.assertIn("step-without-docker", next(s["run"] for s in jobs["inputs"]["steps"] if s.get("shell") == computing))
        # The order in both places: rules, firewall and stand-ins before anything starts.
        for where in (action, jobs["inputs"]["steps"]):
            text = next(s["run"] for s in where if s.get("name", "").startswith("Close the way out"))
            self.assertLess(text.index("firewall"), text.index("probe"))

    def test_the_wrapper(self):
        text = (ROOT / "scripts/ci_offline.sh").read_text()
        for part in ("IPAddressDeny=any", "IPAddressAllow=127.0.0.0/8 ::1/128 172.16.0.0/12 192.168.0.0/16", "MemoryMax=", "TasksMax=", "groups=--init-groups\n", '"$groups" --no-new-privs', "MemorySwapMax=0", "mount --bind /dev/null"):
            self.assertIn(part, text)
        for option in ([], ["--without-docker"]):
            done = subprocess.run(["bash", "scripts/ci_offline.sh", *option, "Makefile"], cwd=ROOT, env={"PATH": "/usr/bin:/bin", "GITHUB_TOKEN": "x"}, capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stderr), (1, "Not run: the step would have GITHUB_TOKEN\n"))

    def test_the_scale_campaign_is_isolated_too(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/scale.yml").read_text())["jobs"]
        steps = jobs["benchmark"]["steps"]
        at = {s.get("name", s.get("uses")): i for i, s in enumerate(steps)}
        # Preparation, then the way out is closed and tried, then the engine and the benchmark; the token after, alone.
        order = [at[n] for n in ("Inputs from outside, by digest", "Generate Synthea data", "Images", "Close the way out, and try it with stand-ins",
                                 "The engine, without a way out", "Scale benchmark", "Runs of main, from GitHub", "Data quality history",
                                 "Dashboard, and the checks of the benchmark")]
        self.assertEqual(order, sorted(order))
        self.assertEqual([s["name"] for s in steps if "GITHUB_TOKEN" in s.get("env", {})], ["Runs of main, from GitHub"])
        self.assertFalse({"GITHUB_TOKEN", "GH_TOKEN"} & jobs["benchmark"]["env"].keys())
        self.assertEqual(jobs["benchmark"]["env"]["ISOLATED"], "${{ inputs.pipeline_ref == '' && '1' || '' }}")
        self.assertIn('ISOLATED="$ISOLATED"', steps[at["Scale benchmark"]]["run"])
        # Whoever computes without being asked for something else has no network.
        open_steps = [s["name"] for s in steps if "make " in s.get("run", "") and "ci_offline.sh" not in s.get("shell", "")]
        self.assertEqual(open_steps, ["Generate Synthea data", "Scale benchmark", "Runs of main, from GitHub"])
        # The CI shows the same on a runner, before the one campaign.
        tried = next(s for s in yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["inputs"]["steps"] if "--write" in s.get("shell", ""))
        self.assertEqual(tried["shell"], "bash scripts/ci_offline.sh --without-docker --write data --read data/ci_inputs {0}")
        self.assertIn("ci_isolation.py step-without-docker --write data --read data/ci_inputs", tried["run"])
        # Every command of the benchmark goes through the isolation, or is Docker's or git's.
        text = (ROOT / "scripts/scale_benchmark.py").read_text()
        self.assertNotRegex(text, r"(?m)^(import|from) (duckdb|lakehouse|pyarrow|splink|scale_tables)")
        for call in re.findall(r"subprocess\.(?:run|Popen)\((.{0,20})", text):
            self.assertRegex(call, r'^(\["docker"|command, cwd=ROOT|cmd, cwd=cwd|marts, cwd=ROOT)', call)

    def test_a_step_of_the_benchmark(self):
        import scale_benchmark as scale
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "data/terminology").mkdir(parents=True)
            (root / "data/synthea").mkdir()
            for name in ("ndctext.zip", "ndctext.modified", "ndc_package.txt"):
                (root / "data/terminology" / name).touch()
            with patch.multiple(scale, DATA=root / "data", OUT=root / "data/scale", WRITES=[root / "data"]):
                command, result = scale.isolated("x", [sys.executable, "-c", "import sys; sys.exit(3)"], root, root / "data/scale/steps")
                given = scale.limits()
            self.assertEqual(command[:3], ["bash", str(ROOT / "scripts/ci_offline.sh"), "--without-docker"])
            self.assertEqual([Path(a).name for a in given if not a.startswith("--")], ["data", "synthea", "ndctext.modified", "ndctext.zip"])
            self.assertEqual(subprocess.run(["bash", command[-1]]).returncode, 3)      # the step itself, without the isolation
            measured = json.loads(result.read_text())
            self.assertEqual(measured["exit_code"], 3)
            self.assertGreater(measured["seconds"], 0)
            self.assertGreater(measured["peak_rss_kib"], 1000)

    def test_where_a_step_may_write(self):
        import ci_isolation
        line = "36 35 98:0 / {} {},noatime - {} /dev/x rw\n"
        text = line.format("/", "ro", "ext4") + line.format("/w/data", "rw", "ext4") + line.format("/proc", "rw", "proc") + line.format("/run", "rw", "tmpfs")
        self.assertEqual(ci_isolation.writable_mounts(text), {"/w/data", "/run"})
        self.assertEqual(ci_isolation.writable_mounts(text + line.format("/run", "ro", "tmpfs")), {"/w/data"})     # the last one covers

    def test_the_extensions_of_the_control(self):
        control = ci_inputs.PINS["control"]
        self.assertEqual(control["version"], campaign_gate.locked(ROOT / "scripts/scale_control.lock")["duckdb"])
        content = b"extension"
        packed = gzip.compress(content)
        pins = {"control": {**control, "files": {"a.duckdb_extension": [ci_inputs.digest(packed), ci_inputs.digest(content)]}}}
        with tempfile.TemporaryDirectory() as temp, patch.multiple(ci_inputs, PINS=pins, STORE=Path(temp) / "store", get=lambda url: (packed, None)):
            ci_inputs.take_control(True, [], Path(temp))
            placed = Path(temp) / f".duckdb/extensions/v{control['version']}/linux_amd64/a.duckdb_extension"
            self.assertEqual(placed.read_bytes(), content)
            pins["control"]["files"]["a.duckdb_extension"][1] = "0" * 64
            with self.assertRaisesRegex(ci_inputs.InputError, "another content"):
                ci_inputs.take_control(True, [], Path(temp))

    def test_two_campaigns_compared(self):
        import duckdb
        import scale_tables
        with tempfile.TemporaryDirectory() as temp:
            def side(name, link="'m1'", score="0.5", extra=""):
                target = Path(temp) / name
                target.mkdir()
                con = duckdb.connect()
                con.execute(f"CREATE TABLE pairs AS SELECT * FROM (VALUES ('c1', {link}, {score}::DOUBLE, 1), ('c2', 'm2', 0.9::DOUBLE, 2){extra}) t(card, member, p, _loaded_at)")
                con.execute(f"COPY pairs TO '{target}/gold.member_xref.parquet'")
                table = scale_tables.describe(con, "pairs") | {"sha256": scale_tables.hashlib.sha256((target / "gold.member_xref.parquet").read_bytes()).hexdigest()}
                (target / "tables.json").write_text(json.dumps({"duckdb": "x", "tables": {"gold.member_xref": table}}))
                return target
            base = side("base")
            same = scale_tables.compare(base, side("same"))
            self.assertEqual((same["summary"]["equal"], same["summary"]["other_differences"]), (1, []))
            close = scale_tables.compare(base, side("close", score="0.5000001"))["identity"]["gold.member_xref"]
            self.assertEqual((close["decisions_only_in_one"], close["scores"]["p"]["rows_that_differ"]), ([0, 0], 1))
            self.assertAlmostEqual(close["scores"]["p"]["greatest_difference"], 1e-7, 12)
            self.assertEqual(scale_tables.compare(base, side("other", link="'m9'"))["identity"]["gold.member_xref"]["decisions_only_in_one"], [1, 1])
            lost = scale_tables.compare(base, side("null", score="NULL"))["identity"]["gold.member_xref"]
            self.assertEqual(lost["scores"]["p"]["missing_in_one"], 1)
            more = scale_tables.compare(base, side("more", extra=", ('c3', 'm3', 0.1, 1)"))
            self.assertEqual((more["summary"]["other_differences"], more["identity"]["gold.member_xref"]["decisions_only_in_one"]), (["gold.member_xref"], [0, 1]))
            (base / "gold.member_xref.parquet").write_bytes(b"other")
            with self.assertRaises(SystemExit):
                scale_tables.compare(base, base)

    def test_the_validator_has_no_network(self):
        sys.path.insert(0, str(ROOT / "fhir"))
        import validate
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {"JAVA_HOME": temp, "HOME": temp}):
            (Path(temp) / ".fhir").mkdir()
            command = validate.isolation(Path("data/fhir_validation"), "n/a")
            for a, b in (("--network", "none"), ("--cap-drop", "ALL"), ("--pull", "never"), ("--security-opt", "no-new-privileges")):
                self.assertEqual(command[command.index(a) + 1], b)
            self.assertIn("--read-only", command)
            self.assertIn('"prohibitNetworkAccess": true', (Path(temp) / ".fhir/fhir-settings.json").read_text())
            with self.assertRaises(SystemExit):
                validate.isolation(Path("data/x"), "https://tx.example")
            with self.assertRaises(SystemExit):     # the right server, and no proxy to reach it
                validate.isolation(Path("data/x"), "https://tx.fhir.org")
            with patch.dict("os.environ", {"FHIR_TX_PROXY": temp}):
                asked = validate.isolation(Path("data/fhir_validation"), "https://tx.fhir.org")
            self.assertEqual(asked[asked.index("--network") + 1], "none")
            settings = json.loads((Path(temp) / ".fhir/fhir-settings.json").read_text())
            self.assertEqual([s["url"] for s in settings["servers"]], ["http://127.0.0.1:8080/r4"])

    def test_the_terminology_proxy(self):
        """Started after the way out is closed, tried, and only in the jobs that validate."""
        action = yaml.safe_load((ROOT / ".github/actions/stack/action.yml").read_text())["runs"]["steps"]
        names = [s.get("name", "") for s in action]
        step = action[names.index("Terminology proxy")]
        self.assertEqual(names.index("Terminology proxy"), names.index("Close the way out, and try it with stand-ins") + 1)
        self.assertEqual(set(re.findall(r"github\.job == '([a-z-]+)'", step["if"])), {"provider-api", "prior-auth", "validation"})
        self.assertLess(step["run"].index("start"), step["run"].index("check"))

    def test_our_images_install_only_locked_packages(self):
        self.assertIn("--no-deps --require-hashes --find-links /tmp/wheels/index.html -r /tmp/requirements.lock", (ROOT / "airflow/Dockerfile").read_text())
        self.assertRegex((ROOT / "python_base/install.sh").read_text(), r"--no-deps --no-compile --only-binary :all: \\\n\s+--require-hashes ")
        self.assertRegex((ROOT / "local_sandbox/Dockerfile").read_text(),
                         r"RUN bash /parts/install\.sh /parts/python\.tar\.gz /parts/requirements\.lock /out /tmp/wheels/index\.html\b")
        for path in ("fhir/gateway", "dashboard"):
            self.assertRegex((ROOT / path / "Dockerfile").read_text(),
                             r"RUN bash /parts/install\.sh /parts/python\.tar\.gz /parts/requirements\.lock /out /tmp/wheels/index\.html\b")
            locked = campaign_gate.locked(ROOT / path / "requirements.lock")
            lines = [l for l in (ROOT / path / "requirements.lock").read_text().splitlines() if l and not l.startswith("#")]
            self.assertEqual(len(lines), len(locked))
        wanted = dict(re.findall(r"^([\w-]+)==(\S+)$", (ROOT / "dashboard/requirements.txt").read_text(), re.M))
        self.assertEqual(wanted, {n: locked[n] for n in wanted})
        for path in ("legacy_db/Dockerfile", "legacy_db/build_postgres.sh", "fhir/hapi/Dockerfile", "fhir/gateway/Dockerfile", "dashboard/Dockerfile",
                     "local_sandbox/Dockerfile"):
            self.assertNotRegex((ROOT / path).read_text(), r"\bapt(-get)? |\bapk |curl |wget ", path)

    def test_the_published_files_are_only_airflows(self):
        """Its system is older than the builds made here need. Each line it changes is of a package built here, in the version of the lock."""
        text, locked = (ROOT / "airflow/Dockerfile").read_text(), campaign_gate.locked()
        changed = re.findall(r"s/\^([a-z-]+)==\.\*/([a-z-]+)==(\S+) --hash=sha256:[0-9a-f]{64}/", text)
        self.assertEqual([c[0] for c in changed], ["cffi", "duckdb"])
        for name, same, version in changed:
            self.assertEqual((same, version), (name, locked[name]))

    def test_dbts_page_is_apart(self):
        """Its libraries are nobody's to update here. What this project installs has no such page, and only the two targets that say so use the other."""
        docs, lock = campaign_gate.locked(ROOT / "dbt_docs/requirements.lock"), campaign_gate.locked()
        self.assertEqual(docs, {"dbt-core": lock["dbt-core"]})
        self.assertNotIn(re.search(r"sha256:(\w+)", (ROOT / "dbt_docs/requirements.lock").read_text())[1], (ROOT / "requirements.lock").read_text())
        listed = subprocess.run(["git", "ls-files", ".github", "scripts", "ingestion", "airflow", "fhir", "local_sandbox", "legacy_db", "dashboard", "docker-compose*.yml", "Makefile"],
                                cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        using = [p for p in listed if p != "scripts/test_ci_supply.py" and re.search(r"venv-docs|dbt_docs/requirements|docs (?:generate|serve)\b(?!`)", (ROOT / p).read_text(errors="ignore"))]
        self.assertEqual(using, ["Makefile"])
        rules = dict(re.findall(r"(?m)^([\w-]+):([^\n]*(?:\n\t[^\n]*)*)", (ROOT / "Makefile").read_text()))
        self.assertEqual({t for t, rule in rules.items() if "venv-docs" in rule or "docs-env" in rule}, {"docs-env", "docs", "docs-static"})
        self.assertIn("--host 127.0.0.1", rules["docs"])

    def test_the_images_that_run(self):
        """No shell but the databases', no package manager: on a base with a signed statement of its build, or HAPI's on Java's. No image runs as root."""
        attested = "cgr.dev/chainguard/glibc-dynamic@sha256:"
        for path in ("fhir/gateway", "legacy_db", "dashboard", "local_sandbox"):
            stages = re.findall(r"^FROM (\S+)(?: AS (\S+))?$", (ROOT / path / "Dockerfile").read_text(), re.M)
            self.assertTrue(any(image.startswith(attested) for image, _ in stages), path)
            origin = {name: image for image, name in stages}
            last = stages[-1][0]
            while last in origin:
                last = origin[last]
            self.assertTrue(last.startswith(attested), f"{path}: {last}")
        for path in ("fhir/hapi", "legacy_db", "dashboard", "local_sandbox"):
            self.assertRegex((ROOT / path / "Dockerfile").read_text(), r"(?m)^USER [1-9]\d*(:\d+)?$", path)

    def test_the_engine_brings_its_extensions(self):
        """Nothing of the project installs an extension or asks for one by a file."""
        for path in subprocess.run(["git", "ls-files", "ingestion/*.py", "scripts/*.py", "dashboard/*.py", "dbt/*.yml", "dbt/models", "fhir/*.py"],
                                   cwd=ROOT, capture_output=True, text=True, check=True).stdout.split():
            if Path(path).name != "test_ci_supply.py":
                self.assertNotRegex((ROOT / path).read_text(), r"\bINSTALL (ducklake|postgres|\{)|(?m:^\s+extensions:)", path)
        # Nor does a step of the CI, in any spelling: without a way out it would stop there.
        steps = [(ROOT / ".github/workflows/ci.yml"), *(ROOT / ".github/actions").glob("*/action.yml"), ROOT / "Makefile"]
        for path in steps:
            self.assertNotRegex(path.read_text(), r"\bINSTALL\b", path)
        self.assertIn("security/rebuilds/installed.py extensions", steps[0].read_text())
        sys.path.insert(0, str(ROOT / "security/rebuilds"))
        import installed
        self.assertEqual(installed.extensions(), {"ducklake": "STATICALLY_LINKED", "postgres_scanner": "STATICALLY_LINKED"})
        self.assertEqual(json.loads((ROOT / "security/baseline.json").read_text())["baseline"]["extensions"], [])

    def test_one_exact_python_everywhere(self):
        """The Python that runs the pipeline on GitHub has the version of the one in this project's images."""
        ours = set(re.findall(r"cpython-(3\.\d+\.\d+)", (ROOT / "fhir/gateway/Dockerfile").read_text() + (ROOT / "dashboard/Dockerfile").read_text()))
        self.assertEqual(len(ours), 1)
        workflows = "".join(p.read_text() for p in (ROOT / ".github").glob("**/*.yml"))
        self.assertNotRegex(workflows, r"actions/setup-python|python-version:")
        # Whoever installs packages or runs a script of the project asks for it first.
        for path in ("scale", "perf", "inferno", "ducklake-stress", "quality-history"):
            text = (ROOT / f".github/workflows/{path}.yml").read_text()
            for job in re.split(r"(?m)^  (?=[a-z-]+:$)", text.split("\njobs:\n")[1])[1:]:
                if use := re.search(r"\bpip install|\bpython3? |\bmake ", job):
                    self.assertRegex(job[:use.start()], r"uses: \./\.github/actions/(python|stack)\b", path)
        stack = (ROOT / ".github/actions/stack/action.yml").read_text()
        self.assertLess(stack.index("uses: ./.github/actions/python"), stack.index("uses: ./.github/actions/wheels"))

    def test_the_python_of_a_job_is_the_file_with_that_digest(self):
        """python_base/runner.sh, with a `curl` that gives another file: nothing is put in the PATH."""
        address = re.search(r"https:\S*cpython-\S+", (ROOT / "fhir/gateway/Dockerfile").read_text())[0]
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp, "bin")
            tools.mkdir()
            (tools / "curl").write_text('#!/bin/sh\necho "$@" > "$SAID"\nwhile [ "$1" != --output ]; do shift; done\necho other > "$2"\n')
            (tools / "curl").chmod(0o755)
            env = {"PATH": f"{tools}:/usr/bin:/bin", "RUNNER_TEMP": tmp, "GITHUB_PATH": f"{tmp}/path", "SAID": f"{tmp}/said"}
            done = subprocess.run(["bash", str(ROOT / "python_base/runner.sh")], env=env, capture_output=True, text=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("FAILED", done.stdout)
            self.assertIn(address, Path(tmp, "said").read_text())
            self.assertFalse(Path(tmp, "path").exists() or Path(tmp, "python").exists())

    def test_our_images_take_files_only_by_digest(self):
        """What a Dockerfile brings in: a download with its checksum, another image by digest or one of its own stages."""
        for path in ("fhir/hapi", "fhir/gateway", "legacy_db", "dashboard", "airflow", "local_sandbox"):
            text = re.sub(r"\\\n\s*", "", (ROOT / path / "Dockerfile").read_text())
            stages = set(re.findall(r"^FROM \S+ AS (\S+)", text, re.M))
            for options in re.findall(r"^ADD (.*)$", text, re.M):
                self.assertRegex(options, r"^--checksum=sha256:[0-9a-f]{64} https://", path)
            for image in re.findall(r"^COPY --from=(\S+)", text, re.M):
                # `wheels` is data/wheels: this project's own builds, and pip checks each one with the lock's digest.
                own = image == "wheels" and "/tmp/wheels/index.html" in text
                # `postgres` is the image of this project's databases, by the Compose file: libpq.
                own = own or image == "postgres" and COMPOSE["fhir-gateway"]["build"]["additional_contexts"]["postgres"] == "service:lakehouse-catalog"
                self.assertTrue(own or image in stages or re.search(r"@sha256:[0-9a-f]{64}$", image), f"{path}: {image}")

    def package(self, path, files, removed=("testpage",), again=False):
        """The server's package in little: its files, a library and a file to take out, and its own lists."""
        libraries = {f"WEB-INF/lib/{name}-1.0.jar": self.jar({f"{name}/Gone.class": self.compiled(f"{name}/Gone")}) for name in removed}
        files = {**{k: v for k, v in files.items() if not k.endswith(".jar")}, "js/page.js": b"x", **libraries, **{k: v for k, v in files.items() if k.endswith(".jar")}}
        listed = [f for f in files if f.endswith(".jar")]
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("META-INF/MANIFEST.MF", f"Main-Class: x\r\nBuild-Time: {'later' if again else 'now'}\r\n")
            z.writestr("WEB-INF/classpath.idx", "".join(f'- "{f}"\n' for f in listed))
            z.writestr("WEB-INF/layers.idx", "".join(f'  - "{f}"\n' for f in listed if "SNAPSHOT" in f))
            for name, data in reversed(files.items()) if again else files.items():
                z.writestr(name, data, zipfile.ZIP_STORED if name.endswith(".jar") else zipfile.ZIP_DEFLATED)

    @staticmethod
    def jar(files):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        return out.getvalue()

    @staticmethod
    def compiled(*names):       # as a compiled class begins: its constants
        return b"\xca\xfe\xba\xbe\0\0\0A" + (len(names) + 2).to_bytes(2, "big") + b"\x03\0\0\0\0" + b"".join(
            b"\x01" + len(n).to_bytes(2, "big") + n.encode() for n in names)

    def server_parts(self, **change):
        sys.path.insert(0, str(ROOT / "fhir/hapi"))
        import replace_libraries
        values = {"REMOVED_LIBRARIES": {"testpage"}, "REMOVED_FILES": ("js/",), "UNUSED": {}, "UNCALLED": {}, **change}
        patched = patch.multiple(replace_libraries, **values)
        patched.start()
        self.addCleanup(patched.stop)
        return replace_libraries

    def test_the_server_gets_only_the_libraries_named(self):
        """fhir/hapi: each library replaces one other version of itself, uncompressed; two parts go; the rest of the package stays."""
        r = self.server_parts()
        with tempfile.TemporaryDirectory() as temp:
            war, new, again, jar = (Path(temp, n) for n in ("a.war", "b.war", "c.war", "part-core-10.1.63.jar"))
            jar.write_bytes(self.jar({"new.txt": b"new"}))
            other = self.jar({"other.txt": b"other"})
            files = {"WEB-INF/classes/a.txt": b"a", "WEB-INF/lib/part-core-10.1.59.jar": self.jar({"old.txt": b"old"}), "WEB-INF/lib/part-core-extra-10.1.59.jar": other}
            self.package(war, files)
            r.replace(war, new, [jar])
            with zipfile.ZipFile(new) as z:
                self.assertEqual({i.filename: (z.read(i), i.compress_type) for i in z.infolist() if not i.is_dir()}, {
                    "META-INF/MANIFEST.MF": (b"Main-Class: x\r\n", zipfile.ZIP_DEFLATED), "WEB-INF/classes/a.txt": (b"a", zipfile.ZIP_DEFLATED),
                    "WEB-INF/lib/part-core-10.1.63.jar": (jar.read_bytes(), zipfile.ZIP_STORED),
                    "WEB-INF/lib/part-core-extra-10.1.59.jar": (other, zipfile.ZIP_STORED), "WEB-INF/layers.idx": (b"", zipfile.ZIP_DEFLATED),
                    "WEB-INF/classpath.idx": (b'- "WEB-INF/lib/part-core-10.1.63.jar"\n- "WEB-INF/lib/part-core-extra-10.1.59.jar"\n', zipfile.ZIP_DEFLATED)})
                # The loader finds its directories by their own entries.
                self.assertLessEqual({"WEB-INF/", "WEB-INF/lib/", "WEB-INF/classes/"}, {i.filename for i in z.infolist() if i.is_dir()})
            # When and in what order it was packed leaves nothing in the result.
            self.package(war, files, again=True)
            r.replace(war, again, [jar])
            self.assertEqual(new.read_bytes(), again.read_bytes())
            for wrong in ("part-core-10.1.59.jar", "absent-1.0.jar"):
                Path(temp, wrong).write_bytes(b"x")
                with self.assertRaises(SystemExit):
                    r.replace(war, new, [Path(temp, wrong)])
            # A part that is to be taken out and is not there any more: the list has to be looked at again.
            self.package(war, files, removed=())
            with self.assertRaises(SystemExit):
                r.replace(war, new, [jar])

    def test_classes_that_nothing_uses_are_taken_out(self):
        """fhir/hapi: the listed classes leave their library, and if anything else names one there is no new package."""
        r = self.server_parts(UNUSED={"part": {"lib/gone/": ("lib/Maker",)}}, UNCALLED={"lib/Builder": "lib/"})
        part = self.jar({"lib/gone/View.class": self.compiled("lib/gone/View"), "lib/Maker.class": self.compiled("()Llib/gone/View;"),
                         "lib/Kept.class": self.compiled("lib/Kept")})
        with tempfile.TemporaryDirectory() as temp:
            old, new = Path(temp, "a.war"), Path(temp, "b.war")
            for other, problems in (("lib/Kept", 0), ("[Llib/gone/View;", 1), ("lib/Builder", 1), ("testpage/Gone", 1)):
                self.package(old, {"WEB-INF/lib/part-1.0.jar": part, "WEB-INF/classes/app/Main.class": self.compiled(other)})
                r.replace(old, new, [])
                with zipfile.ZipFile(io.BytesIO(zipfile.ZipFile(new).read("WEB-INF/lib/part-1.0.jar"))) as jar:
                    self.assertEqual(jar.namelist(), ["lib/Maker.class", "lib/Kept.class"])
                self.assertEqual(len(r.still_named(new, old)), problems, other)
            with patch.object(r, "UNUSED", {"part": {"lib/absent/": ()}}), self.assertRaises(SystemExit):
                r.replace(old, new, [])


class Baseline(unittest.TestCase):
    """security/baseline.json: what is in, what is apart and what is left out, and that nothing gets in by another door."""
    def setUp(self):
        self.scope = json.loads((ROOT / "security/baseline.json").read_text())
        self.core, self.apart = self.scope["baseline"], self.scope["optional"] + self.scope["experimental"]
        self.out = [s for o in self.scope["left_out"] for s in o["services"]]

    def test_every_service_and_lock_has_one_place(self):
        self.assertEqual(sorted(self.core["services"] + [s for a in self.apart for s in a["services"]] + self.out), sorted(COMPOSE))
        self.assertEqual(sorted(self.scope["locks"] + [o["lock"] for o in self.scope["left_out"] if "lock" in o]), sorted(str(p.relative_to(ROOT)) for p in ROOT.glob("**/requirements.lock")
                                                             if not {"data", ".venv"} & set(p.relative_to(ROOT).parts)))
        self.assertEqual(sorted(self.core["locks"] + [l for a in self.apart for l in a["locks"]]), sorted(self.scope["locks"]))

    def test_the_baseline_needs_nothing_that_is_apart(self):
        for name in self.core["services"]:
            self.assertNotIn("profiles", COMPOSE[name], name)
            self.assertLessEqual(set(COMPOSE[name].get("depends_on", [])), set(self.core["services"]), name)
        for part in [*self.apart, *self.scope["left_out"]]:
            for name in part["services"]:
                self.assertEqual(COMPOSE[name].get("profiles"), [part["profile"]], name)
        for part in self.apart:
            for name in part["services"]:
                self.assertFalse(set(COMPOSE[name].get("depends_on", [])) & set(self.out), f"{name} needs something left out")

    def test_the_pipeline_does_not_need_the_dashboards_packages(self):
        """Not in its lock, and imported by none of its programs: the dashboard's own are the exception."""
        only = campaign_gate.locked(ROOT / "dashboard/requirements.lock").keys() - campaign_gate.locked().keys()
        self.assertLessEqual({"numpy", "pandas", "streamlit"}, only)
        files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        for path in files:
            if not path.startswith("dashboard/"):
                tree = ast.parse((ROOT / path).read_text())
                names = {n.split(".")[0] for x in ast.walk(tree) for n in ([a.name for a in x.names] if isinstance(x, ast.Import) else
                                                                           [x.module or ""] if isinstance(x, ast.ImportFrom) and not x.level else [])}
                self.assertFalse(names & {"numpy", "pandas", "streamlit", "altair"}, path)

    def test_what_is_experimental_is_still_tested(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text() + (ROOT / ".github/actions/stack/action.yml").read_text()
        for part in self.scope["experimental"]:
            self.assertTrue(part["tested_by"] and part["reason"] and part["to_enter"])
            for target in part["tested_by"]:
                self.assertRegex(workflow, rf"(?m)make (?:[\w-]+ )*{target}\b", target)

    def test_nothing_automatic_builds_or_starts_it(self):
        for path in [*(ROOT / ".github").rglob("*.yml"), ROOT / "scripts/ci_images.sh", ROOT / "scripts/scale_benchmark.py"]:
            self.assertNotRegex(path.read_text(), r"(?i)profile[= ]+airflow|airflow-up|airflow/Dockerfile|payer-airflow", path.name)
        calls = [l for l in (ROOT / "Makefile").read_text().splitlines() if "airflow" in l and l.startswith("\t")]
        self.assertTrue(all("--profile airflow" in l for l in calls))
        self.assertNotRegex((ROOT / "Makefile").read_text(), r"(?m)^(?!airflow)[\w-]+:.*\bairflow-up\b(?!.*##)(?<!PHONY)")


class Rebuilds(unittest.TestCase):
    """security/rebuilds: what this project builds itself is what the lock files name, and nothing else is taken."""
    def setUp(self):
        sys.path.insert(0, str(ROOT / "security/rebuilds"))
        import rebuild
        self.rebuild, self.wheels = rebuild, rebuild.manifest()

    def test_the_locks_name_the_rebuilt_files(self):
        for path in json.loads((ROOT / "security/baseline.json").read_text())["locks"]:
            for name, digest in re.findall(r"^([a-z0-9-]+)==\S+ --hash=sha256:([0-9a-f]{64})$", (ROOT / path).read_text(), re.M):
                if name in self.wheels:
                    self.assertEqual(digest, self.wheels[name]["sha256"], f"{path}: {name}")
        self.assertLessEqual(set(self.wheels), set(campaign_gate.locked()))
        for name, wheel in self.wheels.items():
            self.assertEqual(wheel["file"].split("-")[1], campaign_gate.locked()[name])
            self.assertTrue(wheel["license"])

    def test_what_is_installed_is_compared_with_what_was_built(self):
        import installed
        packages = {"a": {"a/x.py": "1", "a/_a.so": "2"}, "b": {"b.py": "3"}}
        self.assertEqual(installed.compare(packages, {"a/x.py": "1", "a/_a.so": "2"}), (["a"], []))
        self.assertEqual(installed.compare(packages, {"a/x.py": "1", "a/_a.so": "9"}), (["a"], ["a: a/_a.so is another file"]))
        self.assertEqual(installed.compare(packages, {"a/x.py": "1"}), (["a"], ["a: a/_a.so is missing"]))
        self.assertEqual(installed.compare(packages, {}), ([], ["none of the packages built here is there"]))
        text = [(ROOT / p).read_text() for p in (".github/actions/stack/action.yml", ".github/workflows/ci.yml")]
        self.assertLess(text[0].index("pip install --no-deps"), text[0].index("security/rebuilds/installed.py"))
        for image in ("payer-fhir-python:local", "payer-quality-dashboard"):
            self.assertRegex(text[1], rf"installed\.py image .*{image}")

    def test_every_input_has_a_digest_and_an_origin(self):
        self.assertRegex(self.rebuild.INPUTS["image"], r"@sha256:[0-9a-f]{64}$")
        for name, item in self.rebuild.INPUTS["files"].items():
            self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$", name)
            self.assertTrue(item.get("url", "").startswith("https://") or re.fullmatch(r"[\w-]+==[\w.]+", item["pypi"]), name)
        self.assertEqual(set(self.wheels), set(self.rebuild.PACKAGES))
        # Each input is for some build, and each build has its own source first.
        used = {n for p in self.rebuild.PACKAGES + self.rebuild.PROOFS for n in self.rebuild.needs(p)}
        self.assertEqual(used, set(self.rebuild.INPUTS["files"]))
        for package in self.rebuild.PACKAGES + self.rebuild.PROOFS:
            self.assertEqual(self.rebuild.needs(package)[0], package)
        # The three that are only compared with the published files are those that the FHIR servers' image takes.
        self.assertRegex(self.rebuild.INPUTS["proofs"]["tomcat"]["image"], r"@sha256:[0-9a-f]{64}$")
        version = re.search(r"apache-tomcat-([\d.]+)-src", self.rebuild.INPUTS["files"]["tomcat"]["file"])[1]
        self.assertEqual(len(re.findall(rf"tomcat-embed-(?:core|el|websocket)-{re.escape(version)}\.jar", (ROOT / "fhir/hapi/Dockerfile").read_text())), 3)

    def test_what_is_left_out_of_a_package(self):
        """Exactly what is listed, each path with its reason, the notices kept, and the result says whose it is."""
        import leave_out
        self.assertEqual(set(self.rebuild.INPUTS["left_out"]), {"dbt-core", "splink"})
        for package in self.rebuild.INPUTS["left_out"]:
            paths = leave_out.listed(package)
            self.assertTrue(paths and all(paths.values()))
            self.assertFalse([p for p in paths if re.search(r"(?i)licen[cs]e|notice|\.py$|\.json$", p)], "neither notices nor code of the package")
            self.assertEqual(leave_out.remaining(paths), sorted(paths), "only files for a browser or for Java")
            self.assertIn(f"-{leave_out.BUILD}-", self.wheels[package]["file"])
        self.assertEqual(leave_out.remaining(["a.py", "x/y.JS", "x/d3@7.8.5", "a@b/c.json", "LICENSE", "p.jar"]), ["p.jar", "x/d3@7.8.5", "x/y.JS"])
        with tempfile.TemporaryDirectory() as temp, patch.object(leave_out, "listed", return_value={"p/a.js": "why"}):
            top = Path(temp)
            (top / "p").mkdir()
            with self.assertRaises(FileNotFoundError):      # what is listed has to be there
                leave_out.source("x", top)
            for name in ("a.js", "code.py", "LICENSE"):
                (top / "p" / name).write_text("x")
            leave_out.source("x", top)
            self.assertEqual(sorted(p.name for p in (top / "p").iterdir()), ["LICENSE", "code.py"])
            for name in ("a.js", "new.html"):
                (top / "p" / name).write_text("x")
            with self.assertRaisesRegex(SystemExit, "new.html"):
                leave_out.source("x", top)

    def test_the_record_of_a_package_is_checked(self):
        import base64
        import leave_out

        def check(files, rows=None):
            def row(n, d):
                return f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(d).digest()).rstrip(b'=').decode()},{len(d)}"
            record = "\n".join([*(rows or [row(n, d) for n, d in files.items()]), "p.dist-info/RECORD,,"])
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                for n, d in (files | {"p.dist-info/RECORD": record.encode()}).items():
                    z.writestr(n, d)
            leave_out.check(zipfile.ZipFile(out))
        check({"p.py": b"x"})
        for files, rows, why in (({"p.py": b"x"}, ["p.py,sha256=AAAA,1"], "not what RECORD says"), ({"p.py": b"x", "q.py": b"y"}, ["p.py,,"], "differ"), ({"p.js": b"x"}, None, "stayed")):
            with self.assertRaisesRegex(SystemExit, why):
                check(files, rows)

    def test_the_build_has_no_network(self):
        with patch.object(subprocess, "run") as run, tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(SystemExit):     # no wheel came out
                self.rebuild.build("cffi", Path(temp), Path(temp, "out"), "/tmp/build")
        command = run.call_args[0][0]
        self.assertEqual(command[:4], ["docker", "run", "--rm", "--network=none"])
        self.assertIn("--cap-drop=ALL", command)
        self.assertIn("--read-only", command)

    def test_a_file_with_another_digest_is_built_again_and_a_wrong_build_is_not_used(self):
        with tempfile.TemporaryDirectory() as temp:
            target, made = Path(temp, "wheels"), Path(temp, "made.whl")
            target.mkdir()
            made.write_bytes(b"another file")
            wheel = self.wheels["cffi"]
            (target / wheel["file"]).write_bytes(b"changed in the cache")
            self.assertEqual(set(self.rebuild.missing(target, self.wheels)), set(self.wheels))
            with patch.object(self.rebuild, "DATA", Path(temp)), patch.object(self.rebuild, "fetch"), \
                 patch.object(self.rebuild, "build", return_value=[made]):
                self.assertEqual(self.rebuild.ensure(target), 1)
            self.assertFalse((target / made.name).exists())
            # Only what the manifest names stays for pip to find.
            good = {"x": {"file": "x-1-py3-none-any.whl", "sha256": hashlib.sha256(b"x").hexdigest()}}
            (target / "x-1-py3-none-any.whl").write_bytes(b"x")
            with patch.object(self.rebuild, "manifest", return_value=good):
                self.assertEqual(self.rebuild.ensure(target), 0)
            self.assertEqual(sorted(p.name for p in target.iterdir()), ["index.html", "x-1-py3-none-any.whl"])
            # Without its digest in the link, pip would prefer PyPI's file and then refuse it.
            self.assertIn(f'href="x-1-py3-none-any.whl#sha256={good["x"]["sha256"]}"', (target / "index.html").read_text())

    def test_a_download_with_another_digest(self):
        with patch.object(self.rebuild.urllib.request, "urlopen") as opened:
            opened.return_value.__enter__.return_value.read.return_value = b"wrong"
            with self.assertRaises(SystemExit):
                self.rebuild.download("https://files.example.invalid/x", "0" * 64)

    def test_the_place_of_the_build_is_the_only_difference_forgiven(self):
        with tempfile.TemporaryDirectory() as temp:
            def wheel(name, place, code):
                with zipfile.ZipFile(Path(temp, name), "w") as z:
                    z.writestr("p/code.so", code)
                    z.writestr("p-1.dist-info/sboms/p.json", f"built in {place}")
                    z.writestr("p-1.dist-info/RECORD", name)
                return self.rebuild.members(Path(temp, name), place)
            self.assertEqual(wheel("a", "/one", b"same"), wheel("b", "/another", b"same"))
            self.assertNotEqual(wheel("a", "/one", b"same"), wheel("b", "/another", b"other"))


class Repeat(unittest.TestCase):
    """The compiler's fold over the levels of `repeat`: pre-order, the bound on the levels, and nesting that does not grow."""
    def test_order_and_bound(self):
        import duckdb
        sys.path.insert(0, str(ROOT / "fhir"))
        from sof_duckdb import compiler
        def chain(depth):
            return {"linkId": f"d{depth}", **({"item": [chain(depth - 1)]} if depth else {})}
        trees = [{"item": [{"linkId": "1", "item": [{"linkId": "1.1", "item": [{"linkId": "1.1.1"}]}, {"linkId": "1.2"}],
                            "answer": [{"item": [{"linkId": "1.a"}]}]}, {"linkId": "2"}]}, {"item": [chain(14)]}, {}]
        con = duckdb.connect()
        con.execute("CREATE TABLE r (resource JSON)")
        for i, tree in enumerate(trees):
            con.execute("INSERT INTO r VALUES (?)", [json.dumps({"resourceType": "Questionnaire", "id": str(i), **tree})])
        def ids(paths):
            sql = compiler.compile_view({"resource": "Questionnaire", "select": [{"repeat": paths, "column": [{"name": "l", "path": "linkId"}]}]}, "r", typed=False)
            return [json.loads(x) for x, in con.execute(sql).fetchall()], sql
        deep = [f"d{14 - i}" for i in range(compiler.REPEAT_DEPTH)]
        self.assertEqual(ids(["item"])[0], ["1", "1.1", "1.1.1", "1.2", "2", *deep])
        self.assertEqual(ids(["item", "answer.item"])[0], ["1", "1.1", "1.1.1", "1.2", "1.a", "2", *deep])
        with patch.object(compiler, "REPEAT_DEPTH", 3):
            self.assertEqual(ids(["item"])[1].count("lambda"), sql_lambdas := ids(["item"])[1].count("lambda"))
        self.assertEqual(ids(["item"])[1].count("lambda"), sql_lambdas)


class Results(unittest.TestCase):
    """In DuckDB 2.0 a result that was not read to its end blocks the next relation or registration of its
    connection. fetchone() leaves one like that, so the scripts read all of a DuckDB result."""
    def offending(self, source: str) -> list[int]:
        found = []
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "fetchone":
                call = node.func.value
                while isinstance(call, (ast.Call, ast.Attribute)):
                    call = call.func if isinstance(call, ast.Call) else call.value
                if not (isinstance(call, ast.Name) and call.id in POSTGRES_NAMES):
                    found.append(node.lineno)
        return found

    def test_what_is_found(self):
        self.assertEqual(self.offending("con.execute('x').fetchone()\nself.con.sql('x').fetchone()\npg.execute('x').fetchone()\n"), [1, 2])

    def test_no_script_leaves_a_result_unread(self):
        for path in subprocess.run(["git", "ls-files", "ingestion/*.py", "scripts/*.py", "fhir/*.py", "perf/*.py", "dashboard/*.py",
                                    "spikes/inferno/*.py", "dbt/*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split():
            source = (ROOT / path).read_text()
            if not path.startswith(("fhir/gateway/", "fhir/auth/")) and re.search(r"^\s*(?:import|from) (?:duckdb|lakehouse)\b", source, re.M):
                self.assertEqual(self.offending(source), [], path)


if __name__ == "__main__":
    unittest.main()
