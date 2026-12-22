"""The API's contract: its dependencies are present (no skipping), its surface is exactly the approved read-only set,
and the OpenAPI document describes every endpoint and error."""

import re
import subprocess
import sys
import unittest
from importlib import metadata
from pathlib import Path

try:  # works under `discover -s tests` and under `python -m unittest tests.test_api_contract`
    from api_support import API, ApiTestCase
except ImportError as error:
    if "requirements-api.txt" in str(error):  # the missing-dependency guard: never hide it
        raise
    from tests.api_support import API, ApiTestCase

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_ENDPOINTS = {
    ("DELETE", f"{API}/history"),   # Task 014.7: clear the history list (runs and projects are untouched)
    ("PUT", f"{API}/settings/verification"),   # Mission 3: set the verification mode (the environment variable still wins)
    ("GET", f"{API}/settings/verification"),
    ("GET", f"{API}/projects"),   # Mission 2.6 P0: projects (read only; a project is created by POST /runs)
    ("GET", f"{API}/projects/{{project_id}}"),
    ("POST", f"{API}/projects/import/preview"),   # Mission 2.6 Checkpoint B: read a local folder (writes nothing); Origin-protected
    ("POST", f"{API}/projects/import"),           # accept the previewed folder: writes a read-only snapshot
    ("GET", f"{API}/projects/{{project_id}}/conversation"),   # Mission 2.7: the project's conversation and rooms (read only)
    ("POST", f"{API}/projects/{{project_id}}/messages"),       # Mission 2.7: say something to the project (the Manager routes it)
    ("GET", f"{API}/runs/{{run_id}}/engineering"),                 # Mission 2.9: what an engineering run did (plan, diff, tests, review, promotion), from its record
    ("POST", f"{API}/runs/{{run_id}}/engineering/promotion"),      # Mission 2.9: the user's explicit decision to promote reviewed changes (backend-enforced)
    ("POST", f"{API}/runs/{{run_id}}/engineering/rollback"),       # Mission 2.9: restore what a promotion replaced
    ("GET", f"{API}/projects/{{project_id}}/snapshots"),
    ("GET", f"{API}/projects/{{project_id}}/snapshots/{{snapshot_id}}"),
    ("POST", f"{API}/runs"),   # Task 014.5: the first write endpoint (starts planning in the background)
    ("POST", f"{API}/runs/{{run_id}}/approve"),   # Task 014.6: approve (records the decision, runs the Developer on a job)
    ("POST", f"{API}/runs/{{run_id}}/reject"),    # Task 014.6: reject (records the decision and cancels, synchronously)
    ("POST", f"{API}/runs/{{run_id}}/cancel"),    # Mission 2.9.2: stop the operation running on a run (Origin-protected)
    ("GET", f"{API}/agents"),   # Task 3.1: the agent directory (read only)
    ("GET", f"{API}/runs/{{run_id}}/trace"),   # the run's communication trace (read only)
    ("GET", f"{API}/runs/{{run_id}}/snapshot-context"),   # the snapshot an existing-project run is pinned to, and what it shows (read only)
    ("GET", f"{API}/health"),
    ("GET", f"{API}/config"),
    ("GET", f"{API}/planners/ollama/status"),
    ("GET", f"{API}/models"),   # Mission 2: registered models per role, installed or not, memory and readiness (a read)
    ("GET", f"{API}/history"),
    ("GET", f"{API}/history/{{entry_id}}"),
    ("GET", f"{API}/runs/{{run_id}}"),
    ("GET", f"{API}/runs/{{run_id}}/checkpoint"),
    ("GET", f"{API}/runs/{{run_id}}/files"),
    ("GET", f"{API}/runs/{{run_id}}/files/content"),
    ("GET", f"{API}/runs/{{run_id}}/plan.md"),
    ("GET", f"{API}/jobs/{{job_id}}"),  # task 014.2: the job status endpoint (still a read)
}


def version_tuple(text: str) -> tuple:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


