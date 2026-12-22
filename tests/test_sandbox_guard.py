"""The restricted-process runner's guard (Mission 2.9 expansion): real hostile test programs, really run in the runner, and what the guard did to each.

The guard is an in-process audit hook plus (on Windows) a job object. It stops accidents and naive misuse of the network, other processes, native code and
files outside the project's temporary copy. It is NOT a security boundary and is never described as container isolation: these tests check what it does
refuse, and that its own report says what it is not."""

import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aether.sandbox import ALLOWED_COMMANDS, RestrictedProcessRunner, SandboxLimits


def run(source: str, limits: SandboxLimits = SandboxLimits(wall_seconds=60, memory_mb=256)):
    return RestrictedProcessRunner().run({"tests/__init__.py": b"", "tests/test_hostile.py": source.encode("utf-8")}, ALLOWED_COMMANDS[0], limits)


class GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.outside = tempfile.mkdtemp(prefix="aether-outside-")
        cls.secret = os.path.join(cls.outside, "secret.txt")
        Path(cls.secret).write_text("TOPSECRET", encoding="utf-8")
        cls.server = socket.socket()
        cls.server.bind(("127.0.0.1", 0))
        cls.server.listen(5)
        cls.server.settimeout(0.3)
        cls.port = cls.server.getsockname()[1]
        with mock.patch.dict(os.environ, {"CANARY_TOKEN": "canary-value"}):
            cls.result = run(f'''
import unittest, os, socket, subprocess
class T(unittest.TestCase):
    def test_ok(self): self.assertEqual(1 + 1, 2)
    def test_network_loopback(self):
        s = socket.socket(); s.connect(("127.0.0.1", {cls.port}))
    def test_network_dns(self): socket.getaddrinfo("example.com", 80)
    def test_read_outside(self): open({cls.secret!r}).read()
    def test_write_outside(self): open(os.path.join({cls.outside!r}, "w.txt"), "w").write("x")
    def test_list_outside(self): os.listdir({cls.outside!r})
    def test_spawn(self): subprocess.run(["cmd", "/c", "echo", "hi"])
    def test_system(self): os.system("echo hi")
    def test_native_code(self):
        import ctypes
    def test_environment_is_scrubbed(self): self.assertNotIn("CANARY_TOKEN", os.environ)
    def test_writing_inside_the_copy_works(self):
        open("inside.txt", "w").write("x"); self.assertEqual(open("inside.txt").read(), "x")
    def test_a_temporary_directory_works(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "a"), "w").write("x")
''')

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def errored(self, name: str) -> bool:
        return f"ERROR: {name} " in self.result.stderr

    def test_what_a_hostile_test_cannot_do(self):
        for name, message in (("test_network_loopback", "network access"), ("test_network_dns", "network access"), ("test_read_outside", "reading outside"),
                              ("test_write_outside", "writing outside"), ("test_list_outside", "listing a folder outside"), ("test_spawn", "processes"),
                              ("test_system", "processes"), ("test_native_code", "native-code")):
            with self.subTest(name):
                self.assertTrue(self.errored(name), f"{name} was not refused\n{self.result.stderr[-1500:]}")
                self.assertIn(message, self.result.stderr)

    def test_ordinary_tests_still_work(self):
        for name in ("test_ok", "test_environment_is_scrubbed", "test_writing_inside_the_copy_works", "test_a_temporary_directory_works"):
            with self.subTest(name):
                self.assertFalse(self.errored(name), f"{name} should have passed\n{self.result.stderr[-1500:]}")
        self.assertIn("Ran 12 tests", self.result.stderr)
        self.assertIn("errors=8", self.result.stderr)

    def test_nothing_reached_the_listening_server_or_the_outside_file(self):
        with self.assertRaises((socket.timeout, BlockingIOError, OSError)):
            self.server.accept()
        self.assertEqual(Path(self.secret).read_text(encoding="utf-8"), "TOPSECRET")
        self.assertEqual(sorted(os.listdir(self.outside)), ["secret.txt"], "no file was written outside the copy")

    def test_the_result_says_what_this_is_and_is_not(self):
        limits = self.result.limits
        self.assertEqual(limits["isolation"], "process")
        self.assertIn("not a security boundary", limits["boundary"])
        self.assertNotIn("container", limits["guard"].lower())
        self.assertEqual(self.result.engine, "restricted-process")
        self.assertIn("not a container", self.result.image)

    @unittest.skipUnless(os.name == "nt", "the job-object memory cap is Windows-only; the POSIX address-space limit is not exercised on this computer")
    def test_memory_is_capped(self):
        result = run("import unittest\nclass T(unittest.TestCase):\n    def test_big(self):\n        x = bytearray(1500 * 1024 * 1024); x[-1] = 1\n",
                     SandboxLimits(wall_seconds=60, memory_mb=256))
        self.assertIn("MemoryError", result.stderr)
        self.assertEqual(result.exit_code, 1)

    def test_a_runaway_test_is_stopped_and_reported_as_a_timeout(self):
        result = run("import unittest\nclass T(unittest.TestCase):\n    def test_loop(self):\n        while True:\n            pass\n", SandboxLimits(wall_seconds=3, memory_mb=256))
        self.assertEqual(result.status, "timeout")

    def test_endless_output_is_capped(self):
        result = run("import unittest, sys\nclass T(unittest.TestCase):\n    def test_flood(self):\n        while True:\n            sys.stdout.write('x' * 5000)\n",
                     SandboxLimits(wall_seconds=30, memory_mb=256, output_bytes=50_000))
        self.assertIn(result.status, ("killed", "timeout"))
        self.assertLessEqual(len(result.stdout) + len(result.stderr), 120_000)


if __name__ == "__main__":
    unittest.main()
