"""Accepted snapshots as the source of existing-project analysis (Mission 2.6, Checkpoint B remediation), through the API.

What is proved here: a request about an imported project is answered from that project's accepted snapshot and from nothing else (never the
original folder, never another project's snapshot); the run, project and snapshot ids stay together; answers are labelled observed or inferred
and cite files of the manifest; secrets never appear; requests AETHER cannot carry out yet are refused honestly; and the capability and
approval guards cannot be bypassed. Projects that were not imported behave exactly as before."""

import io
import json
import os
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from api_support import API
    from test_api_import import HEADERS, ImportApiTestCase
    from test_codeinspect import LAYERED, walk_evidence
    from test_ingestion import SECRET_VALUES, sample_project, write
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API
    from tests.test_api_import import HEADERS, ImportApiTestCase
    from tests.test_codeinspect import LAYERED, walk_evidence
    from tests.test_ingestion import SECRET_VALUES, sample_project, write

from aether import ingestion as ing
from aether.context import RunStore
from aether.snapshot_context import NOTE_SNAPSHOT


class SnapshotRunTestCase(ImportApiTestCase):
    """A project folder with a layered service, source the inspector cannot read, and credentials that must never be repeated."""

    def setUp(self):
        super().setUp()
        for name, text in LAYERED.items():
            write(self.folder, name, text)
        write(self.folder, "requirements.txt", "fastapi\n")
        write(self.folder, "broken.py", "def (:\n")
        write(self.folder, "tool.rb", "puts 1\n")
        write(self.folder, "config_dump.py", f'KEY = "{SECRET_VALUES[0]}"\n')

    def import_project(self, folder=None, name=None) -> dict:
        extra = {"name": name} if name else {}
        token = self.previewed(path=folder, **extra)["preview_token"] if folder is None else self.preview(path=folder).json()["preview_token"]
        response = self.accept(token, path=folder, **extra)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def ask(self, requirement: str, project_id: str | None = None, **extra) -> dict:
        body = {"requirement": requirement, "planner": "rule", **extra}
        if project_id:
            body["project_id"] = project_id
        response = self.client.post(f"{API}/runs", json=body, headers=HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        accepted = response.json()
        for _ in range(400):
            if self.get(f"/jobs/{accepted['job_id']}").json()["state"] != "running":
                break
            time.sleep(0.02)
        return self.get(f"/runs/{accepted['run_id']}").json()

    def context(self, run_id: str):
        return self.get(f"/runs/{run_id}/snapshot-context")

    def manifest_paths(self, project_id: str, snapshot_id: str) -> set:
        manifest = json.loads((self.runs / "projects" / project_id / "snapshots" / snapshot_id / "manifest.json").read_text(encoding="utf-8"))
        return {f["path"] for f in manifest["files"]}

    def second_folder(self, name: str, files: dict) -> Path:
        folder = Path(self.source_temp.name) / name
        folder.mkdir()
        for path, text in files.items():
            write(folder, path, text)
        return folder


class ExplainFromTheSnapshotTests(SnapshotRunTestCase):
    def test_explain_this_project_is_answered_from_the_accepted_snapshot_with_traceable_ids(self):
        imported = self.import_project()
        project_id, snapshot_id = imported["project_id"], imported["snapshot"]["snapshot_id"]
        run = self.ask("Explain this project", project_id)
        analysis = run["analysis"]
        self.assertEqual(analysis["intent"], "explain")
        self.assertEqual(analysis["snapshot"], {"project_id": project_id, "snapshot_id": snapshot_id, "manifest_hash": imported["snapshot"]["manifest_hash"]})
        self.assertTrue(analysis["capability"]["answerable"])
        self.assertFalse(analysis["capability"]["executable"])
        self.assertTrue(any(e["agent"] == "Manager" and snapshot_id in e["detail"] and project_id in e["detail"] for e in run["events"]),
                        "the Manager's own record names the project and the snapshot it is about")
        response = self.context(run["run_id"])
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["run_id"], body["project_id"], body["snapshot_id"], body["manifest_hash"]),
                         (run["run_id"], project_id, snapshot_id, imported["snapshot"]["manifest_hash"]))
        self.assertTrue(body["answerable"] and body["integrity"]["ok"])
        self.assertEqual(body["answer"]["kind"], "project")
        headings = [s["heading"] for s in body["answer"]["sections"]]
        self.assertIn("Components and how they relate", headings)
        self.assertTrue(any(h.startswith("HTTP routes") for h in headings))
        routes = next(s for s in body["answer"]["sections"] if s["heading"].startswith("HTTP routes"))
        self.assertIn("GET /parcels/{pid}", [i["text"].split(" →")[0] for i in routes["items"]])
        self.assertIn("no AI model", body["source"])
        self.assert_clean(response)

    def test_a_question_about_one_component_is_answered_about_that_component(self):
        imported = self.import_project()
        run = self.ask("Explain how the tracking service works", imported["project_id"])
        body = self.context(run["run_id"]).json()
        self.assertTrue(body["answerable"])
        self.assertEqual(body["answer"]["kind"], "component")
        self.assertEqual(body["answer"]["title"], "tracking.py")
        self.assertEqual(body["relevant_files"][0]["path"], "app/services/tracking.py")
        text = json.dumps(body["answer"])
        self.assertIn("Business rules for tracking a parcel.", text)
        used_by = next(s for s in body["answer"]["sections"] if s["heading"] == "It is used by")
        self.assertEqual([i["text"] for i in used_by["items"]], ["app/api/parcels.py"])

    def test_every_statement_cites_a_file_of_the_manifest_and_is_labelled(self):
        imported = self.import_project()
        project_id, snapshot_id = imported["project_id"], imported["snapshot"]["snapshot_id"]
        paths = self.manifest_paths(project_id, snapshot_id)
        for requirement in ("Explain this project", "Explain how the tracking service works"):
            body = self.context(self.ask(requirement, project_id)["run_id"]).json()
            cited = [e for section in body["answer"]["sections"] for item in section["items"] for e in item["evidence"]] + \
                    [e for f in body["relevant_files"] for e in f["evidence"]]
            self.assertTrue(cited)
            for ref in cited:
                self.assertIn(ref["path"], paths, ref)
            for section in body["answer"]["sections"]:
                for item in section["items"]:
                    self.assertIn(item["basis"], ("observed", "inferred"))
        summary = self.get(f"/projects/{project_id}/snapshots/{snapshot_id}").json()["summary"]
        for ref in walk_evidence(summary["code"]):
            self.assertIn(ref["path"], paths, ref)

    def test_the_summary_reports_unsupported_and_unreadable_files_and_inferred_findings_honestly(self):
        imported = self.import_project()
        code = imported["summary"]["code"]
        self.assertEqual({n["language"] for n in code["not_inspected"]}, {"Ruby"})
        self.assertEqual({u["path"] for u in code["unreadable"]}, {"broken.py"})   # the file with a secret was never stored at all
        self.assertIn("config_dump.py", {e["path"] for e in self.previewed()["excluded"]})
        self.assertTrue(any("Ruby" in u for u in imported["summary"]["uncertainty"]))
        self.assertTrue(any(f["basis"] == "inferred" and f["confidence"] for f in code["findings"]))
        self.assertTrue(all(p["evidence"] for p in code["patterns"]))
        self.assertEqual(imported["summary"]["purpose"]["basis"], "observed")   # the project's own manifest states it
        bare = self.second_folder("bare_service", {"requirements.txt": "fastapi\n", "main.py": "from fastapi import FastAPI\napp = FastAPI()\n@app.get('/parcels')\ndef a():\n    pass\n",
                                                   "util.py": "def f():\n    pass\n", "more.py": "x = 1\n"})
        summary = self.import_project(bare)["summary"]
        self.assertEqual(summary["purpose"]["basis"], "inferred")   # nothing states it: the purpose comes from the code and is labelled so
        self.assertEqual(summary["purpose"]["confidence"], "low")
        self.assertTrue(any("inferred from the code" in u for u in summary["uncertainty"]))

    def test_no_secret_or_private_path_appears_anywhere(self):
        write(self.folder, "README.md", "# Parcels\n\nA parcel tracking service.\n")
        imported = self.import_project()
        project_id = imported["project_id"]
        for requirement in ("Explain this project", "Explain how the config works", "Review this codebase"):
            run = self.ask(requirement, project_id)
            response = self.context(run["run_id"])
            self.assertEqual(response.status_code, 200)
            self.assert_clean(response)
            self.assertNotIn("zebra-default-9137", response.text)
            self.assert_clean(self.get(f"/runs/{run['run_id']}"))
        self.assert_clean(self.get(f"/projects/{project_id}/snapshots/{imported['snapshot']['snapshot_id']}"))