class DependencyGuardTests(unittest.TestCase):
    """Missing API packages must make the suite FAIL, not skip."""

    def test_requirements_file_lists_the_api_packages_with_upper_bounds(self):
        lines = [line.strip() for line in (ROOT / "requirements-api.txt").read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")]
        names = {re.split(r"[<>=!~]", line)[0].lower(): line for line in lines}
        self.assertEqual(set(names), {"fastapi", "uvicorn", "httpx"})
        for name, line in names.items():
            self.assertIn(">=", line, name)
            self.assertIn("<", line, f"{name} must have an upper bound (pinned to a release series)")

    def test_installed_versions_satisfy_requirements_api_txt(self):
        for line in (ROOT / "requirements-api.txt").read_text(encoding="utf-8").splitlines():
            match = re.match(r"^(\w+)>=([\d.]+),<([\d.]+)", line.strip())
            if not match:
                continue
            name, low, high = match.groups()
            installed = version_tuple(metadata.version(name))
            self.assertGreaterEqual(installed, version_tuple(low), name)
            self.assertLess(installed, version_tuple(high), name)

    def test_missing_packages_raise_an_import_error_instead_of_skipping(self):
        """Run api_support in a child process where FastAPI cannot be imported: it must raise, naming the file."""
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r}); sys.path.insert(0, {str(ROOT / 'tests')!r})\n"
            "sys.modules['fastapi'] = None\n"  # makes `import fastapi` raise ImportError
            "try:\n"
            "    import api_support\n"
            "except ImportError as error:\n"
            "    print('IMPORT-ERROR', error)\n"
            "else:\n"
            "    print('IMPORTED')\n"
        )
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertIn("IMPORT-ERROR", done.stdout, done.stderr)
        self.assertIn("requirements-api.txt", done.stdout)
        self.assertNotIn("IMPORTED", done.stdout)


class ApiSurfaceTests(ApiTestCase):
    def openapi(self) -> dict:
        response = self.get("/openapi.json")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_the_api_exposes_exactly_the_approved_read_only_endpoints(self):
        found = {(method.upper(), path) for path, methods in self.openapi()["paths"].items() for method in methods}
        self.assertEqual(found, EXPECTED_ENDPOINTS)
        self.assertEqual({(m, p) for m, p in found if m != "GET"},
                         {("POST", f"{API}/runs"), ("POST", f"{API}/runs/{{run_id}}/approve"),
                          ("POST", f"{API}/runs/{{run_id}}/reject"), ("POST", f"{API}/runs/{{run_id}}/cancel"), ("DELETE", f"{API}/history"),
                          ("PUT", f"{API}/settings/verification"), ("POST", f"{API}/projects/import/preview"), ("POST", f"{API}/projects/import"),
                          ("POST", f"{API}/projects/{{project_id}}/messages"), ("POST", f"{API}/runs/{{run_id}}/engineering/promotion"),
                          ("POST", f"{API}/runs/{{run_id}}/engineering/rollback")},
                         "the write endpoints: POST /runs, approve, reject (Phase 3), DELETE /history (Task 014.7), PUT /settings/verification")

    def test_no_route_is_registered_for_any_method_but_get_except_the_four_write_routes(self):
        posts = {f"{API}/runs", f"{API}/runs/{{run_id}}/approve", f"{API}/runs/{{run_id}}/reject", f"{API}/runs/{{run_id}}/cancel", f"{API}/projects/import/preview", f"{API}/projects/import", f"{API}/projects/{{project_id}}/messages",
                 f"{API}/runs/{{run_id}}/engineering/promotion", f"{API}/runs/{{run_id}}/engineering/rollback"}
        for route in self.app.routes:
            methods = getattr(route, "methods", None)
            if methods and route.path.startswith(API):
                allowed = [{"POST"}] if route.path in posts else [{"GET"}, {"DELETE"}] if route.path == f"{API}/history" \
                    else [{"GET"}, {"PUT"}] if route.path == f"{API}/settings/verification" else [{"GET"}]
                self.assertIn(set(methods) - {"HEAD"}, allowed, route.path)

    def test_every_endpoint_has_an_operation_id_and_documents_its_errors(self):
        operation_ids = []
        for path, methods in self.openapi()["paths"].items():
            for method, operation in methods.items():
                operation_ids.append(operation["operationId"])
                for status in ("404", "422", "503", "403"):
                    self.assertIn(status, operation["responses"], f"{method} {path} does not document {status}")
        self.assertEqual(len(operation_ids), len(set(operation_ids)), "operation ids must be unique")

    def test_the_contract_names_its_models(self):
        schemas = set(self.openapi()["components"]["schemas"])
        for name in ("ErrorResponse", "RunView", "HistoryResponse", "CheckpointPreview", "ConfigResponse",
                     "FileContentResponse", "FileListResponse", "HealthResponse", "OllamaStatusResponse", "Actions"):
            self.assertIn(name, schemas)

    def test_the_bundled_documentation_pages_are_off_so_the_api_never_loads_scripts_from_a_cdn(self):
        for path in ("/docs", "/redoc", "/docs/oauth2-redirect"):
            self.assert_error(self.client.get(path), 404, "not_found")


if __name__ == "__main__":
    unittest.main()
