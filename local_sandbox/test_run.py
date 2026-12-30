"""Offline tests of the local context: every refusal of its launcher, with stand-ins for Docker, and what stands for threads in it."""

import copy
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run  # noqa: E402

PROFILE = json.loads(run.PROFILE.read_text())
EXPECTED = json.loads((HERE / "expected.json").read_text())
GOOD = {"HostConfig": {"SecurityOpt": ["no-new-privileges", "seccomp=" + json.dumps(PROFILE)], "Privileged": False, "CapAdd": None, "CapDrop": ["ALL"],
                       "ReadonlyRootfs": True, "NetworkMode": "none", "PortBindings": {}, "Devices": [], "PidMode": "", "IpcMode": "private",
                       "Memory": 5, "MemorySwap": 5, "PidsLimit": 9}, "Mounts": []}


class LauncherTests(unittest.TestCase):
    def test_the_profile(self):
        self.assertEqual(run.the_profile(EXPECTED), EXPECTED["profile_sha256"])
        with tempfile.TemporaryDirectory() as temp:
            other = Path(temp) / "seccomp.json"
            with self.assertRaisesRegex(run.Refused, "missing"):
                run.the_profile(EXPECTED, other)
            other.write_bytes(run.PROFILE.read_bytes() + b"\n")
            with self.assertRaisesRegex(run.Refused, "not the expected one"):
                run.the_profile(EXPECTED, other)
            # One that somebody made the expected one, and that lets threads through.
            other.write_text(json.dumps(PROFILE | {"defaultAction": "SCMP_ACT_ALLOW"}))
            with self.assertRaisesRegex(run.Refused, "does not refuse new threads"):
                run.the_profile({"profile_sha256": run.hashlib.sha256(other.read_bytes()).hexdigest()}, other)

    def images(self, architecture="amd64", content=None):
        answer = types.SimpleNamespace(stdout=json.dumps([{"Id": "sha256:1", "Architecture": architecture}]))
        digests = iter(content or [i["content_sha256"] for i in EXPECTED["images"].values()])
        with patch.object(run, "docker", return_value=answer), patch.object(run.image_content, "of", side_effect=lambda image: next(digests)):
            return run.the_images(EXPECTED)

    def test_the_images(self):
        self.assertEqual({r: i["content_sha256"] for r, i in self.images().items()}, {r: i["content_sha256"] for r, i in EXPECTED["images"].items()})
        with self.assertRaisesRegex(run.Refused, "arm64"):
            self.images("arm64")
        good = [i["content_sha256"] for i in EXPECTED["images"].values()]
        for n in range(3):
            with self.assertRaisesRegex(run.Refused, "not the expected one"):
                self.images(content=good[:n] + ["0" * 64] + good[n + 1:])

    def test_what_docker_applied(self):
        self.assertEqual(run.applied(GOOD, PROFILE, "none"), [])
        weaker = copy.deepcopy(PROFILE)
        weaker["syscalls"].append({"names": ["clone3"], "action": "SCMP_ACT_ALLOW"})
        for change in ({"SecurityOpt": ["no-new-privileges"]}, {"SecurityOpt": ["no-new-privileges", "seccomp=unconfined"]},
                       {"SecurityOpt": ["no-new-privileges", "seccomp=" + json.dumps(weaker)]}, {"SecurityOpt": GOOD["HostConfig"]["SecurityOpt"][1:]},
                       {"SecurityOpt": ["no-new-privileges:false", GOOD["HostConfig"]["SecurityOpt"][1]]},
                       {"Privileged": True}, {"CapAdd": ["CHOWN"]}, {"CapDrop": []}, {"ReadonlyRootfs": False}, {"NetworkMode": "bridge"},
                       {"PortBindings": {"5432/tcp": []}}, {"Devices": ["/dev/kvm"]}, {"PidMode": "host"}, {"IpcMode": "host"},
                       {"Memory": 0}, {"MemorySwap": -1}, {"PidsLimit": None}):
            with self.subTest(change):
                self.assertEqual(len(run.applied(GOOD | {"HostConfig": GOOD["HostConfig"] | change}, PROFILE, "none")), 1)
        self.assertEqual(len(run.applied(GOOD | {"HostConfig": GOOD["HostConfig"] | {"SecurityOpt": None}}, PROFILE, "none")), 2)
        self.assertEqual(run.applied(GOOD | {"Mounts": [{"Source": "/var/run/docker.sock"}]}, PROFILE, "none"), ["no Docker"])

    def test_a_container_that_is_not_as_asked_does_not_start(self):
        context = object.__new__(run.Context)
        context.id, context.network, context.names, context.started, context.profile = "x", "none", [], [], PROFILE
        context.images, context.expected = {"source": {"id": "sha256:1", "content_sha256": "1" * 64}}, EXPECTED
        for seen, why in ((GOOD | {"HostConfig": GOOD["HostConfig"] | {"SecurityOpt": ["no-new-privileges"]}}, "did not apply the syscall profile"),
                          (GOOD | {"Image": "sha256:2"}, "another image")):
            asked = []

            def docker(*args, seen=seen, asked=asked, **_):
                asked.append(args[0])
                return types.SimpleNamespace(stdout=json.dumps([seen]))
            with patch.object(run, "docker", docker), self.assertRaisesRegex(run.Refused, why):
                context.container("source", "source", [], [], detach=True)
            self.assertNotIn("start", asked)
        self.assertEqual(context.started, [])

    def test_another_machine(self):
        with patch.object(run.platform, "machine", return_value="aarch64"), patch.object(sys, "argv", ["run.py", "out"]), \
                self.assertRaisesRegex(run.Refused, "x86-64"):
            run.main()


