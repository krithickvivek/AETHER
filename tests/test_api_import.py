"""Existing-project ingestion through the API (Mission 2.6, Checkpoint B): the two-step preview/accept flow, the write protections on both
routes, that no absolute path or secret ever appears in a response, and that earlier behaviour (projects, runs, refusals) is unchanged."""

import json
import os
import tempfile
import unittest
from pathlib import Path

try:
    from api_support import API, ApiTestCase
    from test_ingestion import SECRET_VALUES, sample_project, write
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, ApiTestCase
    from tests.test_ingestion import SECRET_VALUES, sample_project, write

from aether import ingestion as ing

ORIGIN = "http://localhost:8765"
HEADERS = {"Origin": ORIGIN}


class ImportApiTestCase(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.source_temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.source_temp.cleanup)
        self.folder = Path(self.source_temp.name) / "shipment-tracking_api"
        self.folder.mkdir()
        sample_project(self.folder)

    def preview(self, path=None, **extra):
        return self.client.post(f"{API}/projects/import/preview", json={"path": str(path or self.folder), **extra}, headers=HEADERS)

    def accept(self, token, path=None, **extra):
        return self.client.post(f"{API}/projects/import", json={"path": str(path or self.folder), "preview_token": token, **extra}, headers=HEADERS)

    def previewed(self, **extra):
        response = self.preview(**extra)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def assert_clean(self, response):
        """No absolute path (the selected folder, temp folders, home, AETHER) and no secret in what the API returned."""
        text = response.text
        self.assert_no_private_text(response)
        for variant in {str(self.folder), str(self.folder).replace("\\", "/"), json.dumps(str(self.folder))[1:-1], str(self.source_temp.name),
                        self.source_temp.name.replace("\\", "/")}:
            self.assertNotIn(variant, text, "the selected folder's path must never be returned")
        for value in SECRET_VALUES:
            self.assertNotIn(value, text)


class PreviewTests(ImportApiTestCase):
    def test_a_preview_describes_the_folder_and_writes_nothing(self):
        before = sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob("*") if "shipment-tracking" not in p.parts[-1])
        response = self.preview()
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assert_clean(response)
        self.assertEqual(body["folder_label"], "shipment-tracking_api")
        self.assertTrue(body["can_accept"] and body["project_root_ok"] and body["git_repository"])
        self.assertEqual((body["counts"]["included_files"], body["counts"]["excluded_files"], body["counts"]["excluded_directories"]), (10, 5, 2))
        reasons = {row["reason"]: row["count"] for row in body["counts"]["by_reason"]}
        self.assertEqual(reasons, {"secret_content": 2, "sensitive": 1, "binary": 1, "too_large": 1, "directory": 2})
        self.assertTrue(all(row["label"] for row in body["counts"]["by_reason"]), "every reason has a human explanation")
        self.assertEqual(body["counts"]["skipped_directories"], {".git": 1, "node_modules": 1})
        self.assertEqual({e["path"] for e in body["excluded"] if not e["is_dir"]}, {".env", "settings_local.py", "deploy/aws.cfg", "logo.png", "big.txt"})
        self.assertEqual(body["limits"], {"max_files": 2000, "max_file_bytes": 262144, "max_total_bytes": 26214400, "extra_excluded_dirs": []})
        self.assertEqual(body["summary"]["project_types"][0]["name"], "Python project")
        self.assertFalse(body["summary"]["complete"])
        self.assertTrue(body["summary"]["uncertainty"])
        self.assertTrue(body["preview_token"])
        after = sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob("*") if "shipment-tracking" not in p.parts[-1])
        self.assertEqual(before, after, "a preview must write nothing anywhere")
        self.assertFalse((self.runs / "projects").exists())
        self.assertEqual(self.get("/projects").json()["projects"], [])

    def test_a_limit_violation_is_reported_with_no_token_and_no_summary(self):
        body = self.previewed(limits={"max_files": 3})
        self.assertFalse(body["can_accept"])
        self.assertIsNone(body["preview_token"])
        self.assertIsNone(body["summary"])
        self.assertEqual([v["code"] for v in body["violations"]], ["too_many_files"])
        self.assertEqual((body["violations"][0]["limit"], body["violations"][0]["found"]), (3, 4))

    def test_a_folder_that_is_not_a_project_gets_a_warning_and_no_token(self):
        other = Path(self.source_temp.name) / "notes"
        write(other, "todo.txt", "buy milk\n")
        body = self.previewed(path=other)
        self.assertFalse(body["can_accept"])
        self.assertIsNone(body["preview_token"])
        self.assertTrue(any("does not look like a project" in w for w in body["warnings"]))

    def test_secret_files_are_warned_about(self):
        body = self.previewed()
        self.assertTrue(any("2 file(s) look like they contain secrets" in w for w in body["warnings"]), body["warnings"])

    def test_forbidden_and_invalid_paths_get_a_422_that_does_not_echo_the_path(self):
        from aether.context import SOURCE_ROOT
        for path in (str(Path.home()), str(SOURCE_ROOT), str(self.runs), "relative/path", "\\\\server\\share", str(self.base / "missing"), str(self.folder / "README.md")):
            response = self.preview(path=path)
            error = self.assert_error(response, 422, "import_path_invalid")
            self.assertNotIn(path, response.text, path)
            self.assertIn("reason", error["details"])

    def test_bad_requests_are_refused_by_validation(self):
        for body in ({}, {"path": ""}, {"path": "x" * 1025}, {"path": str(self.folder), "extra": 1}, {"path": str(self.folder), "limits": {"max_files": 0}},
                     {"path": str(self.folder), "limits": {"max_files": 20000}}, {"path": str(self.folder), "limits": {"max_total_mb": 500}},
                     {"path": str(self.folder), "limits": {"bogus": 1}}, {"path": 5}):
            self.assert_error(self.client.post(f"{API}/projects/import/preview", json=body, headers=HEADERS), 422, "invalid_request")

    def test_a_second_ingestion_while_one_runs_is_refused(self):
        with ing.IngestionSlot():
            self.assert_error(self.preview(), 409, "ingestion_busy")

    def test_the_scan_is_bounded_by_the_server_not_the_caller(self):
        body = self.previewed(limits={"max_files": 10000, "max_file_kb": 2048, "max_total_mb": 200})
        self.assertEqual(body["limits"]["max_files"], 10000)


