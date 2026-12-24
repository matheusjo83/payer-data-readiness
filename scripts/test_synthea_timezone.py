"""Offline tests of the time zone of the Synthea generation (item 13.2).

scripts/generate_synthea.sh runs in a temporary directory with a `java` that hands the question
about its settings to the real Java and only records the call that would run the generator: no JAR
runs and data/ is not touched."""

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
SCRIPT = ROOT / "scripts/generate_synthea.sh"
JAVA = shutil.which("java")
STAND_IN = """#!/usr/bin/env bash
case " $* " in
  *" -XshowSettings:properties "*) exec "$REAL_JAVA" "$@" ;;
esac
printf '%s\\n' "TZ=$TZ" "$@" > generator-call.txt
mkdir -p data/synthea/fhir
echo '{}' > data/synthea/fhir/Patient.ndjson
"""

sys.path.insert(0, str(ROOT / "scripts"))


@unittest.skipIf(JAVA is None, "java not found")
class SyntheaTimezoneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for d in ("bin", "tools", "scripts", "data/synthea/fhir"):
            (self.root / d).mkdir(parents=True)
        (self.root / "tools/synthea-with-dependencies-v4.0.0.jar").write_text("not a JAR")
        (self.root / "data/synthea/fhir/Earlier.ndjson").write_text("{}\n")
        java = self.root / "bin/java"
        java.write_text(STAND_IN)
        java.chmod(0o755)

    def run_script(self, **env):
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("TZ", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "GENERATION_TIMEZONE")}
        clean |= {"PATH": f"{self.root / 'bin'}:{clean['PATH']}", "REAL_JAVA": JAVA, "SYNTHEA_SHA256": ""} | env
        return subprocess.run(["bash", str(SCRIPT)], cwd=self.root, env=clean, capture_output=True, text=True)

    def check_utc(self, **env):
        done = self.run_script(**env)
        self.assertEqual(done.returncode, 0, done.stderr)
        call = (self.root / "generator-call.txt").read_text().splitlines()
        self.assertEqual(call[0], "TZ=UTC")
        self.assertLess(call.index("-Duser.timezone=UTC"), call.index("-jar"))
        settings = json.loads((self.root / "data/synthea/settings.json").read_text())
        self.assertEqual(settings["timezone"], "UTC")
        self.assertFalse((self.root / "data/synthea/fhir/Earlier.ndjson").exists())
        return settings

    def test_machine_in_another_zone(self):
        for zone in ("America/Sao_Paulo", "Asia/Tokyo", "UTC"):
            with self.subTest(zone=zone):
                (self.root / "data/synthea/fhir/Earlier.ndjson").write_text("{}\n")
                self.check_utc(TZ=zone)

    def test_other_ways_to_set_the_zone_do_not_win(self):
        for name in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"):
            with self.subTest(variable=name):
                self.check_utc(**{name: "-Duser.timezone=America/Sao_Paulo"})
        self.check_utc(GENERATION_TIMEZONE="America/Sao_Paulo")

    def test_zone_forced_from_outside_stops_before_deleting(self):
        done = self.run_script(_JAVA_OPTIONS="-Duser.timezone=America/Sao_Paulo")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("America/Sao_Paulo", done.stderr)
        self.assertFalse((self.root / "generator-call.txt").exists())
        self.assertTrue((self.root / "data/synthea/fhir/Earlier.ndjson").exists())

    def test_settings_keep_the_earlier_fields(self):
        settings = self.check_utc()
        self.assertEqual(set(settings), {"version", "jar_sha256", "population", "seed", "clinician_seed",
                                         "reference_date", "end_date", "state", "city", "timezone"})


class EvidenceTests(unittest.TestCase):
    def test_settings_without_a_zone_are_still_read(self):
        import evidence
        with tempfile.TemporaryDirectory() as temp, patch.object(evidence, "ROOT", Path(temp)):
            path = Path(temp) / "data/synthea/settings.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"version": "v4.0.0", "seed": 42}')
            self.assertEqual(evidence.generation_params("synthea"), {"version": "v4.0.0", "seed": 42})


if __name__ == "__main__":
    unittest.main(verbosity=2)
