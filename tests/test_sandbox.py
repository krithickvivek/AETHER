"""Tests for the sandbox layer: it fails closed, builds a strictly restricted command, and never runs on the host.

No container engine exists on this computer, so the container runner is tested against a fake engine that records what it
was asked to do. These tests prove the policy and the argument construction; they do NOT prove a real engine enforces the
limits (that needs the self-test to pass on a machine with Docker or Podman, which has not happened here).
bounded_process is tested for real, but only with tiny programs that this test file itself defines.
"""

import io
import os
import sys
import tarfile
import unittest
from pathlib import Path
from unittest import mock

from aether.sandbox import (
    ALLOWED_COMMANDS, ContainerRunner, SandboxError, SandboxLimits, SandboxUnavailable, UnavailableRunner, bounded_process,
    project_snapshot, runner_from_environment, sandbox_setting, snapshot_tar,
)

COMMAND = ALLOWED_COMMANDS[0]
GOOD_SELF_TEST = b"network_blocked True\nroot_filesystem_read_only True\nnot_root True\nno_capabilities True\n"


class FakeEngine:
    """Records every command line and answers like a container engine would."""

    def __init__(self, self_test=GOOD_SELF_TEST, image_present=True, run_result=(0, b"", b"", False, False), raise_on_run=None):
        self.calls, self.stdins = [], []
        self.self_test, self.image_present, self.run_result, self.raise_on_run = self_test, image_present, run_result, raise_on_run

    def __call__(self, args, stdin, timeout, cap):
        self.calls.append(list(args))
        self.stdins.append(stdin)
        if args[1:3] == ["image", "inspect"]:
            return (0 if self.image_present else 1), b"", b"", False, False
        if args[1:3] == ["rm", "-f"]:
            return 0, b"", b"", False, False
        if "aether-selftest" in " ".join(args):
            return 0, self.self_test, b"", False, False
        if self.raise_on_run:
            raise self.raise_on_run
        return self.run_result

    def runs(self):
        return [c for c in self.calls if c[1] == "run" and "aether-run-" in " ".join(c)]


def runner(engine, **kwargs):
    return ContainerRunner("docker", "aether-sandbox:py3", execute=engine, which=lambda name: "docker.exe", **kwargs)


class FailClosedTests(unittest.TestCase):
    def test_the_default_runner_executes_nothing(self):
        unavailable = UnavailableRunner()
        self.assertFalse(unavailable.available()[0])
        with self.assertRaises(SandboxUnavailable):
            unavailable.run({"a.py": b""}, COMMAND, SandboxLimits())

    def test_environment_settings_never_choose_host_execution(self):
        cases = [({}, "off"), ({"AETHER_SANDBOX": "off"}, "off"), ({"AETHER_SANDBOX": "host"}, None), ({"AETHER_SANDBOX": "local"}, None),
                 ({"AETHER_SANDBOX": "docker"}, None), ({"AETHER_SANDBOX": "docker", "AETHER_SANDBOX_IMAGE": "bad image;rm -rf /"}, None),
                 ({"AETHER_SANDBOX": "podman", "AETHER_SANDBOX_IMAGE": "$(touch /x)"}, None)]
        for env, _ in cases:
            with self.subTest(env=env), mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("AETHER_SANDBOX", None) if "AETHER_SANDBOX" not in env else None
                self.assertIsInstance(runner_from_environment(), UnavailableRunner)

    def test_a_configured_engine_with_a_valid_image_becomes_a_container_runner(self):
        with mock.patch.dict(os.environ, {"AETHER_SANDBOX": "podman", "AETHER_SANDBOX_IMAGE": "localhost/aether-py:1"}):
            chosen = runner_from_environment()
        self.assertIsInstance(chosen, ContainerRunner)
        self.assertEqual(chosen.engine, "podman")

    def test_a_bad_setting_is_reported(self):
        with mock.patch.dict(os.environ, {"AETHER_SANDBOX": "chroot"}):
            with self.assertRaises(ValueError):
                sandbox_setting()

    def test_no_engine_installed_means_unavailable_and_nothing_runs(self):
        engine = FakeEngine()
        absent = ContainerRunner("docker", "img", execute=engine, which=lambda name: None)
        self.assertFalse(absent.available()[0])
        with self.assertRaises(SandboxUnavailable):
            absent.run({"a.py": b""}, COMMAND)
        self.assertEqual(engine.calls, [])

    def test_a_missing_image_is_never_pulled(self):
        engine = FakeEngine(image_present=False)
        usable, reason = runner(engine).available()
        self.assertFalse(usable)
        self.assertIn("never downloaded", reason)
        self.assertFalse([c for c in engine.calls if "pull" in c and c[1] != "run"])

    def test_a_failed_self_test_blocks_every_run(self):
        for output in (b"", b"network_blocked False\nroot_filesystem_read_only True\nnot_root True\nno_capabilities True\n",
                       b"network_blocked True\nroot_filesystem_read_only True\nnot_root True\n"):
            with self.subTest(output=output):
                engine = FakeEngine(self_test=output)
                sandbox = runner(engine)
                self.assertFalse(sandbox.available()[0])
                with self.assertRaises(SandboxUnavailable):
                    sandbox.run({"a.py": b"print(1)"}, COMMAND)
                self.assertEqual(engine.runs(), [], "the project must not have been sent to the engine")

    def test_only_allow_listed_commands_are_accepted(self):
        engine = FakeEngine()
        sandbox = runner(engine)
        for bad in (("python", "evil.py"), ("sh", "-c", "id"), ("python", "-c", "import os"), COMMAND + ("--extra",), ()):
            with self.subTest(command=bad), self.assertRaises(SandboxError):
                sandbox.run({"a.py": b""}, bad)
        self.assertEqual(engine.runs(), [])


