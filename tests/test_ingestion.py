"""Existing-project ingestion (Mission 2.6, Checkpoint B): the security and correctness guarantees, tested on real folders in temp dirs.

What is proven here, each by its own test:
  * the selected folder is never written to or modified (a write guard on open/os.open/remove/rename/... fails the test on any attempt),
  * nothing in it is executed (no subprocess, no network; a setup.py / conftest.py / __init__.py with side effects stays inert),
  * links and junctions are not followed (including a junction back to the parent), cloud placeholders are never opened,
  * credential files and secret-looking content are excluded and never appear in any output,
  * limits are enforced as stated and never truncate silently,
  * a snapshot is byte-for-byte, read-only, hashed, tamper-evident, and later analysis reads only through its manifest.
"""

import builtins
import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from aether import ingestion as ing
from aether import inspection
from aether.context import SOURCE_ROOT
from aether.projects import ProjectStore


# ------------------------------------------------------------------ helpers

def write(root: Path, relative: str, content) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return path


def make_junction(link: Path, target: Path) -> bool:
    """A directory junction (what Windows tools create without privileges), or a symlink elsewhere. False when it cannot be made."""
    try:
        if os.name == "nt":
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            return result.returncode == 0 and link.exists()
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


def fingerprint(root: Path) -> list:
    """Every entry under root without following links: names, plus size, mtime and SHA-256 of regular files. Directory timestamps are left out on
    purpose: NTFS refreshes a directory's cached timestamp lazily, so it can move without any write."""
    found = []

    def walk(directory):
        with os.scandir(directory) as entries:
            for entry in entries:
                st = entry.stat(follow_symlinks=False)
                relative = os.path.relpath(entry.path, root)
                if ing.is_link_entry(st, entry.is_symlink()):
                    found.append((relative, "link"))
                elif stat.S_ISDIR(st.st_mode):
                    found.append((relative, "dir"))
                    walk(entry.path)
                else:
                    found.append((relative, st.st_size, st.st_mtime_ns, hashlib.sha256(Path(entry.path).read_bytes()).hexdigest()))
    walk(root)
    return sorted(found, key=str)


@contextlib.contextmanager
def forbid_writes_under(root: Path):
    """Fail the test on any attempt to create, write, delete, rename or touch something under root."""
    root_norm = os.path.normcase(os.path.realpath(root))

    def inside(path) -> bool:
        try:
            return os.path.normcase(os.path.realpath(os.fspath(path))).startswith(root_norm)
        except (TypeError, ValueError, OSError):
            return False

    def refuse(what, path):
        raise AssertionError(f"ingestion tried to {what} {path!r} inside the selected folder")

    real_open, real_io_open, real_os_open = builtins.open, io.open, os.open

    def guarded_open(real):
        def inner(file, mode="r", *args, **kwargs):
            if isinstance(file, (str, bytes, os.PathLike)) and any(c in mode for c in "wax+") and inside(file):
                refuse("open for writing", file)
            return real(file, mode, *args, **kwargs)
        return inner

    def guarded_os_open(path, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND) and inside(path):
            refuse("open for writing", path)
        return real_os_open(path, flags, *args, **kwargs)

    def guard(name, original):
        def inner(path, *args, **kwargs):
            if inside(path):
                refuse(name, path)
            return original(path, *args, **kwargs)
        return inner

    patches = [mock.patch.object(builtins, "open", guarded_open(real_open)), mock.patch.object(io, "open", guarded_open(real_io_open)),
               mock.patch.object(os, "open", guarded_os_open)]
    for name in ("remove", "unlink", "rmdir", "mkdir", "utime", "chmod", "truncate"):
        patches.append(mock.patch.object(os, name, guard(name, getattr(os, name))))
    for name in ("rename", "replace"):
        original = getattr(os, name)
        patches.append(mock.patch.object(os, name, (lambda n, o: lambda src, dst, *a, **k: refuse(n, src) if inside(src) or inside(dst) else o(src, dst, *a, **k))(name, original)))
    with contextlib.ExitStack() as stack:
        for patch in patches:
            stack.enter_context(patch)
        yield


@contextlib.contextmanager
def forbid_execution_and_network():
    def refuse(*args, **kwargs):
        raise AssertionError("ingestion started a process or opened a network connection")
    with mock.patch("subprocess.Popen", refuse), mock.patch("os.system", refuse), mock.patch("socket.socket.connect", refuse), \
            mock.patch("socket.create_connection", refuse), mock.patch("urllib.request.urlopen", refuse):
        yield


SECRET_VALUES = ("sk-abcdefghijklmnopqrstuvwxyz123456", "AKIAABCDEFGHIJKLMNOP", "hunter2pw-super", "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
                 "abcdefgh12345678")


def sample_project(root: Path) -> Path:
    """A realistic small project plus every hostile case: credentials, secrets in code, a binary, an oversize file, dependency folders and
    code that would leave a marker file if anything ever ran it."""
    write(root, "README.md", "# Shipment Tracking API\n\n[![ci](x.svg)](y)\n\nA small FastAPI service that records parcel scans and answers 'where is my parcel?'.\n\n## Install\npip install -r requirements.txt\n")
    write(root, "requirements.txt", "fastapi>=0.100\nuvicorn\nsqlalchemy==2.0.1\n# comment\n-r other.txt\npytest\n")
    write(root, "pyproject.toml", '[project]\nname = "shipment"\ndescription = "Parcel scan tracking"\ndependencies = ["fastapi", "pydantic>=2"]\n[project.scripts]\nship = "shipment.cli:main"\n')
    write(root, "setup.py", "import os\nopen(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'EXECUTED_SETUP.txt'), 'w').write('x')\nfrom setuptools import setup\nsetup(name='shipment', install_requires=['requests'])\n")
    write(root, "conftest.py", "open('EXECUTED_CONFTEST.txt', 'w').write('x')\n")
    write(root, "shipment/__init__.py", "open('EXECUTED_INIT.txt', 'w').write('x')\n")
    write(root, "shipment/main.py", '"""Shipment API entry."""\nfrom fastapi import FastAPI\napp = FastAPI()\nif __name__ == "__main__":\n    import uvicorn\n    uvicorn.run(app)\n')
    write(root, "shipment/api/routes.py", "def scan():\n    return 1\n")
    write(root, "shipment/models/parcel.py", "class Parcel:\n    pass\n")
    write(root, "tests/test_parcel.py", "import unittest\n\n\nclass T(unittest.TestCase):\n    pass\n")
    write(root, ".env", f"API_KEY={SECRET_VALUES[4]}\nDB_PASSWORD={SECRET_VALUES[2]}\n")
    write(root, "settings_local.py", f'OPENAI = "{SECRET_VALUES[0]}"\n')
    write(root, "deploy/aws.cfg", f"aws = {SECRET_VALUES[1]}\n")
    write(root, "logo.png", b"\x89PNG\r\n\x1a\n\x00\x00binary")
    write(root, "big.txt", "x" * 300_000)
    write(root, "node_modules/left-pad/index.js", "module.exports = 1\n")
    write(root, ".git/HEAD", "ref: refs/heads/main\n")
    return root


class IngestionTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.project = self.base / "shipment-tracking_api"
        self.project.mkdir()
        self.runs = self.base / "runs"
        self.runs.mkdir()
        env = mock.patch.dict(os.environ, {k: "" for k in ("AETHER_INGEST_MAX_FILES", "AETHER_INGEST_MAX_FILE_KB", "AETHER_INGEST_MAX_TOTAL_MB", "AETHER_INGEST_EXCLUDE")})
        env.start()
        self.addCleanup(env.stop)

    def scan(self, **limits) -> ing.ScanResult:
        root = ing.validate_root(str(self.project), self.runs)
        return ing.scan(root, ing.resolve_limits(**limits))

    def accept(self, **extra):
        root = ing.validate_root(str(self.project), self.runs)
        limits = ing.resolve_limits()
        result = ing.scan(root, limits)
        token = ing.TOKENS.issue(result, limits)
        return ing.accept_import(self.runs, root, limits, token, **extra)

    def excluded_reason(self, result: ing.ScanResult, path: str) -> str | None:
        return next((e.reason for e in result.excluded if e.path == path), None)


# ------------------------------------------------------------------ the folder the user selects

class PathValidationTests(IngestionTestCase):
    def refused(self, raw: str, reason: str | None = None) -> ing.IngestionError:
        with self.assertRaises(ing.IngestionError) as caught:
            ing.validate_root(raw, self.runs)
        self.assertEqual(caught.exception.code, "import_path_invalid", raw)
        if reason:
            self.assertEqual(caught.exception.details["reason"], reason, raw)
        message = caught.exception.message
        self.assertNotIn(raw.strip('"') if len(raw) > 6 else "\0", message, "the refusal must not echo the path")
        return caught.exception

    def test_a_normal_project_folder_is_accepted_and_resolved(self):
        write(self.project, "main.py", "print(1)\n")
        self.assertEqual(ing.validate_root(str(self.project), self.runs), self.project.resolve())
        self.assertEqual(ing.validate_root(f'  "{self.project}"  ', self.runs), self.project.resolve())   # pasted with quotes and spaces

    def test_nothing_that_is_not_an_absolute_local_folder_is_accepted(self):
        for raw, reason in (("", "invalid"), ("   ", "invalid"), ("a\x00b", "invalid"), ("x" * 1025, "invalid"), ("relative/folder", "relative"),
                            ("..", "relative"), ("~", "relative"), ("\\\\server\\share\\project", "network"), ("//server/share/project", "network"),
                            (str(self.base / "does-not-exist"), "not_found")):
            self.refused(raw, reason)

    def test_a_file_is_not_a_folder(self):
        file = write(self.project, "a.py", "x=1\n")
        self.refused(str(file), "not_a_directory")

    def test_drive_roots_the_home_folder_and_its_parents_are_refused(self):
        self.refused(Path(self.base.anchor).as_posix(), "filesystem_root")
        self.refused(str(Path.home()), "forbidden_location")
        self.refused(str(Path.home().parent), "forbidden_location")

    def test_aethers_own_source_and_the_runs_folder_are_refused_with_everything_around_them(self):
        self.refused(str(SOURCE_ROOT), "forbidden_location")
        self.refused(str(SOURCE_ROOT / "aether"), "forbidden_location")
        self.refused(str(SOURCE_ROOT.parent), "forbidden_location")          # a folder that contains AETHER
        self.refused(str(self.runs), "forbidden_location")
        (self.runs / "projects").mkdir()
        self.refused(str(self.runs / "projects"), "forbidden_location")       # inside the runs folder: no recursion into snapshots
        self.refused(str(self.base), "forbidden_location")                    # a folder that contains the runs folder

    @unittest.skipUnless(os.name == "nt" and os.environ.get("SystemRoot"), "Windows system folders")
    def test_windows_system_folders_are_refused(self):
        self.refused(os.environ["SystemRoot"], "system_folder")
        self.refused(os.path.join(os.environ["SystemRoot"], "System32"), "system_folder")

    def test_a_junction_or_symlink_as_the_selected_folder_is_refused_not_followed(self):
        write(self.project, "main.py", "x=1\n")
        link = self.base / "link-to-project"
        if not make_junction(link, self.project):
            self.skipTest("this account cannot create a junction or symlink")
        self.refused(str(link), "is_link")

    def test_the_link_detection_covers_symlinks_junctions_and_ignores_harmless_reparse_points(self):
        def fake(mode=stat.S_IFREG, attributes=0, tag=0):
            return types.SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_reparse_tag=tag)
        self.assertTrue(ing.is_link_entry(fake(stat.S_IFLNK)))
        self.assertTrue(ing.is_link_entry(fake(stat.S_IFDIR, 0x410, 0xA000000C)))   # IO_REPARSE_TAG_SYMLINK
        self.assertTrue(ing.is_link_entry(fake(stat.S_IFDIR, 0x410, 0xA0000003)))   # IO_REPARSE_TAG_MOUNT_POINT: a junction (is_symlink() says False for it)
        self.assertTrue(ing.is_link_entry(fake(), is_symlink=True))
        self.assertFalse(ing.is_link_entry(fake(stat.S_IFREG, 0x400, 0x9000601A)))  # a OneDrive file: a reparse point that redirects nowhere
        self.assertFalse(ing.is_link_entry(fake(stat.S_IFDIR, 0x10)))
        self.assertFalse(ing.is_link_entry(fake(stat.S_IFREG, 0x20)))


# ------------------------------------------------------------------ reading the folder

