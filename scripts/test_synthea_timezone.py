"""Offline tests of the Synthea generation (item 13.2): its time zone, and that it never replaces data.

Copies of the scripts run in a temporary project with a `java` that hands the question about its
settings to the real Java and only records the call that would run the generator: no JAR runs, and
the real data/ is neither read nor written."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
JAVA = shutil.which("java")
STAND_IN = """#!/usr/bin/env bash
case " $* " in
  *" -XshowSettings:properties "*) exec "$REAL_JAVA" "$@" ;;
esac
printf '%s\\n' "TZ=$TZ" "$@" > "$CALL"
[ "${GENERATOR:-}" = fails ] && exit 3
for arg in "$@"; do
  case "$arg" in --exporter.baseDirectory=*) out="${arg#*=}" ;; esac
done
mkdir -p "$out/fhir" "$out/metadata"
[ "${GENERATOR:-}" = "writes nothing" ] && exit 0
for type in Patient Claim Location.1 Organization.1 Practitioner.1 PractitionerRole.1; do
  seq 500 | sed "s/.*/{'resourceType': '${type%.1}', 'id': '&'}/" | tr "'" '"' > "$out/fhir/$type.ndjson"
done
echo '{"parameter": [{"name": "input", "part": [{"name": "type", "valueString": "Patient"}]},
                     {"name": "input", "part": [{"name": "type", "valueString": "Claim"}]}]}' > "$out/fhir/parameters.json"
echo '{"patientCount": 500, "seed": 42, "clinicianSeed": 42, "referenceTime": "20260928", "endTime": "20260928"}' \
  > "$out/metadata/run.json"
case "${GENERATOR:-}" in
  "cuts a file") truncate -s -5 "$out/fhir/Claim.ndjson" ;;
  "empties a file") : > "$out/fhir/Claim.ndjson" ;;
  "loses a type") rm "$out/fhir/Claim.ndjson" ;;
  "loses the providers") rm "$out/fhir/Practitioner.1.ndjson" ;;
  "loses patients") sed -i 1d "$out/fhir/Patient.ndjson" ;;
  "leaves no record") rm "$out/metadata/run.json" ;;
  "leaves no list") rm "$out/fhir/parameters.json" ;;
  "mixes types") sed -i '1s/Claim/Patient/' "$out/fhir/Claim.ndjson" ;;
  "writes garbage") echo '{"resourceType": "Claim"' >> "$out/fhir/Claim.ndjson" ;;
  "uses another seed") sed -i 's/"seed": 42/"seed": 7/' "$out/metadata/run.json" ;;