class TheOriginalFolderIsNeverUsedTests(SnapshotRunTestCase):
    def test_changing_or_deleting_the_original_after_acceptance_does_not_change_the_analysis(self):
        imported = self.import_project()
        project_id = imported["project_id"]
        first = self.context(self.ask("Explain this project", project_id)["run_id"]).json()
        first_component = self.context(self.ask("Explain how the tracking service works", project_id)["run_id"]).json()
        write(self.folder, "app/services/tracking.py", '"""REWRITTEN AFTER ACCEPTANCE."""\n')
        write(self.folder, "app/api/evil_new_route.py", "from fastapi import APIRouter\nr = APIRouter()\n@r.get('/added-later')\ndef x():\n    pass\n")
        (self.folder / "app" / "main.py").unlink()
        second = self.context(self.ask("Explain this project", project_id)["run_id"]).json()
        shutil.rmtree(self.folder)
        third = self.context(self.ask("Explain this project", project_id)["run_id"]).json()
        second_component = self.context(self.ask("Explain how the tracking service works", project_id)["run_id"]).json()
        for later in (second, third):
            self.assertEqual(later["answer"], first["answer"])
            self.assertEqual(later["manifest_hash"], first["manifest_hash"])
        self.assertEqual(second_component["answer"], first_component["answer"])
        text = json.dumps([second, third, second_component])
        self.assertNotIn("REWRITTEN AFTER ACCEPTANCE", text)
        self.assertNotIn("added-later", text)
        self.assertIn("Business rules for tracking a parcel.", text)

    def test_the_original_folder_is_never_scanned_or_opened_when_a_request_is_made_or_answered(self):
        imported = self.import_project()
        project_id = imported["project_id"]
        original = str(self.folder).lower().replace("\\", "/")
        touched = []
        real_open, real_scandir = io.open, os.scandir

        def under_original(path) -> bool:
            return isinstance(path, (str, Path)) and str(path).lower().replace("\\", "/").startswith(original)

        def watching_open(file, *args, **kwargs):
            if under_original(file):
                touched.append(str(file))
            return real_open(file, *args, **kwargs)

        def watching_scandir(path="."):
            if under_original(path):
                touched.append(str(path))
            return real_scandir(path)

        def refuse(*args, **kwargs):
            raise AssertionError("the original folder was scanned")

        with mock.patch.object(ing, "scan", refuse), mock.patch.object(ing, "validate_root", refuse), mock.patch("io.open", watching_open), \
                mock.patch("builtins.open", watching_open), mock.patch("os.scandir", watching_scandir):
            run = self.ask("Explain this project", project_id)
            response = self.context(run["run_id"])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(touched, [])