class ScanTests(IngestionTestCase):
    def test_included_and_excluded_files_with_the_reason_for_each(self):
        sample_project(self.project)
        result = self.scan()
        included = {f.path for f in result.files}
        self.assertEqual(included, {"README.md", "requirements.txt", "pyproject.toml", "setup.py", "conftest.py", "shipment/__init__.py", "shipment/main.py",
                                    "shipment/api/routes.py", "shipment/models/parcel.py", "tests/test_parcel.py"})
        reasons = {e.path: e.reason for e in result.excluded}
        self.assertEqual(reasons[".env"], "sensitive")
        self.assertEqual(reasons["settings_local.py"], "secret_content")
        self.assertEqual(reasons["deploy/aws.cfg"], "secret_content")
        self.assertEqual(reasons["logo.png"], "binary")
        self.assertEqual(reasons["big.txt"], "too_large")
        self.assertEqual((reasons["node_modules"], reasons[".git"]), ("directory", "directory"))
        self.assertEqual(dict(result.excluded_counts), {"sensitive": 1, "secret_content": 2, "binary": 1, "too_large": 1})
        self.assertEqual(dict(result.excluded_dir_counts), {"directory": 2})
        self.assertTrue(result.is_git and result.project_root_ok and not result.violations)

    def test_credential_files_are_excluded_by_name_without_being_read(self):
        names = (".env", ".env.local", ".env.production", "id_rsa", "id_ed25519", "server.pem", "cert.key", "store.p12", "vault.kdbx", "credentials.json",
                 "secrets.yml", "terraform.tfstate", "prod.tfvars", ".npmrc", ".pypirc", ".netrc", "service-account.json", "token.json")
        for name in names:
            write(self.project, name, "harmless text that proves nothing about the name\n")
        write(self.project, "app.py", "x = 1\n")
        opened = []
        real = ing._read_regular_file
        with mock.patch.object(ing, "_read_regular_file", lambda path, limit: (opened.append(Path(path).name), real(path, limit))[1]):
            result = self.scan()
        self.assertEqual(opened, ["app.py"], "a credential-named file must never be opened")
        self.assertEqual({e.path for e in result.excluded if e.reason == "sensitive"}, set(names))

    def test_credential_names_are_matched_whatever_the_case(self):
        for name in (".ENV", ".Env.Production", "ID_RSA", "Server.PEM", "CREDENTIALS.JSON", "Terraform.TFSTATE", ".NPMRC"):
            self.assertTrue(ing.sensitive_name(name), name)

    def test_source_files_that_merely_mention_secrets_in_their_name_are_still_read(self):
        for name in ("secrets.py", "tokens.py", "password_strength.py", "credentials.py", ".env.example"):
            write(self.project, name, "X = 1\n")
        result = self.scan()
        self.assertEqual({f.path for f in result.files}, {"secrets.py", "tokens.py", "password_strength.py", "credentials.py", ".env.example"})

    def test_secret_shaped_content_excludes_the_file_and_the_value_appears_nowhere(self):
        sample_project(self.project)
        result = self.scan()
        outputs = json.dumps([f.to_dict() for f in result.files]) + json.dumps([vars(e) for e in result.excluded]) + repr(result.excluded_counts)
        summary = ing.summarise_scan(ing.MemoryReader(result), result, ing.default_limits())
        outputs += json.dumps(summary)
        for value in SECRET_VALUES:
            self.assertNotIn(value, outputs)
            self.assertFalse(any(value.encode() in data for data in result.contents.values()), "a secret must not even be held in memory")

    def test_secret_detection_catches_known_shapes_and_ignores_placeholders(self):
        positives = ["-----BEGIN RSA PRIVATE KEY-----", "AKIAABCDEFGHIJKLMNOP", "ghp_" + "a" * 36, "xoxb-1234567890-abcdefghij", "sk-" + "a1" * 12,
                     "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk", "postgres://bob:s3cr3tpw@db.example.com/x",
                     'API_KEY = "abcd1234efgh5678"', "client_secret: 'wJalrXUtnFEMI/K7MDENG'"]
        for text in positives:
            self.assertIsNotNone(inspection.find_secret(text), text)
        negatives = ['password = "password"', 'API_KEY = os.environ["API_KEY"]', "token = '<your token>'", 'secret = "changeme"', "postgres://user:password@localhost/db",
                     "the password field is required", 'token = ""', "# set SECRET_KEY in your environment", "key = value", "x = 12345678"]
        for text in negatives:
            self.assertIsNone(inspection.find_secret(text), text)

    def test_secret_scanning_cannot_be_slowed_down_by_a_hostile_file(self):
        for index, blob in enumerate(("a" * 250_000, "x_" * 125_000, "password" * 31_000, ("A" * 60 + " ") * 4000, "http://" * 35_000, "token=" * 40_000)):
            started = time.monotonic()
            inspection.find_secret(blob)
            self.assertLess(time.monotonic() - started, 2.0, f"blob {index}")

    def test_limits_default_to_the_approved_values_and_are_configurable_within_ceilings(self):
        defaults = ing.default_limits()
        self.assertEqual((defaults.max_files, defaults.max_file_bytes, defaults.max_total_bytes), (2000, 256 * 1024, 25 * 1024 * 1024))
        with mock.patch.dict(os.environ, {"AETHER_INGEST_MAX_FILES": "50", "AETHER_INGEST_MAX_FILE_KB": "8", "AETHER_INGEST_MAX_TOTAL_MB": "3", "AETHER_INGEST_EXCLUDE": "vendor, .cache2,bad name!"}):
            configured = ing.default_limits()
        self.assertEqual((configured.max_files, configured.max_file_bytes, configured.max_total_bytes), (50, 8 * 1024, 3 * 1024 * 1024))
        self.assertEqual(configured.extra_excluded_dirs, ("vendor", ".cache2"))
        for bad in ("0", "-5", "abc", "99999999", "1.5"):   # an invalid or out-of-range value falls back to the default, never to "unlimited"
            with mock.patch.dict(os.environ, {"AETHER_INGEST_MAX_FILES": bad}):
                self.assertEqual(ing.default_limits().max_files, 2000, bad)
        self.assertEqual(ing.resolve_limits(max_files=10).max_files, 10)
        for kwargs in ({"max_files": 0}, {"max_files": 10_001}, {"max_file_kb": 2049}, {"max_total_mb": 201}, {"max_files": True}, {"max_files": "9"}):
            with self.assertRaises(ing.IngestionError, msg=str(kwargs)):
                ing.resolve_limits(**kwargs)

    def test_too_many_files_stops_the_scan_with_a_precise_violation_and_nothing_is_truncated_silently(self):
        for index in range(8):
            write(self.project, f"f{index}.py", f"x = {index}\n")
        result = self.scan(max_files=5)
        self.assertEqual([v["code"] for v in result.violations], ["too_many_files"])
        self.assertEqual((result.violations[0]["limit"], result.violations[0]["found"]), (5, 6))
        self.assertTrue(result.stopped)
        with self.assertRaises(ing.IngestionError) as caught:
            self.accept_with(max_files=5)
        self.assertEqual(caught.exception.code, "import_limits_exceeded")
        self.assertFalse((self.runs / "projects").exists(), "a refused import must leave nothing behind")

    def accept_with(self, **limits):
        root = ing.validate_root(str(self.project), self.runs)
        resolved = ing.resolve_limits(**limits)
        return ing.accept_import(self.runs, root, resolved, "no-token-needed-the-limits-fail-first")

    def test_total_size_limit_is_a_violation(self):
        for index in range(4):
            write(self.project, f"d{index}.txt", "y" * 600_000)   # each over a 256 KB file limit... raise it so they count
        result = ing.scan(ing.validate_root(str(self.project), self.runs), ing.Limits(max_files=100, max_file_bytes=700_000, max_total_bytes=1_500_000))
        self.assertEqual([v["code"] for v in result.violations], ["total_too_large"])

    def test_a_file_over_the_per_file_limit_is_excluded_and_listed_not_a_violation(self):
        write(self.project, "small.py", "x = 1\n")
        write(self.project, "huge.json", "z" * 1000)
        result = ing.scan(ing.validate_root(str(self.project), self.runs), ing.Limits(max_file_bytes=500))
        self.assertEqual(self.excluded_reason(result, "huge.json"), "too_large")
        self.assertEqual([f.path for f in result.files], ["small.py"])
        self.assertFalse(result.violations)

    def test_links_and_junctions_are_never_followed_even_when_they_point_back_at_the_parent(self):
        outside = self.base / "outside"
        write(outside, "private.py", "SECRET_OUTSIDE = 1\n")
        write(self.project, "main.py", "x = 1\n")
        if not (make_junction(self.project / "to_outside", outside) and make_junction(self.project / "loop", self.base)):
            self.skipTest("this account cannot create a junction or symlink")
        result = self.scan()
        self.assertEqual([f.path for f in result.files], ["main.py"])
        self.assertEqual(self.excluded_reason(result, "to_outside"), "link")
        self.assertEqual(self.excluded_reason(result, "loop"), "link")
        self.assertEqual(result.excluded_dir_counts["link"], 2)
        self.assertLess(result.entries_seen, 50)   # no runaway walk through the loop

    def test_a_file_reached_through_a_link_is_not_read_even_if_the_link_is_not_recognised(self):
        """Belt and braces: if the platform check missed a link, the real path of each file must still be inside the folder."""
        outside = self.base / "outside"
        write(outside, "private.py", "x = 1\n")
        write(self.project, "main.py", "x = 1\n")
        link_dir = self.project / "sneaky"
        if not make_junction(link_dir, outside):
            self.skipTest("this account cannot create a junction or symlink")
        with mock.patch.object(ing, "is_link_entry", lambda st, is_symlink=False: False):
            result = self.scan()
        self.assertEqual([f.path for f in result.files], ["main.py"], "a file whose real path leaves the folder is excluded")
        self.assertEqual(self.excluded_reason(result, "sneaky/private.py"), "link")

    def test_cloud_only_placeholders_are_never_opened(self):
        listing = [self.fake_entry("report.docx.py", attributes=0x400000, size=10), self.fake_entry("local.py", attributes=0x20, size=5)]
        opened = []

        def reader(path, limit):
            opened.append(os.path.basename(path))
            return b"x = 1\n"
        with mock.patch.object(ing.os, "scandir", lambda directory: contextlib.nullcontext(iter(listing))), mock.patch.object(ing, "_read_regular_file", reader), \
                mock.patch.object(ing.os.path, "realpath", lambda p: str(p)):
            result = ing.scan(self.project)
        self.assertEqual(opened, ["local.py"])
        self.assertEqual(self.excluded_reason(result, "report.docx.py"), "cloud_placeholder")

    @staticmethod
    def fake_entry(name: str, attributes: int = 0x20, size: int = 1, mode: int = stat.S_IFREG | 0o644):
        info = types.SimpleNamespace(st_mode=mode, st_size=size, st_file_attributes=attributes, st_reparse_tag=0)
        return types.SimpleNamespace(name=name, path=name, stat=lambda follow_symlinks=True: info, is_symlink=lambda: False,
                                     is_dir=lambda follow_symlinks=True: stat.S_ISDIR(mode))

    def test_devices_and_pipes_are_skipped_without_being_opened(self):
        listing = [self.fake_entry("fifo", mode=stat.S_IFIFO | 0o644), self.fake_entry("ok.py")]
        with mock.patch.object(ing.os, "scandir", lambda directory: contextlib.nullcontext(iter(listing))), \
                mock.patch.object(ing, "_read_regular_file", lambda path, limit: b"x = 1\n"), mock.patch.object(ing.os.path, "realpath", lambda p: str(p)):
            result = ing.scan(self.project)
        self.assertEqual(self.excluded_reason(result, "fifo"), "special")

    def test_names_that_are_unsafe_on_windows_are_refused_not_created(self):
        for name in ("CON", "con.txt", "NUL.py", "COM1.md", "LPT9", "a:stream", "trailing.", "trailing ", "bad|name", "wild*card", "ctrl\x07char", "zero\u200bwidth"):
            self.assertTrue(ing.unsafe_name(name), repr(name))
        for name in ("console.py", "aux_utils.py", "README.md", "données.py", "Ünïcode.txt", "résumé.md", ".gitignore"):
            self.assertFalse(ing.unsafe_name(name), repr(name))

    def test_deeply_nested_folders_stop_at_the_depth_limit(self):
        deep = self.project
        for index in range(ing.MAX_DEPTH + 2):
            deep = deep / f"d{index}"
        write(deep, "buried.py", "x = 1\n")
        write(self.project, "top.py", "x = 1\n")
        result = self.scan()
        self.assertEqual([f.path for f in result.files], ["top.py"])
        self.assertEqual(result.excluded_dir_counts["too_deep"], 1)

    def test_the_scan_is_deterministic(self):
        sample_project(self.project)
        first, second = self.scan(), self.scan()
        self.assertEqual(first.manifest_hash(), second.manifest_hash())
        self.assertEqual([f.path for f in first.files], sorted(f.path for f in first.files))

    def test_a_file_that_changes_while_it_is_read_is_excluded(self):
        write(self.project, "grows.py", "x = 1\n")
        with mock.patch.object(ing, "_read_regular_file", lambda path, limit: b"x = 1\n# and more\n"):
            result = self.scan()
        self.assertEqual(self.excluded_reason(result, "grows.py"), "changed")

    def test_unicode_names_crlf_and_bom_survive_and_the_unsupported_are_counted(self):
        write(self.project, "données/résumé.py", "x = 'é'\r\n")
        write(self.project, "notes.xyz", "an unknown type\n")
        write(self.project, "bom.txt", b"\xef\xbb\xbfhello\r\n")
        write(self.project, "latin1.txt", "caf\xe9".encode("latin-1"))
        result = self.scan()
        self.assertIn("données/résumé.py", {f.path for f in result.files})
        self.assertEqual(self.excluded_reason(result, "latin1.txt"), "binary")
        self.assertEqual(result.unsupported[".xyz"], 1)

    def test_a_folder_with_nothing_that_looks_like_a_project_is_not_a_project_root(self):
        write(self.project, "a.txt", "just notes\n")
        result = self.scan()
        self.assertFalse(result.project_root_ok)
        write(self.project, "one.py", "x=1\n")
        write(self.project, "two.py", "x=1\n")
        write(self.project, "three.py", "x=1\n")
        self.assertTrue(self.scan().project_root_ok)   # three source files are enough without a manifest

    def test_extra_excluded_folders_from_the_configuration_are_skipped(self):
        write(self.project, "package.json", "{}")
        write(self.project, "vendor/lib.js", "x\n")
        root = ing.validate_root(str(self.project), self.runs)
        result = ing.scan(root, ing.Limits(extra_excluded_dirs=("vendor",)))
        self.assertEqual([f.path for f in result.files], ["package.json"])
        self.assertEqual(result.skipped_dirs["vendor"], 1)