esac
if [ -n "${FILL_MEANWHILE:-}" ]; then mkdir -p "$FILL_MEANWHILE"; echo other > "$FILL_MEANWHILE/other"; fi
exit 0
"""

sys.path.insert(0, str(ROOT / "scripts"))


@unittest.skipIf(JAVA is None, "java not found")
class SyntheaTimezoneTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        self.root, self.call = self.top / "project", self.top / "generator-call.txt"
        for d in ("project/tools", "project/scripts", "bin"):
            (self.top / d).mkdir(parents=True)
        for name in ("generate_synthea.sh", "check_synthea_output.py"):
            shutil.copy(ROOT / "scripts" / name, self.root / "scripts" / name)
        (self.root / "tools/synthea-with-dependencies-v4.0.0.jar").write_text("not a JAR")
        java = self.top / "bin/java"
        java.write_text(STAND_IN)
        java.chmod(0o755)
        self.data = self.root / "data/synthea"

    def fill_dataset(self):
        (self.data / "fhir").mkdir(parents=True)
        (self.data / "fhir/Patient.ndjson").write_text('{"historical": true}\n')

    def tree(self):
        """Every path under the temporary directory, with its content: what a run may not change."""
        return {str(p.relative_to(self.top)): os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None
                for p in self.top.rglob("*")}

    def run_script(self, output=None, cwd=None, script=None, **env):
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("TZ", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "GENERATION_TIMEZONE",
                              "SYNTHEA_OUTPUT_DIR")}
        clean |= {"PATH": f"{self.top / 'bin'}:{clean['PATH']}", "REAL_JAVA": JAVA, "SYNTHEA_SHA256": "",
                  "CALL": str(self.call)} | env
        if output is not None:
            clean["SYNTHEA_OUTPUT_DIR"] = str(output)
        return subprocess.run(["bash", str(script or self.root / "scripts/generate_synthea.sh")], cwd=cwd or self.root,
                              env=clean, capture_output=True, text=True)

    def check_generated(self, where=None, **options):
        done = self.run_script(**options)
        self.assertEqual(done.returncode, 0, done.stderr)
        where = where or self.data
        call = self.call.read_text().splitlines()
        self.assertEqual(call[0], "TZ=UTC")
        self.assertLess(call.index("-Duser.timezone=UTC"), call.index("-jar"))
        # The option has to come after the file, which sets the same key.
        self.assertGreater(next(i for i, a in enumerate(call) if a.startswith("--exporter.baseDirectory=")), call.index("-c"))
        self.assertEqual(len((where / "fhir/Patient.ndjson").read_text().splitlines()), 500)
        self.assertEqual(list(where.parent.glob("*.partial.*")), [])
        settings = json.loads((where / "settings.json").read_text())
        self.assertEqual(settings["timezone"], "UTC")
        return settings

    def check_refused(self, message, generator_called=False, **options):
        before = self.tree()
        done = self.run_script(**options)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(message, done.stderr)
        self.assertEqual(self.call.exists(), generator_called)
        self.call.unlink(missing_ok=True)
        self.assertEqual(self.tree(), before)

    # --- Time zone

    def test_machine_in_another_zone(self):
        for zone in ("America/Sao_Paulo", "Asia/Tokyo", "UTC"):
            with self.subTest(zone=zone):
                self.check_generated(self.top / zone, output=self.top / zone, TZ=zone)

    def test_other_ways_to_set_the_zone_do_not_win(self):
        for name in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"):
            with self.subTest(variable=name):
                self.check_generated(self.top / name, output=self.top / name,
                                     **{name: "-Duser.timezone=America/Sao_Paulo"})
        self.check_generated(GENERATION_TIMEZONE="America/Sao_Paulo")

    def test_zone_forced_from_outside_stops(self):
        self.data.mkdir(parents=True)
        self.check_refused("America/Sao_Paulo", _JAVA_OPTIONS="-Duser.timezone=America/Sao_Paulo")

    def test_settings_keep_the_earlier_fields(self):
        settings = self.check_generated()
        self.assertEqual(set(settings), {"version", "jar_sha256", "population", "seed", "clinician_seed",
                                         "reference_date", "end_date", "state", "city", "timezone"})

    # --- Existing data

    def test_new_or_empty_directory(self):
        self.check_generated()                                          # the default, in a new project
        self.check_generated(self.top / "a b/new", output=self.top / "a b/new")
        (self.top / "empty").mkdir()
        self.check_generated(self.top / "empty", output=self.top / "empty")
        (self.top / "link").symlink_to(self.top / "target")
        self.check_generated(self.top / "target", output=self.top / "link")
        self.assertTrue((self.top / "link").is_symlink())
        self.check_generated(self.top / "relative", output="../relative", cwd=self.top / "bin")

    def test_second_run_is_refused(self):
        self.check_generated()
        self.call.unlink()
        self.check_refused("existing dataset")

    def test_directory_with_content(self):
        for name in ("file", ".hidden"):
            (self.top / name.strip(".")).mkdir()
            (self.top / name.strip(".") / name).write_text("x")
            self.check_refused("not empty", output=self.top / name.strip("."))
        self.check_refused("not a directory", output=self.top / "bin/java")

    @unittest.skipIf(os.geteuid() == 0, "root can list any directory")
    def test_directory_that_cannot_be_listed(self):
        closed = self.top / "closed"
        closed.mkdir()
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        done = self.run_script(output=closed)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not empty", done.stderr)

    def test_dataset_by_any_path(self):
        self.fill_dataset()
        (self.top / "link").symlink_to(self.data)
        (self.top / "link-to-data").symlink_to(self.root / "data")
        (self.top / "link-to-link").symlink_to(self.top / "link")
        (self.data / "empty").mkdir()
        paths = {"default": None, "absolute": self.data, "slash": f"{self.data}/", "dots": f"{self.data}/fhir/..",
                 "relative": "data/synthea", "relative dots": "./scripts/../data//synthea/.", "link": self.top / "link",
                 "link to link": self.top / "link-to-link", "through a linked parent": self.top / "link-to-data/synthea",
                 "new inside": self.data / "new", "empty inside": self.data / "empty", "inside a link": self.top / "link/new",
                 "deep inside": self.data / "a/b/c", "around": self.root / "data", "project": self.root, "root": "/"}
        for name, path in paths.items():
            with self.subTest(path=name):
                self.check_refused("Nothing was deleted", output=path)
        self.check_refused("Nothing was deleted", output="synthea", cwd=self.root / "data")
        self.check_refused("or contains, the existing dataset", output=self.root / "data")

    def test_dataset_behind_a_link(self):
        self.fill_dataset()
        self.data.rename(self.top / "elsewhere")
        self.data.symlink_to(self.top / "elsewhere")
        for path in (None, self.top / "elsewhere", self.top / "elsewhere/new"):
            with self.subTest(path=path):
                self.check_refused("existing dataset", output=path)

    def test_script_called_through_a_link(self):
        self.fill_dataset()
        (self.top / "project-link").symlink_to(self.root)
        self.check_refused("existing dataset", script=self.top / "project-link/scripts/generate_synthea.sh")

    def test_neighbour_of_the_dataset_is_not_the_dataset(self):
        self.fill_dataset()
        before = self.tree()
        self.check_generated(self.root / "data/synthea-utc", output=self.root / "data/synthea-utc")
        after = self.tree()
        self.assertEqual({k: after[k] for k in before}, before)

    def test_failures_leave_everything_as_it_was(self):
        self.fill_dataset()
        new = self.top / "new"
        self.check_refused("Checksum mismatch", output=new, SYNTHEA_SHA256="0" * 64)
        self.check_refused("America/Sao_Paulo", output=new, _JAVA_OPTIONS="-Duser.timezone=America/Sao_Paulo")
        self.check_refused("", output=new, generator_called=True, GENERATOR="fails")
        self.check_refused("without writing", output=new, generator_called=True, GENERATOR="writes nothing")
        self.assertFalse(new.exists())

    def test_output_that_is_not_complete_never_takes_the_name(self):
        for generator, message in {
                "cuts a file": "does not end with a complete line", "empties a file": "Claim.ndjson is empty",
                "loses a type": "no Claim file", "loses the providers": "no Practitioner file",
                "loses patients": "generated 500 patients, the file has 499", "leaves no record": "0 files in metadata/",
                "leaves no list": "parameters.json is missing", "mixes types": "resource of another type",
                "writes garbage": "a line that is not a resource", "uses another seed": "ran with seed 7, not 42"}.items():
            with self.subTest(generator=generator):
                self.check_refused(message, output=self.top / "new", generator_called=True, GENERATOR=generator)
        self.check_refused("at least 501 asked for", output=self.top / "new", generator_called=True, POPULATION="501")

    def test_directory_filled_while_generating(self):
        new = self.top / "new"
        done = self.run_script(output=new, FILL_MEANWHILE=str(new))
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual([(p.name, p.read_text()) for p in new.iterdir()], [("other", "other\n")])
        self.assertEqual(list(self.top.glob("new.partial.*")), [])

    def test_make_all_uses_the_dataset_that_is_there(self):
        shutil.copy(ROOT / "Makefile", self.root / "Makefile")

        def make():
            env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "MFLAGS"))}
            env |= {"PATH": f"{self.top / 'bin'}:{env['PATH']}", "REAL_JAVA": JAVA, "SYNTHEA_SHA256": "",
                    "CALL": str(self.call), "SYNTHEA_OUTPUT_DIR": str(self.top / "ignored")}
            return subprocess.run(["make", "synthea-if-missing"], cwd=self.root, env=env, capture_output=True, text=True)
        done = make()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((self.data / "fhir/Patient.ndjson").exists())
        self.call.unlink()
        before = self.tree()
        done = make()
        self.assertEqual((done.returncode, self.call.exists(), self.tree() == before), (0, False, True), done.stderr)
        self.assertIn('"timezone": "UTC"', done.stdout)
        # Data from before the settings were recorded: nothing is said about its zone, UTC least of all.
        (self.data / "settings.json").unlink()
        done = make()
        self.assertEqual((done.returncode, self.call.exists()), (0, False), done.stderr)
        self.assertIn("not recorded, and are not assumed", done.stdout)
        self.assertNotIn("UTC", done.stdout)
        self.assertFalse((self.data / "settings.json").exists())


class EvidenceTests(unittest.TestCase):
    def test_settings_without_a_zone_are_still_read(self):
        import evidence
        with tempfile.TemporaryDirectory() as temp, patch.object(evidence, "ROOT", Path(temp)):
            path = Path(temp) / "data/synthea/settings.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"version": "v4.0.0", "seed": 42}')
            self.assertEqual(evidence.generation_params("synthea"), {"version": "v4.0.0", "seed": 42})

    def test_data_without_settings_gets_no_zone(self):
        import evidence
        with tempfile.TemporaryDirectory() as temp, patch.object(evidence, "ROOT", Path(temp)):
            fact = evidence.environment_facts({})["parameters.synthea"]
        self.assertEqual((fact["value"], fact["provenance"]), (None, "not_recorded"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