class RestrictionTests(unittest.TestCase):
    def setUp(self):
        self.args = runner(FakeEngine()).build_args("aether-run-x", COMMAND, SandboxLimits())
        self.text = " ".join(self.args)

    def pair(self, flag):
        return self.args[self.args.index(flag) + 1]

    def test_no_network_no_privileges_read_only_root_non_root(self):
        self.assertEqual(self.pair("--network"), "none")
        self.assertIn("--read-only", self.args)
        self.assertEqual(self.pair("--cap-drop"), "ALL")
        self.assertEqual(self.pair("--security-opt"), "no-new-privileges")
        self.assertEqual(self.pair("--user"), "65534:65534")
        self.assertEqual(self.pair("--pull"), "never")

    def test_resource_limits_are_set(self):
        self.assertEqual(self.pair("--memory"), "512m")
        self.assertEqual(self.pair("--memory-swap"), "512m")   # swap equal to memory: no swap
        self.assertEqual(self.pair("--pids-limit"), "64")
        self.assertEqual(self.pair("--cpus"), "1.0")
        self.assertIn("size=64m", self.text)
        self.assertEqual(self.args[-1], "60")   # the in-container wall limit

    def test_nothing_from_the_host_is_mounted_or_shared(self):
        for forbidden in ("-v", "--volume", "--mount", "--privileged", "--device", "--pid", "--ipc", "--userns", "--env-file",
                          "--add-host", "--network=host", "-p", "--publish", "--cap-add", "docker.sock"):
            self.assertNotIn(forbidden, self.args, forbidden)
        self.assertEqual([self.args[i + 1] for i, a in enumerate(self.args) if a == "-e"], ["PYTHONDONTWRITEBYTECODE=1", "HOME=/tmp"])
        self.assertEqual(self.args.count("--tmpfs"), 2)

    def test_the_command_is_data_for_the_bootstrap_not_a_shell_string(self):
        self.assertIn("python", self.args)
        self.assertEqual(self.args[self.args.index("--entrypoint") + 1], "python")
        self.assertNotIn("sh", self.args)
        self.assertNotIn("-c " + "sh", self.text)

    def test_custom_limits_are_applied(self):
        limits = SandboxLimits(wall_seconds=5, memory_mb=64, cpus=0.5, pids=8, disk_mb=4)
        args = runner(FakeEngine()).build_args("n", COMMAND, limits)
        self.assertIn("64m", args)
        self.assertIn("0.5", args)
        self.assertIn("8", args)
        self.assertEqual(args[-1], "5")

    def test_an_invalid_engine_or_image_is_refused(self):
        with self.assertRaises(ValueError):
            ContainerRunner("lxc", "img")
        for image in ("", "has space", "a;b", "$(x)", "x" * 300, "-privileged"):
            with self.subTest(image=image), self.assertRaises(ValueError):
                ContainerRunner("docker", image)