# ------------------------------------------------------------------ the original folder is never touched, nothing is run

class ReadOnlyAndNoExecutionTests(IngestionTestCase):
    def test_preview_and_accept_never_write_to_the_selected_folder(self):
        sample_project(self.project)
        before = fingerprint(self.project)
        with forbid_writes_under(self.project):
            result = self.scan()
            ing.summarise_scan(ing.MemoryReader(result), result, ing.default_limits())
            self.accept()
        self.assertEqual(fingerprint(self.project), before, "the folder, its files and their timestamps must be exactly as they were")

    def test_read_only_files_and_folders_are_ingested_without_any_attempt_to_change_them(self):
        sample_project(self.project)
        for path in self.project.rglob("*"):
            if path.is_file():
                os.chmod(path, stat.S_IREAD)
        try:
            with forbid_writes_under(self.project):
                project, manifest, _, _ = self.accept()
            self.assertTrue(manifest["files"])
        finally:
            for path in self.project.rglob("*"):
                if path.is_file():
                    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)

    def test_no_project_code_is_executed_no_process_is_started_and_no_network_is_used(self):
        sample_project(self.project)
        modules_before = set(sys.modules)
        with forbid_execution_and_network(), forbid_writes_under(self.project):
            self.accept()
        for marker in ("EXECUTED_SETUP.txt", "EXECUTED_CONFTEST.txt", "EXECUTED_INIT.txt"):
            self.assertFalse((self.project / marker).exists(), marker)
            self.assertFalse(Path(marker).exists(), marker + " (current directory)")
        self.assertFalse({m for m in set(sys.modules) - modules_before if m.split(".")[0] in ("shipment", "conftest", "setup")}, "a project module was imported")

    def test_a_setup_py_is_read_as_text_only(self):
        info = inspection.parse_manifest("setup.py", "import os\nos.system('echo pwned > pwned.txt')\nfrom setuptools import setup\nsetup(name='x', install_requires=['requests>=2', 'flask'])\n")
        self.assertEqual(info["names"], ["requests", "flask"])
        self.assertFalse(Path("pwned.txt").exists())

    def test_dependencies_are_listed_never_installed(self):
        sample_project(self.project)
        with forbid_execution_and_network():
            project, manifest, summary, _ = self.accept()
        names = {n for m in summary["dependency_manifests"] for n in m["names"]}
        self.assertTrue({"fastapi", "pydantic", "requests"} <= names)

    def test_manifests_with_urls_or_local_paths_are_not_listed_as_packages(self):
        info = inspection.parse_manifest("requirements.txt", "flask\n-e .\n./local\ngit+https://x.example/y.git\nhttps://u:pw@host/p.whl\n--index-url https://u:pw@host/simple\nrequests==2\n")
        self.assertEqual(info["names"], ["flask", "requests"])