class HookTests(unittest.TestCase):
    """sitecustomize.py, with stand-ins for the packages it changes."""

    @classmethod
    def setUpClass(cls):
        import concurrent.futures
        import multiprocessing.pool
        kept = concurrent.futures.ThreadPoolExecutor, multiprocessing.pool.ThreadPool
        cls.asked = []

        def connect(database, **more):
            cls.asked.append(more)
            return types.SimpleNamespace(execute=lambda text: cls.asked.append(text))
        extractor = types.SimpleNamespace(ExtractionError=type("ExtractionError", (Exception,), {}))
        spec = importlib.util.spec_from_file_location("the_hook", HERE / "sitecustomize.py")
        cls.hook = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"duckdb": types.SimpleNamespace(connect=connect), "dbt_extractor": extractor}):
            import ctypes.util
            find = ctypes.util.find_library
            spec.loader.exec_module(cls.hook)
            ctypes.util.find_library = find
        concurrent.futures.ThreadPoolExecutor, multiprocessing.pool.ThreadPool = kept
        cls.error = extractor.ExtractionError

    def test_the_engine_has_one_thread(self):
        self.asked.clear()
        self.hook.one_thread()
        config = self.asked[0]["config"]
        self.assertEqual((config["threads"], config["async_threads"], config["disable_parquet_prefetching"]), ("1", "0", "true"))
        self.assertIn("pg_pool_enable_reaper_thread = false", self.asked[1])

    def test_the_tasks_run_here_and_in_order(self):
        import threading
        here, seen = threading.get_ident(), []
        pool = self.hook.Pool(4)
        for n in range(3):
            pool.apply_async(lambda n: (n, threading.get_ident()), (n,), callback=seen.append)
        self.assertEqual(seen, [(n, here) for n in range(3)])
        with self.assertRaisesRegex(ValueError, "said"):
            pool.apply_async(self.fails)
        with self.hook.Executor(max_workers=4) as executor:
            self.assertEqual(executor.submit(lambda: threading.get_ident()).result(), here)
            with self.assertRaisesRegex(ValueError, "said"):
                executor.submit(self.fails).result()

    @staticmethod
    def fails():
        raise ValueError("said")

    def test_each_task_has_its_own_connection(self):
        """dbt keeps a connection by thread: a task inside another must not close that one's."""
        identity, seen = self.hook.own_identity, []
        self.hook.here(lambda: seen.extend([identity(), self.hook.here(identity, (), {}), identity()]), (), {})
        self.assertEqual(len({identity(), *seen}), 3)
        self.assertEqual(seen[0], seen[2])

    def test_references(self):
        one, error = self.hook.one_call, self.error
        self.assertEqual(one("{{ ref('a') }}"), {"refs": [{"name": "a"}], "sources": set(), "configs": []})
        self.assertEqual(one("{{ ref('p', 'a', v=2) }}")["refs"], [{"name": "a", "package": "p", "version": 2}])
        self.assertEqual(one('{{ source("s", "t") }}')["sources"], {("s", "t")})
        for text in ("{{ ref(name) }}", "{{ ref('a') }} x", "{{ config(a=1) }}", "ref('a')", "{{ source('s') }}", "{{ ref() }}", "{{ ref('a', x=1) }}",
                     "{{ a.ref('b') }}", "{{ ref('a') if x }}", "{{ __import__('os') }}", "{{ ref(1) }}"):
            with self.subTest(text), self.assertRaises(error):
                one(text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