class RunResultTests(unittest.TestCase):
    def run_with(self, result):
        engine = FakeEngine(run_result=result)
        sandbox = runner(engine)
        return sandbox.run({"tests/test_a.py": b"x"}, COMMAND), engine

    def test_status_mapping(self):
        cases = [((0, b"out", b"err", False, False), "completed"), ((1, b"", b"", False, False), "completed"),
                 ((124, b"", b"", False, False), "timeout"), ((None, b"", b"", True, False), "timeout"),
                 ((137, b"", b"", False, False), "killed"), ((-9, b"", b"", False, False), "killed"),
                 ((0, b"x", b"", False, True), "killed"), ((125, b"", b"", False, False), "error"), ((127, b"", b"", False, False), "error")]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(self.run_with(raw)[0].status, expected)

    def test_the_project_goes_in_as_a_tar_on_stdin_and_the_container_is_always_removed(self):
        result, engine = self.run_with((0, b"o", b"e", False, False))
        self.assertEqual((result.stdout, result.stderr, result.engine, result.image), ("o", "e", "docker", "aether-sandbox:py3"))
        run_index = next(i for i, c in enumerate(engine.calls) if c in engine.runs())
        archive = tarfile.open(fileobj=io.BytesIO(engine.stdins[run_index]))
        self.assertEqual(archive.getnames(), ["tests/test_a.py"])
        self.assertTrue(all(m.isreg() and m.uid == 65534 for m in archive.getmembers()))
        self.assertEqual(engine.calls[-1][1:3], ["rm", "-f"])

    def test_the_container_is_removed_even_if_the_engine_call_blows_up(self):
        engine = FakeEngine(raise_on_run=OSError("pipe broke"))
        with self.assertRaises(OSError):
            runner(engine).run({"a.py": b""}, COMMAND)
        self.assertEqual(engine.calls[-1][1:3], ["rm", "-f"])

    def test_the_self_test_runs_once_and_is_remembered(self):
        engine = FakeEngine()
        sandbox = runner(engine)
        sandbox.run({"a.py": b""}, COMMAND)
        sandbox.run({"a.py": b""}, COMMAND)
        self.assertEqual(len([c for c in engine.calls if "aether-selftest" in " ".join(c)]), 1)


class SnapshotTests(unittest.TestCase):
    def test_unsafe_names_never_enter_the_archive(self):
        for bad in ("/etc/passwd", "../x.py", "a/../../x.py", "a\\b.py", "a\0.py"):
            with self.subTest(path=bad), self.assertRaises(SandboxError):
                snapshot_tar({bad: b"x"})

    def test_size_and_count_are_capped(self):
        with self.assertRaises(SandboxError):
            snapshot_tar({"big.py": b"x" * 6_000_000})
        with self.assertRaises(SandboxError):
            snapshot_tar({f"f{n}.py": b"x" for n in range(300)})

    def test_project_snapshot_refuses_paths_outside_the_workspace(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "ws"
            root.mkdir()
            (root / "ok.py").write_text("x", encoding="utf-8")
            (Path(folder) / "outside.py").write_text("secret", encoding="utf-8")
            self.assertEqual(project_snapshot(root, ["ok.py"]), {"ok.py": b"x"})
            for bad in ("../outside.py", "missing.py", "."):
                with self.subTest(path=bad), self.assertRaises(SandboxError):
                    project_snapshot(root, [bad])


class BoundedProcessTests(unittest.TestCase):
    """Real processes, but only tiny programs defined right here (not generated code)."""

    def python(self, code):
        return [sys.executable, "-c", code]

    def test_output_is_captured_and_stdin_is_delivered(self):
        code, out, err, timed_out, flooded = bounded_process(
            self.python("import sys; d=sys.stdin.buffer.read(); print(len(d)); print('e', file=sys.stderr)"), b"abc", 20, 10_000)
        self.assertEqual((code, out.strip(), err.strip(), timed_out, flooded), (0, b"3", b"e", False, False))

    def test_a_program_that_never_ends_is_killed_at_the_time_limit(self):
        code, _, _, timed_out, _ = bounded_process(self.python("import time\nwhile True: time.sleep(0.05)"), b"", 1, 10_000)
        self.assertTrue(timed_out)
        self.assertNotEqual(code, 0)

    def test_an_output_flood_is_cut_off_and_the_process_killed(self):
        code, out, _, timed_out, flooded = bounded_process(self.python("import sys\nwhile True: sys.stdout.write('x'*65536)"), b"", 20, 20_000)
        self.assertTrue(flooded)
        self.assertFalse(timed_out)
        self.assertLessEqual(len(out), 20_000)


class NoHostExecutionTests(unittest.TestCase):
    def test_only_the_sandbox_module_can_start_processes_for_generated_code(self):
        root = Path(__file__).resolve().parent.parent
        allowed = {"aether/sandbox.py", "aether/evaluation.py"}   # evaluation runs `git rev-parse`, never project code
        for folder in ("aether", "aether_api", "aether_ui"):
            for path in (root / folder).rglob("*.py"):
                relative = path.relative_to(root).as_posix()
                text = path.read_text(encoding="utf-8")
                for token in ("subprocess", "os.system(", "os.popen(", "runpy", "exec(compile"):
                    if token in text and relative not in allowed and relative != "aether/codegen.py":
                        self.fail(f"{relative} uses {token}")
        tester = (root / "aether" / "tester.py").read_text(encoding="utf-8")
        for token in ("subprocess", "os.system", "importlib", "exec(", "eval(", "runpy"):
            self.assertNotIn(token, tester)


if __name__ == "__main__":
    unittest.main()