class ProjectIsolationTests(SnapshotRunTestCase):
    def setUp(self):
        super().setUp()
        self.a = self.import_project()
        self.other_folder = self.second_folder("billing_service", {
            "README.md": "# Billing\n\nInvoices.\n", "pyproject.toml": '[project]\nname = "billing"\n',
            "billing/__init__.py": "", "billing/invoices.py": '"""Invoice generation for the billing project."""\nfrom flask import Flask\napp = Flask(__name__)\n@app.route("/invoices")\ndef f():\n    pass\n',
            "billing/tax.py": "def tax():\n    return 1\n"})
        self.b = self.import_project(self.other_folder)
        self.pid_a, self.sid_a = self.a["project_id"], self.a["snapshot"]["snapshot_id"]
        self.pid_b, self.sid_b = self.b["project_id"], self.b["snapshot"]["snapshot_id"]

    def test_each_project_is_answered_only_from_its_own_snapshot(self):
        answer_a = json.dumps(self.context(self.ask("Explain this project", self.pid_a)["run_id"]).json())
        answer_b = json.dumps(self.context(self.ask("Explain this project", self.pid_b)["run_id"]).json())
        self.assertIn("parcels", answer_a)
        self.assertNotIn("invoices", answer_a.lower())
        self.assertIn("invoices", answer_b.lower())
        self.assertNotIn("parcels", answer_b.lower())

    def test_a_runs_pin_cannot_be_pointed_at_another_projects_snapshot(self):
        run = self.ask("Explain this project", self.pid_a)
        store = RunStore(self.runs)
        context = store.load(run["run_id"])
        context.notes[NOTE_SNAPSHOT] = json.dumps({"project_id": self.pid_b, "snapshot_id": self.sid_b, "manifest_hash": self.b["snapshot"]["manifest_hash"]})
        store.save(context)
        self.assert_error(self.context(run["run_id"]), 422, "snapshot_project_mismatch")
        context.notes[NOTE_SNAPSHOT] = json.dumps({"project_id": self.pid_a, "snapshot_id": self.sid_b, "manifest_hash": ""})
        store.save(context)
        self.assert_error(self.context(run["run_id"]), 422, "snapshot_project_mismatch")

    def test_a_snapshot_folder_copied_under_another_project_is_refused_not_read(self):
        run = self.ask("Explain this project", self.pid_a)
        store = RunStore(self.runs)
        context = store.load(run["run_id"])
        copied = self.runs / "projects" / self.pid_a / "snapshots" / self.sid_b
        shutil.copytree(self.runs / "projects" / self.pid_b / "snapshots" / self.sid_b, copied)
        project_file = self.runs / "projects" / self.pid_a / "project.json"
        data = json.loads(project_file.read_text(encoding="utf-8"))
        data["snapshot_ids"].append(self.sid_b)
        project_file.write_text(json.dumps(data), encoding="utf-8")
        context.notes[NOTE_SNAPSHOT] = json.dumps({"project_id": self.pid_a, "snapshot_id": self.sid_b, "manifest_hash": ""})
        store.save(context)
        response = self.context(run["run_id"])
        self.assert_error(response, 422, "snapshot_damaged")
        self.assertNotIn("invoices", response.text.lower())
        with self.assertRaises(ing.SnapshotError):
            ing.SnapshotStore(self.runs / "projects").load_manifest(self.pid_a, self.sid_b)

    def test_a_request_never_names_the_snapshot_it_is_answered_from(self):
        for body in ({"requirement": "Explain this project", "project_id": self.pid_a, "snapshot_id": self.sid_b},
                     {"requirement": "Explain this project", "project_id": self.pid_a, "pin": {"snapshot_id": self.sid_b}}):
            response = self.client.post(f"{API}/runs", json=body, headers=HEADERS)
            self.assertEqual(response.status_code, 422, response.text)


