"""Offline tests of what is read in an artifact's own bytes: small archives made here."""

import gzip
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import observe  # noqa: E402
import policy  # noqa: E402

META = b"Metadata-Version: 2.1\nName: Synthetic_Engine\nVersion: 1.0.0\n\nName: other\n"
ELF = b"\x7fELF" + b"\0" * 60


def zipped(**files) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def tarred(mode="w:gz", **files) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        t.addfile(dir_info())
    return out.getvalue()


def dir_info():
    info = tarfile.TarInfo("folder")
    info.type = tarfile.DIRTYPE
    return info


class ObserveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def file(self, data: bytes, name="artifact") -> Path:
        path = self.dir / name
        path.write_bytes(data)
        return path

    def read(self, data: bytes, others=None) -> dict:
        return observe.read(self.file(data), others)

    def names(self, **files):
        return {(n["name"], n["version"]) for n in self.read(zipped(**files))["names"]}

    def kinds(self, **files):
        return {f["path"]: f["kind"] for f in self.read(zipped(**files))["files"]}

    def test_a_package_says_its_name(self):
        path = "synthetic_engine-1.0.0.dist-info/METADATA"
        for data in (zipped(**{path: META}), tarred(**{"./" + path: META}), tarred("w", **{path: META})):
            seen = self.read(data)
            self.assertEqual(seen["names"], [{"name": "Synthetic_Engine", "version": "1.0.0", "where": path}])
            self.assertEqual((seen["subject_sha256"], seen["files"]), (policy.sha256(data), []))
        self.assertEqual(self.names(**{"x.egg-info/PKG-INFO": META}), {("Synthetic_Engine", "1.0.0")})
        with self.assertRaisesRegex(observe.Unreadable, "without a name"):
            self.names(**{path: b"Version: 1\n"})

    def test_lists_of_what_was_bundled(self):
        sbom = json.dumps({"components": [{"name": "one", "version": "1.2"}, {"name": "two"}]}).encode()
        self.assertEqual(self.names(**{"p.dist-info/sboms/p.cyclonedx.json": sbom}), {("one", "1.2"), ("two", None)})
        for broken in (b"{", b'{"components": [{}]}', b"[]"):
            with self.assertRaisesRegex(observe.Unreadable, "embedded SBOM"):
                self.names(**{"p.dist-info/sboms/p.json": broken})
        self.assertEqual(self.names(**{"p/_vendor/vendor.txt": b"# x\none==1.2 # why\n  two-b==3.0;x\nthree\n"}), {("one", "1.2"), ("two-b", "3.0")})
        self.assertEqual(self.names(**{"usr/lib/apk/db/installed": b"C:q\nP:libc\nV:2.4-r1\n\nP:tls\nV:3\n"}), {("libc", "2.4-r1"), ("tls", "3")})
        self.assertEqual(self.names(**{"node/x/package.json": b'{"name": "x", "version": "1.0.1"}', "y/package.json": b"no", "z/package.json": b'{"name": "z"}'}), {("x", "1.0.1")})

    def test_java_inside_a_package(self):
        jar = zipped(**{"META-INF/maven/g/udf/pom.properties": b"groupId=g\nartifactId=udf\nversion=0.1.2\n"})
        seen = self.read(zipped(**{"engine/jars/udf.jar": jar}))
        self.assertEqual(seen["names"], [{"name": "udf", "version": "0.1.2", "where": "engine/jars/udf.jar!META-INF/maven/g/udf/pom.properties"}])
        self.assertEqual([(f["path"], f["kind"], f["sha256"]) for f in seen["files"]], [("engine/jars/udf.jar", "java", policy.sha256(jar))])
        # An archive in an archive in an archive is followed, and one deeper is not taken as read.
        nested = jar
        for _ in range(observe.DEPTH - 1):
            nested = zipped(**{"a.zip": nested})
        self.assertIn(("udf", "0.1.2"), self.names(**{"a.zip": nested}))
        with self.assertRaisesRegex(observe.Unreadable, "too many archives"):
            self.names(**{"a.zip": zipped(**{"a.zip": nested})})

    def test_javascript(self):
        self.assertEqual(self.names(**{"p/js/vega@5.31.0": b"x"}), {("vega", "5.31.0")})
        self.assertEqual(self.names(**{"p/js/d3@7.8.5.min.js": b"x"}), {("d3", "7.8.5")})
        self.assertEqual(self.names(**{"p/page.html": b"<html><script>/*! jQuery v3.5.1 | (c) */ x /**\n * @license AngularJS v1.8.2\n */</script>"}),
                         {("jQuery", "3.5.1"), ("Angular", "1.8.2")})
        self.assertEqual(self.names(**{"p/notes.txt": b"/*! jQuery v3.5.1 */"}), set())
        self.assertEqual(self.kinds(**{"a.js": b"x", "b.mjs": b"x", "c.html": b"<SCRIPT>", "d.html": b"<p>", "e@1.0": b"x", "f.css": b"x"}),
                         {"a.js": "web", "b.mjs": "web", "c.html": "web", "e@1.0": "web"})

    def test_machine_code(self):
        code = ELF + b"/root/registry/src/index-1/synthetic_crate-0.9.1/src/lib.rs\0/x/two-part-1.0.0-rc.1/src/a.rs\0OpenSSL 3.5.10 1 Dec\0ares_init_options\0rustc version 1.88.0"
        self.assertEqual(self.names(**{"p/_x.so": code}), {("synthetic_crate", "0.9.1"), ("two-part", "1.0.0-rc.1"), ("openssl", "3.5.10"), ("c-ares", None)})
        self.assertEqual(self.names(**{"p/_x.so": ELF + b"OpenSSL is not here"}), set(), "its name alone is in many programs")
        self.assertEqual(self.names(**{"p/_x.so": ELF + b"/rustc/1/library rustc version 1.88.0"}), {("rust-std", "1.88.0")})
        self.assertEqual(self.names(**{"p/x.py": b"ares_init_options"}), set())
        self.assertEqual(self.kinds(**{"a": ELF, "b.exe": b"MZ\0", "c.a": b"!<arch>\nx", "d.wasm": b"\0asm", "e": b"\0asm", "f.pyd": b"x", "g.dylib": b"\xcf\xfa\xed\xfe", "h.py": b"x"}),
                         dict.fromkeys(("a", "b.exe", "c.a", "d.wasm", "e", "f.pyd", "g.dylib"), "native"))

    def test_every_mark_can_be_found(self):
        self.assertGreater(len(observe.MARKS), 50)
        for name, mark in observe.MARKS.items():
            with self.subTest(mark=name):
                self.assertLessEqual(mark.keys(), {"text", "version", "only_with_version"})
                self.assertGreaterEqual(len(mark["text"]), 5)
                if not mark.get("only_with_version"):
                    self.assertIn((name, None), self.names(**{"x.so": ELF + mark["text"].encode("latin-1")}))

    def test_copies_of_other_projects(self):
        seen = self.read(zipped(**{"p/_vendor/one/a.py": b"1", "p/_vendor/b.py": b"2", "p/vendored/c.py": b"3", "p/vendor.py": b"4", "third_party/d.py": b"5"}))
        self.assertEqual({f["path"]: f["kind"] for f in seen["files"]}, dict.fromkeys(("p/_vendor/", "p/vendored/", "third_party/"), "vendored"))
        changed = self.read(zipped(**{"p/_vendor/one/a.py": b"9", "p/_vendor/b.py": b"2"}))["files"][0]
        self.assertNotEqual(changed["sha256"], next(f for f in seen["files"] if f["path"] == "p/_vendor/")["sha256"])

    def test_a_folder_that_is_known_to_be_from_elsewhere(self):
        seen = self.read(zipped(**{"python/lib/ctypes/macholib/dyld.py": b"1", "usr/lib/locale/en/LC_CTYPE": b"2", "usr/lib/locales/x": b"3", "my-usr/lib/locale-x/y": b"4"}))
        self.assertEqual({f["path"]: f["kind"] for f in seen["files"]}, dict.fromkeys(("python/lib/ctypes/macholib/", "usr/lib/locale/"), "vendored"))

    def test_compressed_files_are_looked_into(self):
        sbom = zipped(**{"x.dist-info/METADATA": META})
        self.assertEqual(self.names(**{"p/data.zip": sbom, "p/more.tar.gz": tarred(**{"js/vega@5.31.0": b"x"}), "p/lib.so.gz": gzip.compress(ELF + b"ares_init_options")}),
                         {("Synthetic_Engine", "1.0.0"), ("vega", "5.31.0"), ("c-ares", None)})
        self.assertEqual(self.kinds(**{"p/data.zip": sbom}), {"p/data.zip": "archive"})

    def test_an_image_is_its_layers(self):
        layer = tarred(**{"usr/lib/apk/db/installed": b"P:libc\nV:2.4-r1\n"})
        path = self.file(layer, "layer")
        manifest = json.dumps({"layers": [{"digest": "sha256:" + policy.sha256(layer)}]}).encode()
        self.assertEqual(self.read(manifest, {policy.sha256(layer): path})["names"], [{"name": "libc", "version": "2.4-r1", "where": "usr/lib/apk/db/installed"}])
        for others in ({}, None):
            with self.assertRaisesRegex(observe.Unreadable, "was not given"):
                self.read(manifest, others)
        with self.assertRaisesRegex(observe.Unreadable, "nor the manifest"):
            self.read(b'{"manifests": []}')

    def test_what_cannot_be_read_is_not_empty(self):
        for data in (b"", zipped(), b"{not json"):
            with self.subTest(data=data[:9]), self.assertRaises(observe.Unreadable):
                self.read(data)
        broken = bytearray(zipped(**{"a.py": b"x" * 100}))
        broken[40] ^= 255
        with self.assertRaises(observe.Unreadable):
            self.read(bytes(broken))
        # One good file does not make up for another that could not be read.
        good = zipped(**{"x.dist-info/METADATA": META, "a.py": b"x" * 100})
        at = good.index(b"x" * 100)
        with self.assertRaises(observe.Unreadable):
            self.read(good[:at] + b"y" + good[at + 1:])
        with patch.object(observe, "MOST", 10), self.assertRaisesRegex(observe.Unreadable, "too large"):
            self.names(**{"a.py": b"x" * 11})

    def test_every_file_of_a_tar(self):
        seen = self.read(tarred(**{"a.so": ELF + b"ares_init_options", "b.js": b"x", "c.py": b"x"}))
        self.assertEqual({f["path"]: f["kind"] for f in seen["files"]}, {"a.so": "native", "b.js": "web"})

    def test_only_what_is_asked_for(self):
        files = {policy.sha256(ELF + n): self.file(ELF + n, n.decode()) for n in (b"a", b"b")}
        first = min(files)
        self.assertEqual(observe.read_all(files, {first, "0" * 64}).keys(), {first})

    def test_one_file_alone(self):
        seen = self.read(ELF + b"ares_init_options")
        self.assertEqual((seen["names"][0]["name"], seen["files"][0]["kind"]), ("c-ares", "native"))

    def test_same_bytes_same_observation(self):
        files = {"b.so": ELF + b"BrotliDecoder LZ4_versionString", "a.js": b"x", "x.dist-info/METADATA": META}
        self.assertEqual(self.read(zipped(**files)) | {"subject_sha256": ""}, self.read(zipped(**dict(reversed(files.items())))) | {"subject_sha256": ""})

    def test_names_that_are_the_same(self):
        self.assertEqual({observe.normal(n) for n in ("Synthetic_Engine", "synthetic.engine", "synthetic--engine", " synthetic engine")}, {"synthetic-engine"})


class EvaluationTests(unittest.TestCase):
    def test_the_evaluation_reads_the_files_given(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "x.whl")
            path.write_bytes(zipped(**{"x.dist-info/METADATA": META}))
            Path(temp, "broken").write_bytes(b"")
            documents = policy.base_case()[0]
            good, bad = policy.sha256(path.read_bytes()), policy.sha256(b"")
            artifacts = documents["inventory"]["artifacts"]
            artifacts[0]["sha256"], artifacts[1]["sha256"] = good, bad
            seen = policy.observed_content(Path(temp), documents)
            self.assertEqual(seen, {good: observe.read(path), bad: {"error": "nothing inside"}})
            self.assertEqual(policy.observed_content(None, documents), {})
            self.assertEqual(policy.observed_content(Path(temp), {}), {})
            self.assertEqual(policy.observed_content(Path(temp), {"inventory": {}}), {})
            done = subprocess.run([sys.executable, str(observe.HERE / "observe.py"), temp, str(Path(temp, "out.json"))], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(Path(temp, "out.json").read_text())[good], observe.read(path))


if __name__ == "__main__":
    unittest.main(verbosity=2)