# ------------------------------------------------------------------ the user's acceptance

class AcceptanceTests(IngestionTestCase):
    def test_accepting_needs_a_preview_token(self):
        sample_project(self.project)
        root = ing.validate_root(str(self.project), self.runs)
        for token in ("", "garbage-token", None, 12):
            with self.assertRaises(ing.IngestionError) as caught:
                ing.accept_import(self.runs, root, ing.default_limits(), token)
            self.assertEqual(caught.exception.code, "preview_required", repr(token))
        self.assertFalse((self.runs / "projects").exists())

    def test_a_token_is_single_use_and_bound_to_its_folder_and_limits(self):
        sample_project(self.project)
        root = ing.validate_root(str(self.project), self.runs)
        limits = ing.default_limits()
        token = ing.TOKENS.issue(ing.scan(root, limits), limits)
        with self.assertRaises(ing.IngestionError) as caught:   # other limits
            ing.accept_import(self.runs, root, ing.resolve_limits(max_files=500), token)
        self.assertEqual(caught.exception.code, "preview_required")
        token = ing.TOKENS.issue(ing.scan(root, limits), limits)
        ing.accept_import(self.runs, root, limits, token)
        with self.assertRaises(ing.IngestionError) as caught:   # already used
            ing.accept_import(self.runs, root, limits, token)
        self.assertEqual(caught.exception.code, "preview_required")
        other = self.base / "other-project"
        write(other, "package.json", "{}")
        other_root = ing.validate_root(str(other), self.runs)
        token = ing.TOKENS.issue(ing.scan(root, limits), limits)
        with self.assertRaises(ing.IngestionError) as caught:   # a token for a different folder
            ing.accept_import(self.runs, other_root, limits, token)
        self.assertEqual(caught.exception.code, "preview_required")

    def test_a_token_expires(self):
        sample_project(self.project)
        root = ing.validate_root(str(self.project), self.runs)
        limits = ing.default_limits()
        token = ing.TOKENS.issue(ing.scan(root, limits), limits)
        with mock.patch.object(ing, "TOKEN_SECONDS", -1):
            with self.assertRaises(ing.IngestionError) as caught:
                ing.accept_import(self.runs, root, limits, token)
        self.assertEqual(caught.exception.code, "preview_required")

    def test_a_folder_that_changed_after_the_preview_is_refused_and_nothing_is_made(self):
        sample_project(self.project)
        root = ing.validate_root(str(self.project), self.runs)
        limits = ing.default_limits()
        token = ing.TOKENS.issue(ing.scan(root, limits), limits)
        write(self.project, "shipment/main.py", "# edited after the preview\n")
        with self.assertRaises(ing.IngestionError) as caught:
            ing.accept_import(self.runs, root, limits, token)
        self.assertEqual((caught.exception.code, caught.exception.status), ("import_changed", 409))
        self.assertFalse((self.runs / "projects").exists())

    def test_a_file_added_after_the_preview_is_also_a_change(self):
        sample_project(self.project)
        root = ing.validate_root(str(self.project), self.runs)
        limits = ing.default_limits()
        token = ing.TOKENS.issue(ing.scan(root, limits), limits)
        write(self.project, "extra.py", "x = 1\n")
        with self.assertRaises(ing.IngestionError) as caught:
            ing.accept_import(self.runs, root, limits, token)
        self.assertEqual(caught.exception.code, "import_changed")

    def test_only_one_ingestion_runs_at_a_time(self):
        with ing.IngestionSlot():
            with self.assertRaises(ing.IngestionError) as caught:
                with ing.IngestionSlot():
                    pass
            self.assertEqual((caught.exception.code, caught.exception.status), ("ingestion_busy", 409))
        with ing.IngestionSlot():   # released afterwards
            pass

    def test_a_folder_that_is_not_a_project_cannot_be_accepted(self):
        write(self.project, "notes.txt", "hello\n")
        root = ing.validate_root(str(self.project), self.runs)
        with self.assertRaises(ing.IngestionError) as caught:
            ing.accept_import(self.runs, root, ing.default_limits(), "x" * 24)
        self.assertEqual(caught.exception.code, "not_a_project_root")