class WriteProtectionTests(ImportApiTestCase):
    def test_both_import_routes_need_the_local_origin(self):
        for path, body in (("/projects/import/preview", {"path": str(self.folder)}), ("/projects/import", {"path": str(self.folder), "preview_token": "x" * 16})):
            for headers in ({}, {"Origin": "http://evil.example"}, {"Origin": "null"}):
                response = self.client.post(f"{API}{path}", json=body, headers=headers)
                self.assertEqual(response.status_code, 403, (path, headers, response.text))
                self.assert_no_private_text(response)

    def test_the_routes_refuse_other_content_types_and_large_bodies(self):
        url = f"{API}/projects/import/preview"
        self.assertEqual(self.client.post(url, content=json.dumps({"path": str(self.folder)}), headers={**HEADERS, "Content-Type": "text/plain"}).status_code, 415)
        self.assertEqual(self.client.post(url, content=json.dumps({"path": "x" * 20000}), headers={**HEADERS, "Content-Type": "application/json"}).status_code, 413)

    def test_other_methods_are_not_registered(self):
        for method in ("put", "patch", "delete"):
            for path in ("/projects/import/preview", "/projects/import"):
                self.assertEqual(getattr(self.client, method)(f"{API}{path}", headers=HEADERS).status_code, 405, (method, path))

    def test_a_read_only_server_refuses_to_even_preview(self):
        from fastapi.testclient import TestClient
        from api_support import BASE_URL
        from aether_api.app import create_app
        from aether_api.security import SecuritySettings
        client = TestClient(create_app(SecuritySettings(read_only=True)), base_url=BASE_URL)
        response = client.post(f"{API}/projects/import/preview", json={"path": str(self.folder)}, headers=HEADERS)
        self.assertEqual(response.status_code, 405, response.text)
        self.assertEqual(response.json()["error"]["code"], "writes_disabled")