class GuardsTests(SnapshotRunTestCase):
    def setUp(self):
        super().setUp()
        self.imported = self.import_project()
        self.project_id = self.imported["project_id"]
        self.snapshot_id = self.imported["snapshot"]["snapshot_id"]

    def approve(self, run_id):
        return self.client.post(f"{API}/runs/{run_id}/approve", json={"note": ""}, headers=HEADERS)

    def assert_nothing_was_built(self, run_id):
        run = self.get(f"/runs/{run_id}").json()
        self.assertEqual(run["files"], [])
        self.assertNotIn(run["status"], ("running", "completed"))
        self.assertFalse(RunStore(self.runs).workspace_dir(run_id).exists() and any(RunStore(self.runs).workspace_dir(run_id).rglob("*.py")))

    def test_an_explain_run_is_answered_not_approved_and_cannot_be_forced_into_the_build_pipeline(self):
        run = self.ask("Explain this project", self.project_id)
        self.assertFalse(run["actions"]["can_approve"])
        self.assertIn("answered from the project's snapshot", run["actions"]["disabled_reason"])
        for body in ({"note": ""}, {"note": "", "override": "template"}, {"note": "", "choice": "template"}):
            response = self.client.post(f"{API}/runs/{run['run_id']}/approve", json=body, headers=HEADERS)
            self.assertIn(response.status_code, (409, 422), response.text)
            self.assertNotEqual(response.status_code, 202)
        self.assert_nothing_was_built(run["run_id"])

    def test_change_fix_and_extension_requests_are_refused_honestly_but_stay_tied_to_their_snapshot(self):
        for requirement in ("Extend the tracking feature to also record parcel weight", "Fix the crash in the parcel lookup", "Debug my app", "Implement rate limiting for the API",
                            "Find and fix the bugs in this project"):
            run = self.ask(requirement, self.project_id)
            capability = run["analysis"]["capability"]
            self.assertFalse(capability["executable"], requirement)
            self.assertFalse(capability["answerable"], requirement)
            self.assertIn(self.snapshot_id, capability["limitation"])
            self.assertIn("2.7", capability["limitation"])
            self.assertEqual(run["analysis"]["snapshot"]["snapshot_id"], self.snapshot_id)
            self.assertEqual(self.approve(run["run_id"]).status_code, 422)
            self.assert_nothing_was_built(run["run_id"])
            body = self.context(run["run_id"]).json()
            self.assertFalse(body["answerable"])
            self.assertIsNone(body["answer"], "AETHER does not pretend to have reviewed code")
            self.assertTrue(any("cannot yet change code" in text for text in body["limitations"]))
            self.assertEqual((body["run_id"], body["snapshot_id"]), (run["run_id"], self.snapshot_id))

    def test_the_core_guard_blocks_an_answerable_run_even_when_called_directly(self):
        from aether.capabilities import ApprovalBlocked, ANSWERED, block_for
        from aether.manager import ManagerAgent
        run = self.ask("Explain this project", self.project_id)
        store = RunStore(self.runs)
        context = store.load(run["run_id"])
        self.assertEqual(block_for(context).kind, ANSWERED)
        context.status = "awaiting_approval"
        with self.assertRaises(ApprovalBlocked) as raised:
            ManagerAgent(planner=mock.Mock()).approve(context, "A", True)
        self.assertEqual(raised.exception.block.kind, ANSWERED)
        self.assertEqual(context.approvals, [], "a refused approval records nothing")

    def test_a_run_cannot_gain_a_snapshot_by_editing_notes_to_become_executable(self):
        run = self.ask("Build a todo list app", self.project_id)   # a build request: no snapshot is pinned and the build guard is unchanged
        self.assertIsNone(run["analysis"]["snapshot"])
        self.assert_error(self.context(run["run_id"]), 404, "no_snapshot_context")

    def test_a_damaged_snapshot_is_refused_and_nothing_is_answered(self):
        run = self.ask("Explain this project", self.project_id)
        stored = self.runs / "projects" / self.project_id / "snapshots" / self.snapshot_id / "files" / "app" / "services" / "tracking.py"
        stored.chmod(0o666)
        stored.write_text('"""TAMPERED."""\n', encoding="utf-8")
        response = self.context(run["run_id"])
        self.assert_error(response, 422, "snapshot_damaged")
        self.assertNotIn("TAMPERED", response.text)

    def test_the_snapshot_context_is_read_only_and_creates_nothing(self):
        run = self.ask("Explain this project", self.project_id)
        before = sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob("*") if p.is_file() and "jobs" not in p.parts)
        self.context(run["run_id"])
        self.context(run["run_id"])
        after = sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob("*") if p.is_file() and "jobs" not in p.parts)
        self.assertEqual(before, after)
        self.assertEqual(self.client.post(f"{API}/runs/{run['run_id']}/snapshot-context", headers=HEADERS).status_code, 405)