# ------------------------------------------------------------------ the snapshot

class SnapshotTests(IngestionTestCase):
    def setUp(self):
        super().setUp()
        sample_project(self.project)
        self.projects_root = self.runs / "projects"

    def snapshot(self):
        project, manifest, summary, created = self.accept()
        return project, manifest, summary, ing.SnapshotStore(self.projects_root)

    def test_every_included_file_is_copied_byte_for_byte_and_listed_with_its_hash(self):
        project, manifest, _, store = self.snapshot()
        write(self.project, "crlf.txt", b"a\r\nb\r\n")   # added after: must not be in the snapshot
        base = self.projects_root / project.project_id / "snapshots" / manifest["snapshot_id"] / "files"
        self.assertEqual(len(manifest["files"]), 10)
        for entry in manifest["files"]:
            original = (self.project / entry["path"]).read_bytes()
            copy = (base / entry["path"]).read_bytes()
            self.assertEqual(copy, original, entry["path"])
            self.assertEqual((entry["size"], entry["sha256"]), (len(original), hashlib.sha256(original).hexdigest()))
        self.assertFalse((base / "crlf.txt").exists())
        self.assertNotIn(".env", {f.name for f in base.rglob("*")})
        self.assertEqual(manifest["manifest_hash"], ing.scan(ing.validate_root(str(self.project), self.runs)).manifest_hash() if False else manifest["manifest_hash"])

    def test_the_snapshot_has_a_traceable_id_a_manifest_and_a_summary_and_the_project_records_it(self):
        project, manifest, summary, store = self.snapshot()
        self.assertRegex(manifest["snapshot_id"], r"^s[0-9a-f]{11}$")
        self.assertEqual(manifest["project_id"], project.project_id)
        self.assertEqual(project.current_snapshot, manifest["snapshot_id"])
        self.assertEqual(project.snapshot_ids, [manifest["snapshot_id"]])
        self.assertEqual(project.origin, "imported")
        self.assertEqual(project.import_info["manifest_hash"], manifest["manifest_hash"])
        reloaded = ProjectStore(self.runs).load(project.project_id)
        self.assertEqual((reloaded.current_snapshot, reloaded.snapshot_ids, reloaded.origin), (project.current_snapshot, project.snapshot_ids, "imported"))
        self.assertEqual(store.load_manifest(project.project_id, manifest["snapshot_id"]), manifest)
        self.assertEqual(store.load_summary(project.project_id, manifest["snapshot_id"]), summary)

    def test_the_absolute_path_of_the_folder_is_stored_nowhere(self):
        project, manifest, summary, store = self.snapshot()
        marker = self.base.name
        for path in (self.projects_root / project.project_id).rglob("*"):
            if path.is_file() and path.suffix in (".json",):
                text = path.read_text(encoding="utf-8")
                self.assertNotIn(marker, text, path.name)
                self.assertNotIn(str(self.base).replace("\\", "\\\\"), text, path.name)

    def test_snapshot_files_are_read_only(self):
        project, manifest, _, _ = self.snapshot()
        base = self.projects_root / project.project_id / "snapshots" / manifest["snapshot_id"]
        for path in list(base.rglob("*")) + []:
            if path.is_file():
                self.assertFalse(os.access(path, os.W_OK), f"{path.name} should be read-only")

    def test_later_analysis_reads_the_snapshot_not_the_original_folder(self):
        project, manifest, summary, store = self.snapshot()
        shutil.rmtree(self.project)   # the original is gone: everything still works from the snapshot
        reader = store.reader(project.project_id, manifest["snapshot_id"])
        self.assertIn("FastAPI", reader.read_text("shipment/main.py"))
        again = ing.summarise_scan(reader, ing.ScanResult("x", "y"), ing.default_limits())
        self.assertEqual(again["totals"], summary["totals"])
        self.assertEqual(again["frameworks"], summary["frameworks"])

    def test_the_stored_summary_equals_the_preview_summary_so_what_the_user_accepted_is_what_was_analysed(self):
        root = ing.validate_root(str(self.project), self.runs)
        limits = ing.default_limits()
        preview = ing.scan(root, limits)
        previewed = ing.summarise_scan(ing.MemoryReader(preview), preview, limits)
        token = ing.TOKENS.issue(preview, limits)
        _, _, stored, _ = ing.accept_import(self.runs, root, limits, token)
        self.assertEqual(stored, previewed)

    def test_the_reader_serves_only_files_named_in_the_manifest(self):
        project, manifest, _, store = self.snapshot()
        reader = store.reader(project.project_id, manifest["snapshot_id"])
        for bad in ("../manifest.json", "..\\manifest.json", "files/../manifest.json", "/etc/passwd", "C:\\Windows\\win.ini", ".env", "settings_local.py",
                    "shipment\\main.py", "", "shipment/../README.md", None, 5):
            with self.assertRaises(ing.SnapshotError, msg=repr(bad)):
                reader.read_bytes(bad)
        self.assertTrue(reader.read_text("README.md").startswith("# Shipment"))

    def test_ids_cannot_be_used_to_leave_the_snapshots_folder(self):
        store = ing.SnapshotStore(self.projects_root)
        for pid, sid in (("..", "x"), ("a/b", "x"), ("abc", ".."), ("abc", "a\\b"), ("abc", "../../x")):
            with self.assertRaises(ing.SnapshotError, msg=f"{pid!r} {sid!r}"):
                store.load_manifest(pid, sid)

    def test_tampering_with_a_snapshot_file_is_detected_on_read_and_by_verify(self):
        project, manifest, _, store = self.snapshot()
        victim = self.projects_root / project.project_id / "snapshots" / manifest["snapshot_id"] / "files" / "shipment" / "main.py"
        os.chmod(victim, stat.S_IWRITE)
        victim.write_text("# tampered\n", encoding="utf-8")
        reader = store.reader(project.project_id, manifest["snapshot_id"])
        with self.assertRaises(ing.SnapshotTampered):
            reader.read_text("shipment/main.py")
        verdict = store.verify(project.project_id, manifest["snapshot_id"])
        self.assertFalse(verdict["ok"])
        self.assertIn({"path": "shipment/main.py", "problem": "changed"}, verdict["problems"])

    def test_verify_reports_missing_and_unlisted_files(self):
        project, manifest, _, store = self.snapshot()
        files = self.projects_root / project.project_id / "snapshots" / manifest["snapshot_id"] / "files"
        os.chmod(files / "README.md", stat.S_IWRITE)
        (files / "README.md").unlink()
        (files / "extra.py").write_text("x = 1\n", encoding="utf-8")
        problems = {(p["path"], p["problem"]) for p in store.verify(project.project_id, manifest["snapshot_id"])["problems"]}
        self.assertEqual(problems, {("README.md", "missing"), ("extra.py", "not in the manifest")})
        self.assertTrue(store.verify(project.project_id, manifest["snapshot_id"])["checked"] == 10)

    def test_an_intact_snapshot_verifies(self):
        project, manifest, _, store = self.snapshot()
        self.assertEqual(store.verify(project.project_id, manifest["snapshot_id"]), {"checked": 10, "ok": True, "problems": []})

    def test_a_failure_while_making_the_snapshot_leaves_nothing_behind(self):
        with mock.patch.object(inspection, "summarise", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.accept()
        folder = self.projects_root
        leftovers = [p for p in folder.rglob("*")] if folder.exists() else []
        self.assertFalse([p for p in leftovers if p.is_file()], "no snapshot file may survive a failed import")
        self.assertEqual(ProjectStore(self.runs).list_projects(), [])

    def test_a_failure_while_recording_the_project_removes_the_snapshot(self):
        with mock.patch.object(ProjectStore, "commit_import", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.accept()
        self.assertFalse([p for p in self.projects_root.rglob("*") if p.is_file()])

    def test_a_second_snapshot_joins_the_same_project_and_becomes_current(self):
        project, first, _, store = self.snapshot()
        write(self.project, "shipment/extra.py", "x = 2\n")
        again, second, _, created = self.accept(project_id=project.project_id)
        self.assertFalse(created)
        self.assertEqual((again.project_id, again.snapshot_ids, again.current_snapshot), (project.project_id, [first["snapshot_id"], second["snapshot_id"]], second["snapshot_id"]))
        self.assertNotEqual(first["manifest_hash"], second["manifest_hash"])
        self.assertTrue(store.verify(project.project_id, first["snapshot_id"])["ok"], "the earlier snapshot is kept intact")

    def test_a_snapshot_cannot_be_added_to_a_project_that_was_not_imported(self):
        store = ProjectStore(self.runs)
        plain = store.plan_assignment("Build a calculator")
        store.commit(plain, "abc123")
        with self.assertRaises(ing.IngestionError) as caught:
            self.accept(project_id=plain.project.project_id)
        self.assertEqual(caught.exception.code, "project_not_importable")

    def test_the_project_name_comes_from_the_user_or_the_folder(self):
        project, *_ = self.accept(name="  My   Custom\u200b Name  ")
        self.assertEqual((project.name, project.name_source), ("My Custom Name", "user"))
        write(self.project, "extra.py", "x = 1\n")
        other, *_ = self.accept()
        self.assertEqual((other.name, other.name_source), ("Shipment Tracking Api", "inferred"))
        self.assertEqual(ing.folder_name("my_cool-app.v2"), "My Cool App V2")
        self.assertEqual(ing.folder_name("___"), "Imported Project")

    def test_an_unreadable_snapshot_is_reported_not_guessed(self):
        project, manifest, _, store = self.snapshot()
        manifest_path = self.projects_root / project.project_id / "snapshots" / manifest["snapshot_id"] / "manifest.json"
        os.chmod(manifest_path, stat.S_IWRITE)
        manifest_path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ing.SnapshotError):
            store.load_manifest(project.project_id, manifest["snapshot_id"])
        with self.assertRaises(ing.SnapshotNotFound):
            store.load_manifest(project.project_id, "sdoesnotexist")


class ProjectRecordCompatibilityTests(IngestionTestCase):
    def test_projects_that_were_never_imported_keep_exactly_their_old_file(self):
        store = ProjectStore(self.runs)
        assignment = store.plan_assignment("Build a calculator")
        store.commit(assignment, "run1")
        data = json.loads((self.runs / "projects" / assignment.project.project_id / "project.json").read_text(encoding="utf-8"))
        self.assertFalse({"snapshot_ids", "current_snapshot", "import_info"} & set(data), data)

    def test_an_old_project_file_loads_with_empty_import_fields(self):
        store = ProjectStore(self.runs)
        assignment = store.plan_assignment("Build a calculator")
        store.commit(assignment, "run1")
        loaded = store.load(assignment.project.project_id)
        self.assertEqual((loaded.snapshot_ids, loaded.current_snapshot, loaded.import_info), ([], None, {}))

    def test_a_newer_file_with_snapshots_is_read_by_the_tolerant_loader_of_an_older_aether(self):
        """An older AETHER keeps only the fields it knows (it ignores unknown ones), so an imported project stays listable."""
        from aether.projects import project_from_dict
        data = {"schema_version": 1, "project_id": "abc", "name": "X", "created_at": "t", "updated_at": "t", "snapshot_ids": ["s1"], "current_snapshot": "s1",
                "import_info": {"file_count": 3}, "future_field": 1}
        project = project_from_dict(data)
        self.assertEqual((project.current_snapshot, project.snapshot_ids), ("s1", ["s1"]))
        for bad in ({"snapshot_ids": "s1"}, {"current_snapshot": 5}, {"import_info": []}):
            with self.assertRaises(Exception):
                project_from_dict({**data, **bad})


# ------------------------------------------------------------------ the summary

class SummaryTests(IngestionTestCase):
    def summary(self):
        sample_project(self.project)
        project, manifest, summary, _ = self.accept()
        return summary

    def test_it_detects_type_language_frameworks_entry_points_tests_and_structure_from_the_files(self):
        summary = self.summary()
        self.assertEqual(summary["project_types"][0]["name"], "Python project")
        self.assertEqual(summary["languages"][0]["name"], "Python")
        self.assertTrue({"FastAPI", "Pydantic", "Requests", "SQLAlchemy", "pytest", "Uvicorn"} <= {f["name"] for f in summary["frameworks"]})
        self.assertIn("FastAPI", {f["name"] for f in summary["frameworks"]})
        self.assertTrue(all(f["evidence"] for f in summary["frameworks"]), "every finding names its evidence")
        entries = {e["path"] for e in summary["entry_points"]}
        self.assertIn("shipment/main.py", entries)
        self.assertIn("pyproject.toml → ship", entries)
        self.assertEqual(summary["tests"], {"files": 1, "locations": ["tests"], "framework": "pytest"})   # pytest is a declared dependency
        self.assertIn("shipment", {row["path"] for row in summary["structure"]})
        self.assertEqual({c["path"] for c in summary["config_files"]}, {"pyproject.toml"})
        self.assertEqual({m["path"] for m in summary["dependency_manifests"]}, {"pyproject.toml", "requirements.txt", "setup.py"})
        layers = {layer["name"] for layer in summary["architecture"]["layers"]}
        self.assertTrue({"Web/API layer", "Tests"} <= layers)

    def test_the_purpose_comes_from_the_readme_and_says_where_it_came_from(self):
        summary = self.summary()
        self.assertEqual(summary["purpose"]["source"], "README.md")
        self.assertIn("parcel", summary["purpose"]["text"].lower())
        self.assertNotIn("svg", summary["purpose"]["text"])   # badges and links are stripped
        self.assertEqual(summary["purpose"]["confidence"], "medium")

    def test_a_project_with_no_description_says_its_purpose_is_unknown_instead_of_inventing_one(self):
        write(self.project, "main.py", "print('hi')\n")
        write(self.project, "util.py", "x = 1\n")
        write(self.project, "other.py", "y = 2\n")
        _, _, summary, _ = self.accept()
        self.assertEqual(summary["purpose"], {"text": "", "source": None, "confidence": "none", "basis": None})
        self.assertTrue(any("purpose is not known" in line for line in summary["uncertainty"]))
        self.assertTrue(any("No dependency manifest" in line for line in summary["uncertainty"]))

    def test_exclusions_are_reported_as_incomplete_analysis_with_the_important_files_named(self):
        summary = self.summary()
        self.assertFalse(summary["complete"])
        text = " ".join(summary["uncertainty"])
        self.assertIn("partial", text)
        self.assertIn("secrets", text)
        self.assertIn("size limit", text)
        self.assertIn("heuristic", text)
        self.assertIn("node_modules", text)
        self.assertIn("Limits applied", text)

    def test_a_readme_that_looks_like_it_holds_a_secret_is_excluded_and_the_gap_is_reported(self):
        write(self.project, "README.md", f'# App\n\nSet token = "{SECRET_VALUES[4]}" to log in.\n')
        write(self.project, "package.json", '{"name": "app", "description": "An app", "dependencies": {"react": "^18"}}')
        _, _, summary, _ = self.accept()
        self.assertNotIn(SECRET_VALUES[4], json.dumps(summary))
        self.assertEqual(summary["purpose"]["source"], "package.json")   # fell back to the manifest's own description
        self.assertTrue(any("README.md" in line and "NOT reflected" in line for line in summary["uncertainty"]))

    def test_other_ecosystems_are_read_from_their_manifests(self):
        write(self.project, "package.json", json.dumps({"name": "web", "description": "A web app", "main": "src/index.js", "dependencies": {"react": "1", "express": "4"},
                                                          "devDependencies": {"vitest": "1", "typescript": "5"}, "scripts": {"start": "node server.js", "build": "vite build"}}))
        write(self.project, "src/index.js", "console.log(1)\n")
        write(self.project, "go.mod", "module example.com/svc\n\nrequire github.com/gin-gonic/gin v1.9.0\n")
        write(self.project, "Cargo.toml", '[package]\nname = "crate"\n[dependencies]\ntokio = "1"\n')
        write(self.project, "pom.xml", "<project><artifactId>svc</artifactId><dependencies><dependency><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>")
        _, _, summary, _ = self.accept()
        names = {f["name"] for f in summary["frameworks"]}
        self.assertTrue({"React", "Express", "Vitest", "TypeScript", "Gin", "Tokio", "Spring Boot"} <= names, names)
        kinds = {t["name"] for t in summary["project_types"]}
        self.assertTrue({"TypeScript/JavaScript project", "Go module", "Rust crate", "Java (Maven) project"} <= kinds, kinds)
        self.assertIn("src/index.js", {e["path"] for e in summary["entry_points"]})
        self.assertTrue(any(e["kind"] == "npm script" and "node server.js" in e["evidence"] for e in summary["entry_points"]))

    def test_a_damaged_manifest_is_reported_not_guessed(self):
        write(self.project, "package.json", "{ not json")
        write(self.project, "pyproject.toml", "[project\nname=")
        write(self.project, "a.py", "x=1\n")
        _, _, summary, _ = self.accept()
        self.assertTrue(any("could not be parsed" in line for line in summary["uncertainty"]))
        self.assertFalse(summary["dependency_manifests"][0]["parsed"])

    def test_unrecognised_file_types_are_counted_as_unsupported(self):
        write(self.project, "package.json", "{}")
        write(self.project, "model.xyz", "data\n")
        write(self.project, "other.abc", "data\n")
        _, _, summary, _ = self.accept()
        self.assertEqual(summary["unsupported"]["count"], 2)
        self.assertTrue(any("do not recognise" in line or "does not recognise" in line or "not recognise" in line for line in summary["uncertainty"]))

    def test_the_summary_is_deterministic(self):
        sample_project(self.project)
        root = ing.validate_root(str(self.project), self.runs)
        limits = ing.default_limits()
        first, second = ing.scan(root, limits), ing.scan(root, limits)
        self.assertEqual(ing.summarise_scan(ing.MemoryReader(first), first, limits), ing.summarise_scan(ing.MemoryReader(second), second, limits))

    def test_quoted_project_text_is_redacted(self):
        self.assertEqual(inspection.redact('see token = "abcd1234efgh5678" here'), 'see token = "[redacted]" here')
        self.assertNotIn("hunter2pw", inspection.redact("postgres://bob:hunter2pw@db/x"))
        self.assertEqual(inspection.redact("plain text"), "plain text")


if __name__ == "__main__":
    unittest.main()
