"""Offline tests of the comparison with the source (level P2), on packages made here."""

import io
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import policy  # noqa: E402
import sources  # noqa: E402

FILES = {"tool/__init__.py": b"", "tool/main.py": b"print(1)\n", "tool-1.dist-info/METADATA": b"Name: tool\n",
         "tool-1.dist-info/RECORD": b"", "tool-1.dist-info/licenses/LICENSE": b"synthetic"}
SOURCE = {"tool-1/src/tool/main.py": b"print(1)\r\n", "tool-1/setup.py": b"synthetic"}
S, R = "1" * 64, "2" * 64


class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def package(self, files, name="tool-1-py3-none-any.whl"):
        with zipfile.ZipFile(self.dir / name, "w") as z:
            for path, data in files.items():
                z.writestr(path, data)
        return self.dir / name

    def archive(self, files=SOURCE):
        path = self.dir / "tool-1.tar.gz"
        with tarfile.open(path, "w:gz") as t:
            for name, data in files.items():
                item = tarfile.TarInfo(name)
                item.size = len(data)
                t.addfile(item, io.BytesIO(data))
        return path

    def compare(self, files, archive=None, **expected):
        package, archive = self.package(files), archive or self.archive()
        digest = sources.digest(archive.read_bytes())
        expected = {"method": "files-equal", "source_sha256": digest, "explained": []} | expected
        return sources.compare(package, expected, {digest: archive}, {})

    def test_the_same_files(self):
        """But for line endings. Empty files and what the packaging program writes are nothing to compare."""
        found = self.compare(FILES)
        self.assertEqual(found, {"subject_sha256": sources.digest((self.dir / "tool-1-py3-none-any.whl").read_bytes()), "method": "files-equal",
                                 "source_sha256": sources.digest((self.dir / "tool-1.tar.gz").read_bytes()), "recipe_sha256": None, "unexplained": []})
        self.assertEqual(self.compare(FILES, self.package({"src/tool/main.py": b"print(1)\n"}, "source.zip"))["unexplained"], [])

    def test_what_is_not_in_the_source_is_listed(self):
        for name, files in {"changed": {"tool/main.py": b"print(2)\n"}, "added": {"tool/extra.py": b"x"}, "compiled": {"tool/fast.so": b"\x7fELF"},
                            "hidden among the metadata": {"tool-1.dist-info/run.py": b"x"}, "loaded at start": {"tool.pth": b"import os"},
                            "the content of another file": {"tool/other.py": b"print(1)\n"}}.items():
            with self.subTest(name):
                self.assertEqual(self.compare(FILES | files)["unexplained"], list(files))

    def test_an_explanation_is_for_one_path_and_one_content(self):
        files, digest = FILES | {"tool/version.py": b"1\n"}, sources.digest(b"1\n")
        for path, sha256, left in (("tool/version.py", digest, []), ("tool/version.py", "0" * 64, ["tool/version.py"]),
                                   ("tool/other.py", digest, ["tool/version.py"])):
            with self.subTest(path=path, sha256=sha256[:4]):
                self.assertEqual(self.compare(files, explained=[{"path": path, "sha256": sha256, "reason": "synthetic"}])["unexplained"], left)

    def test_no_comparison_is_no_success(self):
        self.assertEqual(self.compare(FILES, source_sha256=S), {"error": "the source archive is not there"})
        broken = self.dir / "broken.tar.gz"
        broken.write_bytes(b"not an archive")
        self.assertEqual(set(self.compare(FILES, broken)), {"error"})
        package = self.dir / "package.whl"
        package.write_bytes(b"not a package")
        archive = self.archive()
        digest = sources.digest(archive.read_bytes())
        self.assertEqual(set(sources.compare(package, {"method": "files-equal", "source_sha256": digest, "explained": []}, {digest: archive}, {})), {"error"})

    def test_a_rebuild(self):
        package = self.package(FILES)
        digest = sources.digest(package.read_bytes())
        build = {"sha256": digest, "equal_but_for_the_place": True, "source_sha256": S, "recipe_sha256": R}
        expected = {"method": "rebuild", "source_sha256": S, "recipe_sha256": R, "explained": []}
        self.assertEqual(sources.compare(package, expected, {}, {"tool": build}),
                         {"subject_sha256": digest, "method": "rebuild", "source_sha256": S, "recipe_sha256": R, "unexplained": []})
        for name, builds in {"none": {}, "another file": {"tool": build | {"sha256": "0" * 64}},
                             "two builds differ": {"tool": build | {"equal_but_for_the_place": False}},
                             "not said": {"tool": build | {"equal_but_for_the_place": "yes"}}, "broken": {"tool": {}}, "a list": []}.items():
            with self.subTest(name):
                self.assertEqual(set(sources.compare(package, expected, {}, builds)), {"error"})

    def test_the_evaluation_finds_it_itself(self):
        """policy.verify_artifacts asks the comparison for level P2 and the verifier for the others."""
        package, archive = self.package(FILES), self.archive()
        documents, trust = policy.base_case()[0], policy.base_outside()["trust"]
        documents["inventory"]["artifacts"][4]["sha256"] = digest = sources.digest(package.read_bytes())
        trust["identities"][3]["source_sha256"] = sources.digest(archive.read_bytes())
        files, archives = self.dir / "files", self.dir / "archives"
        for directory, path in ((files, package), (archives, archive)):
            directory.mkdir()
            (directory / path.name).write_bytes(path.read_bytes())
        found = policy.verify_artifacts(files, documents, trust, "/nonexistent", archives)
        self.assertEqual({k: v["unexplained"] for k, v in found.items()}, {digest: []})
        self.assertEqual(policy.verify_artifacts(files, documents, trust, "/nonexistent"), {digest: {"error": "the source archive is not there"}})


if __name__ == "__main__":
    unittest.main(verbosity=2)