class AcceptTests(ImportApiTestCase):
    def test_accepting_a_preview_creates_a_snapshot_and_a_project(self):
        token = self.previewed()["preview_token"]
        response = self.accept(token, name="Shipment Tracker")
        self.assertEqual(response.status_code, 201, response.text)
        self.assert_clean(response)
        body = response.json()
        self.assertTrue(body["created"])
        self.assertEqual(body["project_name"], "Shipment Tracker")
        snapshot = body["snapshot"]
        self.assertRegex(snapshot["snapshot_id"], r"^s[0-9a-f]{11}$")
        self.assertEqual((snapshot["file_count"], snapshot["excluded_files"], snapshot["current"]), (10, 5, True))
        self.assertEqual(body["summary"]["purpose"]["source"], "README.md")
        project = self.get(f"/projects/{body['project_id']}").json()
        self.assertEqual((project["origin"], project["current_snapshot_id"], project["snapshot_count"]), ("imported", snapshot["snapshot_id"], 1))
        self.assertIn("parcel", project["description"].lower())
        listed = self.get("/projects").json()["projects"]
        self.assertEqual([(p["project_id"], p["snapshot_count"]) for p in listed], [(body["project_id"], 1)])

    def test_the_snapshot_page_shows_the_manifest_summary_and_a_passing_integrity_check(self):
        token = self.previewed()["preview_token"]
        body = self.accept(token).json()
        response = self.get(f"/projects/{body['project_id']}/snapshots/{body['snapshot']['snapshot_id']}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assert_clean(response)
        detail = response.json()
        self.assertEqual(len(detail["files"]), 10)
        self.assertEqual({f["path"] for f in detail["files"]}, {"README.md", "requirements.txt", "pyproject.toml", "setup.py", "conftest.py", "shipment/__init__.py",
                                                                "shipment/main.py", "shipment/api/routes.py", "shipment/models/parcel.py", "tests/test_parcel.py"})
        self.assertTrue(all(len(f["sha256"]) == 64 for f in detail["files"]))
        self.assertEqual(detail["integrity"], {"checked": 10, "ok": True, "problems": []})
        self.assertEqual(detail["counts"]["included_files"], 10)
        self.assertTrue(detail["snapshot"]["current"])
        listing = self.get(f"/projects/{body['project_id']}/snapshots").json()
        self.assertEqual([s["snapshot_id"] for s in listing["snapshots"]], [body["snapshot"]["snapshot_id"]])
        self.assertEqual(listing["current_snapshot_id"], body["snapshot"]["snapshot_id"])

    def test_tampering_with_the_stored_snapshot_is_shown_by_the_integrity_check(self):
        body = self.accept(self.previewed()["preview_token"]).json()
        victim = self.runs / "projects" / body["project_id"] / "snapshots" / body["snapshot"]["snapshot_id"] / "files" / "README.md"
        os.chmod(victim, 0o666)
        victim.write_text("changed", encoding="utf-8")
        detail = self.get(f"/projects/{body['project_id']}/snapshots/{body['snapshot']['snapshot_id']}").json()
        self.assertFalse(detail["integrity"]["ok"])
        self.assertEqual(detail["integrity"]["problems"], [{"path": "README.md", "problem": "changed"}])

    def test_a_token_is_required_valid_single_use_and_tied_to_the_folder(self):
        self.assert_error(self.accept("not-a-real-token-123"), 422, "preview_required")
        self.assertEqual(self.client.post(f"{API}/projects/import", json={"path": str(self.folder)}, headers=HEADERS).status_code, 422)   # no token at all
        token = self.previewed()["preview_token"]
        self.assertEqual(self.accept(token).status_code, 201)
        self.assert_error(self.accept(token), 422, "preview_required")                                                                       # already used
        other = Path(self.source_temp.name) / "other"
        write(other, "package.json", "{}")
        self.assert_error(self.accept(self.previewed()["preview_token"], path=other), 422, "preview_required")                                # token for another folder

    def test_a_folder_changed_since_the_preview_is_refused_with_409_and_nothing_is_saved(self):
        token = self.previewed()["preview_token"]
        write(self.folder, "shipment/main.py", "# changed after the preview\n")
        self.assert_error(self.accept(token), 409, "import_changed")
        self.assertEqual(self.get("/projects").json()["projects"], [])
        self.assertFalse([p for p in (self.runs / "projects").rglob("*") if p.is_file()] if (self.runs / "projects").exists() else [])

    def test_limits_given_at_accept_must_match_the_preview(self):
        token = self.previewed(limits={"max_files": 500})["preview_token"]
        self.assert_error(self.accept(token), 422, "preview_required")
        self.assertEqual(self.accept(self.previewed(limits={"max_files": 500})["preview_token"], limits={"max_files": 500}).status_code, 201)

    def test_a_second_import_of_the_same_folder_adds_a_snapshot_to_the_same_project(self):
        first = self.accept(self.previewed()["preview_token"]).json()
        again = self.previewed()
        self.assertEqual(again["existing_project_id"], first["project_id"])
        write(self.folder, "shipment/extra.py", "x = 1\n")
        second = self.accept(self.previewed()["preview_token"], project_id=first["project_id"]).json()
        self.assertFalse(second["created"])
        self.assertEqual(second["project_id"], first["project_id"])
        listing = self.get(f"/projects/{first['project_id']}/snapshots").json()
        self.assertEqual(len(listing["snapshots"]), 2)
        self.assertEqual(listing["current_snapshot_id"], second["snapshot"]["snapshot_id"])
        self.assertEqual([s["current"] for s in listing["snapshots"]], [True, False])
        self.assertEqual(len(self.get("/projects").json()["projects"]), 1)

    def test_a_snapshot_cannot_be_added_to_an_unknown_or_non_imported_project(self):
        token = self.previewed()["preview_token"]
        self.assert_error(self.accept(token, project_id="doesnotexist1"), 404, "project_not_found")
        planned = self.client.post(f"{API}/runs", json={"requirement": "Build a todo list app", "planner": "rule"}, headers=HEADERS).json()
        token = self.previewed()["preview_token"]
        self.assert_error(self.accept(token, project_id=planned["project_id"]), 422, "project_not_importable")

    def test_snapshot_lookups_for_unknown_ids_are_404(self):
        body = self.accept(self.previewed()["preview_token"]).json()
        self.assert_error(self.get(f"/projects/{body['project_id']}/snapshots/sdoesnotexist"), 404, "snapshot_not_found")
        self.assert_error(self.get("/projects/doesnotexist1/snapshots"), 404, "project_not_found")
        self.assert_error(self.get(f"/projects/{body['project_id']}/snapshots/..%2F..%2Fx"), 404, "not_found")

    def test_the_selected_folder_is_byte_identical_after_the_whole_flow(self):
        from tests.test_ingestion import fingerprint
        before = fingerprint(self.folder)
        self.accept(self.previewed()["preview_token"])
        self.assertEqual(fingerprint(self.folder), before)
        for marker in ("EXECUTED_SETUP.txt", "EXECUTED_CONFTEST.txt", "EXECUTED_INIT.txt"):
            self.assertFalse((self.folder / marker).exists())


class CompatibilityTests(ImportApiTestCase):
    def test_an_imported_project_still_takes_follow_up_requests_but_a_change_is_refused_honestly(self):
        body = self.accept(self.previewed()["preview_token"]).json()
        response = self.client.post(f"{API}/runs", json={"requirement": "Refactor the tracking service to use a queue", "planner": "rule", "project_id": body["project_id"]}, headers=HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        run_id = response.json()["run_id"]
        import time
        for _ in range(300):
            if self.get(f"/jobs/{response.json()['job_id']}").json()["state"] != "running":
                break
            time.sleep(0.02)
        run = self.get(f"/runs/{run_id}").json()
        self.assertFalse(run["actions"]["can_approve"])
        self.assertFalse(run["analysis"]["capability"]["executable"])
        reason = run["actions"]["disabled_reason"].lower()
        self.assertIn("snapshot", reason)
        self.assertIn("2.7", reason)
        self.assertEqual(self.client.post(f"{API}/runs/{run_id}/approve", json={"note": ""}, headers=HEADERS).status_code, 422)
        project = self.get(f"/projects/{body['project_id']}").json()
        self.assertEqual(project["current_snapshot_id"], body["snapshot"]["snapshot_id"], "the follow-up does not disturb the snapshot")

    def test_ordinary_projects_report_no_snapshot(self):
        planned = self.client.post(f"{API}/runs", json={"requirement": "Build a todo list app", "planner": "rule"}, headers=HEADERS).json()
        project = self.get(f"/projects/{planned['project_id']}").json()
        self.assertEqual((project["origin"], project["current_snapshot_id"], project["snapshot_count"]), ("new", None, 0))
        self.assertEqual(self.get(f"/projects/{planned['project_id']}/snapshots").json()["snapshots"], [])

    def test_the_openapi_contract_documents_the_new_endpoints_and_their_errors(self):
        spec = self.get("/openapi.json").json()
        preview = spec["paths"][f"/api/v1/projects/import/preview"]["post"]
        self.assertEqual(preview["operationId"], "previewImport")
        self.assertTrue({"403", "422", "405", "413"} <= set(preview["responses"]))
        self.assertTrue({"ImportPreview", "ImportResult", "SnapshotDetail", "SnapshotsResponse"} <= set(spec["components"]["schemas"]))


if __name__ == "__main__":
    unittest.main()