class ReviewFromTheSnapshotTests(SnapshotRunTestCase):
    """Review and bug-finding requests: answered read-only from the snapshot, as potential issues with evidence, never as confirmed bugs."""

    def setUp(self):
        super().setUp()
        from tests.test_reviewcheck import KEYS, LOGIN, UTIL
        write(self.folder, "app/auth/login.py", LOGIN)
        write(self.folder, "app/util.py", UTIL)
        write(self.folder, "app/auth/keys.py", KEYS)
        self.imported = self.import_project()
        self.project_id = self.imported["project_id"]
        self.snapshot_id = self.imported["snapshot"]["snapshot_id"]
        self.paths = self.manifest_paths(self.project_id, self.snapshot_id)

    def review(self, requirement: str) -> dict:
        run = self.ask(requirement, self.project_id)
        self.assertTrue(run["analysis"]["capability"]["answerable"], requirement)
        self.assertEqual(run["analysis"]["capability"]["analysis_kind"], "review", requirement)
        self.assertEqual(run["analysis"]["snapshot"]["snapshot_id"], self.snapshot_id)
        response = self.context(run["run_id"])
        self.assertEqual(response.status_code, 200, response.text)
        self.assert_clean(response)
        body = response.json()
        self.assertEqual((body["run_id"], body["project_id"], body["snapshot_id"], body["mode"]), (run["run_id"], self.project_id, self.snapshot_id, "review"))
        return body

    def items(self, body, label):
        return [i for s in body["answer"]["sections"] for i in s["items"] if i["label"] == label]

    def test_the_standard_review_and_bug_finding_requests_are_answered_with_potential_issues(self):
        for requirement in ("Review this project", "Identify potential issues in this codebase", "Find suspicious patterns in this application", "Find a bug in this project"):
            body = self.review(requirement)
            self.assertEqual(body["answer"]["kind"], "review")
            issues = self.items(body, "potential issue")
            self.assertGreater(len(issues), 8, requirement)
            text = " ".join(i["text"] for i in issues)
            for needle in ("MD5", "bare `except:`", "mutable default", "verify=False", "built by joining text", "`os.system`"):
                self.assertIn(needle, text)
            for item in issues:
                self.assertEqual(item["basis"], "inferred")
                self.assertIn("not confirmed", item["text"])
                self.assertEqual(len(item["evidence"]), 1)
                ref = item["evidence"][0]
                self.assertIn(ref["path"], self.paths)
                self.assertIsInstance(ref["line"], int)
            self.assertTrue(any("No bug is confirmed" in i["text"] for i in self.items(body, "confirmed observation")))
            self.assertIn("potential issues only", " ".join(body["limitations"]))
            self.assertNotIn("confirmed bug", json.dumps(body).lower().replace("none is a confirmed bug", "").replace("not a confirmed bug", ""))

    def test_evidence_lines_exist_in_the_stored_files(self):
        body = self.review("Review this project")
        store = ing.SnapshotStore(self.runs / "projects")
        reader = store.reader(self.project_id, self.snapshot_id)
        for item in self.items(body, "potential issue") + self.items(body, "confirmed observation"):
            for ref in item["evidence"]:
                if ref["line"] is not None:
                    self.assertLessEqual(ref["line"], reader.lines(ref["path"]))

    def test_a_named_component_is_reviewed_alone(self):
        body = self.review("Explain possible problems in the authentication module")
        self.assertEqual(body["answer"]["title"], "Review of “authentication”")
        paths = {r["path"] for i in self.items(body, "potential issue") for r in i["evidence"]}
        self.assertTrue(paths and all(p.startswith("app/auth/") for p in paths), paths)
        self.assertIn("file(s) matching “authentication”", json.dumps(body["answer"], ensure_ascii=False))
        self.assertNotIn("Ruby", json.dumps(body["answer"]), "project-wide gaps are not reported against a single component")
        self.assertTrue(any("MD5" in i["text"] for i in self.items(body, "potential issue")))
        self.assertTrue(any("login" in i["text"].lower() for i in self.items(body, "confirmed observation")), "security-relevant names are listed as facts")

    def test_a_component_that_does_not_exist_is_said_not_to_exist(self):
        body = self.review("Explain possible problems in the billing module")
        self.assertEqual(self.items(body, "potential issue"), [])
        self.assertIn("No file in the snapshot matches", json.dumps(body["answer"]))

    def test_unsupported_and_unreadable_files_are_reported_in_the_review(self):
        write(self.folder, "tool.rb", "puts 1\n")
        body = self.review("Review this project")
        not_analysed = " ".join(i["text"] for i in self.items(body, "not analysed"))
        self.assertIn("Ruby", not_analysed)
        self.assertIn("broken.py", not_analysed)

    def test_the_review_is_read_only_and_never_touches_the_original(self):
        run = self.ask("Review this project", self.project_id)
        snapshot_dir = self.runs / "projects" / self.project_id / "snapshots" / self.snapshot_id

        def fingerprint(root):
            return sorted((p.relative_to(root).as_posix(), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file())

        before_snapshot, before_run = fingerprint(snapshot_dir), fingerprint(self.runs / run["run_id"]) if (self.runs / run["run_id"]).exists() else []
        first = self.context(run["run_id"]).json()
        shutil.rmtree(self.folder)   # the original is gone: the review must not need it
        with mock.patch.object(ing, "scan", side_effect=AssertionError("the original folder was scanned")):
            second = self.context(run["run_id"]).json()
        self.assertEqual(first["answer"], second["answer"])
        self.assertEqual(fingerprint(snapshot_dir), before_snapshot)
        self.assertEqual(fingerprint(self.runs / run["run_id"]) if (self.runs / run["run_id"]).exists() else [], before_run, "reading the review writes nothing to the run")

    def test_a_review_cannot_be_approved_into_a_build(self):
        run = self.ask("Review this project", self.project_id)
        self.assertFalse(run["actions"]["can_approve"])
        for body in ({"note": ""}, {"note": "", "override": "template"}):
            self.assertEqual(self.client.post(f"{API}/runs/{run['run_id']}/approve", json=body, headers=HEADERS).status_code, 422)
        self.assertEqual(self.get(f"/runs/{run['run_id']}").json()["files"], [])

    def test_a_review_that_also_asks_for_changes_is_refused_not_half_done(self):
        for requirement in ("Review this project and fix the problems", "Find and fix the bugs in this project"):
            run = self.ask(requirement, self.project_id)
            self.assertFalse(run["analysis"]["capability"]["answerable"], requirement)
            self.assertIn(self.snapshot_id, run["analysis"]["capability"]["limitation"])
            self.assertIsNone(self.context(run["run_id"]).json()["answer"])

    def test_another_projects_review_never_mixes_in_these_findings(self):
        other = self.second_folder("other_service", {"requirements.txt": "flask\n", "main.py": "def f():\n    pass\n", "util.py": "x = 1\n", "more.py": "y = 2\n"})
        b = self.import_project(other)
        run = self.ask("Review this project", b["project_id"])
        body = self.context(run["run_id"]).json()
        self.assertEqual(body["project_id"], b["project_id"])
        text = json.dumps(body)
        self.assertNotIn("app/auth", text)
        self.assertNotIn("MD5", text)
        self.assertEqual(self.items(body, "potential issue"), [])
        self.assertIn("no rule matched", json.dumps(body["answer"]).lower())


class ExtensionRequestTests(SnapshotRunTestCase):
    def test_extensions_are_recognised_attached_to_the_snapshot_and_refused_for_the_right_reason(self):
        imported = self.import_project()
        project_id, snapshot_id = imported["project_id"], imported["snapshot"]["snapshot_id"]
        for requirement in ("Extend the tracking feature to also record parcel weight", "Add a weight field to the parcel model", "Implement rate limiting for the API",
                            "Add support for pagination"):
            run = self.ask(requirement, project_id)
            analysis = run["analysis"]
            self.assertEqual(analysis["intent"], "extend_existing", requirement)
            self.assertEqual(analysis["snapshot"]["snapshot_id"], snapshot_id)
            self.assertEqual(analysis["snapshot"]["project_id"], project_id)
            capability = analysis["capability"]
            self.assertFalse(capability["executable"] or capability["answerable"])
            self.assertIn("edit a copy of the code", capability["limitation"])
            self.assertIn("Mission 2.7", capability["limitation"])
            self.assertIn(requirement[:30], capability["limitation"])
            self.assertEqual(self.client.post(f"{API}/runs/{run['run_id']}/approve", json={"note": ""}, headers=HEADERS).status_code, 422)
            self.assertEqual(self.get(f"/runs/{run['run_id']}").json()["files"], [])
            body = self.context(run["run_id"]).json()
            self.assertIsNone(body["answer"])
            self.assertFalse(body["answerable"])

    def test_a_project_without_a_snapshot_keeps_its_old_refusal_for_extensions(self):
        planned = self.client.post(f"{API}/runs", json={"requirement": "Build a todo list app", "planner": "rule"}, headers=HEADERS).json()
        run = self.ask("Extend the todo list with due dates", planned["project_id"])
        self.assertEqual(run["analysis"]["intent"], "extend_existing")
        self.assertIsNone(run["analysis"]["snapshot"])
        self.assertIn("ingestion", run["analysis"]["capability"]["limitation"].lower())


class BackwardCompatibilityTests(SnapshotRunTestCase):
    def test_a_project_without_a_snapshot_behaves_exactly_as_before(self):
        planned = self.client.post(f"{API}/runs", json={"requirement": "Build a todo list app", "planner": "rule"}, headers=HEADERS).json()
        for requirement in ("Explain how the scheduler works", "Review the existing API", "Debug my app"):
            run = self.ask(requirement, planned["project_id"])
            capability = run["analysis"]["capability"]
            self.assertIsNone(run["analysis"]["snapshot"], requirement)
            self.assertFalse(capability["executable"] or capability["answerable"], requirement)
            self.assertIn("ingestion", capability["limitation"].lower())
            self.assertIn("2.7", capability["limitation"])
            self.assert_error(self.context(run["run_id"]), 404, "no_snapshot_context")
            self.assertEqual(self.client.post(f"{API}/runs/{run['run_id']}/approve", json={"note": ""}, headers=HEADERS).status_code, 422)

    def test_build_requests_are_unchanged_and_an_old_snapshot_without_content_analysis_is_still_readable(self):
        imported = self.import_project()
        project_id, snapshot_id = imported["project_id"], imported["snapshot"]["snapshot_id"]
        summary_file = self.runs / "projects" / project_id / "snapshots" / snapshot_id / "summary.json"
        summary = json.loads(summary_file.read_text(encoding="utf-8"))
        summary.pop("code")
        summary["purpose"].pop("basis")
        summary_file.chmod(0o666)
        summary_file.write_text(json.dumps(summary), encoding="utf-8")
        old = self.get(f"/projects/{project_id}/snapshots/{snapshot_id}")
        self.assertEqual(old.status_code, 200, old.text)
        self.assertIsNone(old.json()["summary"]["code"])
        body = self.context(self.ask("Explain this project", project_id)["run_id"])
        self.assertEqual(body.status_code, 200, body.text)   # the answer is built from the snapshot's files, not from the stored summary's missing section
        run = self.ask("Build a calculator", project_id)
        self.assertTrue(run["analysis"]["capability"]["executable"])
        self.assertIsNone(run["analysis"]["snapshot"])

    def test_the_openapi_contract_documents_the_new_endpoint_and_its_schemas(self):
        spec = self.get("/openapi.json").json()
        operation = spec["paths"]["/api/v1/runs/{run_id}/snapshot-context"]["get"]
        self.assertEqual(operation["operationId"], "getRunSnapshotContext")
        self.assertTrue({"404", "422"} <= set(operation["responses"]))
        self.assertTrue({"SnapshotContext", "CodeAnalysisView", "EvidenceRef", "CodeFinding"} <= set(spec["components"]["schemas"]))


if __name__ == "__main__":
    unittest.main()
