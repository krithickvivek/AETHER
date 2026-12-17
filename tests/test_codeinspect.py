"""Content-level inspection of a snapshot (Mission 2.6, Checkpoint B remediation): what the source files actually show, with evidence, labelled
observed or inferred, never executing project code, never repeating a secret, and honest about what it could not read."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from test_ingestion import SECRET_VALUES, IngestionTestCase, forbid_execution_and_network, sample_project, write
except ImportError:
    from tests.test_ingestion import SECRET_VALUES, IngestionTestCase, forbid_execution_and_network, sample_project, write

from aether import codeinspect as ci
from aether import ingestion as ing
from aether.inspection import find_secret


class FakeReader:
    """The reader interface over a dict: what the inspector is given instead of a folder."""

    def __init__(self, files: dict, broken: tuple = ()):
        self.files, self.broken = files, set(broken)
        self.opened = []

    def paths(self):
        return list(self.files)

    def size(self, path):
        return len(self.files[path].encode("utf-8"))

    def lines(self, path):
        return self.files[path].count("\n") + 1

    def read_text(self, path):
        self.opened.append(path)
        if path in self.broken:
            raise OSError("unreadable")
        return self.files[path]


LAYERED = {
    "README.md": "# Parcels\n",
    "app/__init__.py": '"""Parcel tracking service."""\n',
    "app/main.py": ('"""Application entry: builds the FastAPI app and mounts the routers."""\nimport os\nfrom fastapi import FastAPI\nfrom app.api import parcels\n'
                    'from .config import settings\napp = FastAPI()\napp.include_router(parcels.router, prefix="/v1")\nDB = os.environ.get("DATABASE_URL", "zebra-default-9137")\n'
                    'TOKEN = os.getenv("API_TOKEN")\nif __name__ == "__main__":\n    import uvicorn\n    uvicorn.run(app)\n'),
    "app/config.py": '"""Settings read from the environment."""\nimport os\nclass Settings:\n    debug = os.environ["DEBUG"]\nsettings = Settings()\n',
    "app/api/__init__.py": "",
    "app/api/parcels.py": ('"""HTTP routes for parcels."""\nfrom fastapi import APIRouter\nfrom app.services.tracking import track\nfrom app.models.parcel import Parcel\n'
                           'router = APIRouter(prefix="/parcels")\n@router.get("/{pid}")\ndef get_parcel(pid: int):\n    return track(pid)\n'
                           '@router.post("/")\nasync def create(p: Parcel):\n    return p\n'),
    "app/services/__init__.py": "",
    "app/services/tracking.py": '"""Business rules for tracking a parcel."""\nfrom app.models.parcel import Parcel\ndef track(pid):\n    return Parcel(id=pid)\n',
    "app/models/__init__.py": "",
    "app/models/parcel.py": '"""Parcel data model."""\nfrom pydantic import BaseModel\nclass Parcel(BaseModel):\n    id: int\n',
    "tests/test_parcels.py": "import unittest\nclass T(unittest.TestCase):\n    pass\n",
    ".env.example": "DATABASE_URL=\nAPI_TOKEN=changeme\n",
}


def analyse(files: dict, **kwargs) -> dict:
    return ci.analyse_code(FakeReader(files), **kwargs).public


def walk_evidence(tree):
    """Every evidence reference anywhere in an analysis."""
    if isinstance(tree, dict):
        for key, value in tree.items():
            if key == "evidence" and isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        yield item
            yield from walk_evidence(value)
    elif isinstance(tree, list):
        for item in tree:
            yield from walk_evidence(item)


class PythonAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.result = analyse(LAYERED)

    def test_it_reads_what_each_module_is_responsible_for(self):
        modules = {m["path"]: m for m in self.result["modules"]}
        self.assertEqual(modules["app/api/parcels.py"]["summary"], "HTTP routes for parcels.")
        self.assertEqual(modules["app/api/parcels.py"]["role_basis"], "observed")
        self.assertIn("route", modules["app/api/parcels.py"]["role"].lower())
        self.assertEqual(modules["app/models/parcel.py"]["role"], "Defines data models")
        self.assertEqual([c["name"] for c in modules["app/models/parcel.py"]["classes"]], ["Parcel"])
        self.assertEqual(modules["app/services/tracking.py"]["role_basis"], "inferred")   # known only from its folder name: said so
        self.assertIn("by folder name", modules["app/services/tracking.py"]["role"])

    def test_it_resolves_imports_to_files_in_the_snapshot_and_shows_who_uses_whom(self):
        modules = {m["path"]: m for m in self.result["modules"]}
        self.assertEqual(sorted(modules["app/models/parcel.py"]["imported_by"]), ["app/api/parcels.py", "app/services/tracking.py"])
        self.assertIn("app/config.py", modules["app/main.py"]["imports"])               # a relative import
        self.assertIn("app/api/parcels.py", modules["app/main.py"]["imports"])          # `from app.api import parcels` names a module
        self.assertNotIn("fastapi", json.dumps(modules["app/main.py"]["imports"]))      # outside libraries are not files of the project

    def test_it_finds_routes_with_their_prefixes_and_says_when_a_prefix_may_be_missing(self):
        routes = {(r["method"], r["path"]): r for r in self.result["routes"]}
        self.assertEqual(set(routes), {("GET", "/parcels/{pid}"), ("POST", "/parcels/")})
        self.assertEqual(routes[("GET", "/parcels/{pid}")]["handler"], "get_parcel")
        self.assertEqual(routes[("GET", "/parcels/{pid}")]["framework"], "FastAPI")
        self.assertEqual(routes[("GET", "/parcels/{pid}")]["evidence"], [{"path": "app/api/parcels.py", "line": 6}])
        self.assertTrue(any("include_router" in u and "app/main.py" in u for u in self.result["uncertainty"]),
                        "routers are mounted with a prefix elsewhere: the route table may be incomplete, and that is said")

    def test_it_finds_entry_points_and_the_application_object(self):
        kinds = {(e["path"], e["kind"]) for e in self.result["entry_points"]}
        self.assertIn(("app/main.py", "Python main guard"), kinds)
        self.assertIn(("app/main.py", "FastAPI application object `app`"), kinds)

    def test_it_reports_configuration_by_name_only(self):
        env = {e["name"]: e for e in self.result["env_vars"]}
        self.assertEqual(set(env), {"DATABASE_URL", "API_TOKEN", "DEBUG"})
        self.assertTrue(env["DATABASE_URL"]["has_default"])
        self.assertFalse(env["API_TOKEN"]["has_default"])
        self.assertNotIn("zebra-default-9137", json.dumps(self.result), "a default value is never shown")
        documented = [c for c in self.result["config_files"] if c["path"] == ".env.example"]
        self.assertEqual({c["name"] for c in documented}, {"DATABASE_URL", "API_TOKEN"})
        self.assertNotIn("changeme", json.dumps(self.result), "values in an example env file are never shown")

    def test_frameworks_are_confirmed_from_imports(self):
        frameworks = {f["name"]: f for f in self.result["frameworks"]}
        self.assertEqual(frameworks["FastAPI"]["basis"], "observed")
        self.assertEqual(frameworks["FastAPI"]["files"], 2)
        self.assertIn("Pydantic", frameworks)

    def test_relationships_between_components_are_observed_imports_with_evidence(self):
        edges = {(r["from"], r["to"]): r for r in self.result["relationships"]}
        self.assertIn(("app/api", "app/services"), edges)
        self.assertIn(("app/services", "app/models"), edges)
        self.assertTrue(all(r["basis"] == "observed" and r["evidence"] for r in edges.values()))
        components = {c["name"]: c for c in self.result["components"]}
        self.assertIn("app/services", components["app/api"]["depends_on"])
        self.assertIn("app/api", components["app/services"]["used_by"])

    def test_a_layered_pattern_is_inferred_and_labelled_so_while_what_was_read_is_observed(self):
        patterns = {p["name"]: p for p in self.result["patterns"]}
        layered = next(p for name, p in patterns.items() if name.startswith("Layered separation"))
        self.assertEqual(layered["basis"], "inferred")
        self.assertIn(layered["confidence"], ("low", "medium"))
        self.assertTrue(layered["evidence"])
        self.assertEqual(patterns["HTTP API service"]["basis"], "observed")
        self.assertIsNone(patterns["HTTP API service"]["confidence"], "an observed fact carries no confidence figure")

    def test_without_a_readme_the_purpose_is_inferred_from_the_code_and_marked_low_confidence(self):
        purpose = self.result["inferred_purpose"]
        self.assertEqual((purpose["basis"], purpose["confidence"]), ("inferred", "low"))
        self.assertIn("parcels", purpose["text"])
        self.assertTrue(purpose["evidence"])


class EvidenceAndClaimsTests(unittest.TestCase):
    def test_every_evidence_reference_is_a_file_in_the_snapshot_and_a_real_line_of_it(self):
        reader = FakeReader({**LAYERED, "web/server.js": "const express = require('express')\nconst app = express()\napp.get('/health', h)\nprocess.env.PORT\napp.listen(3000)\n",
                             "svc/main.go": 'package main\nimport "net/http"\nfunc main() {\n http.HandleFunc("/ping", h)\n}\n'})
        result = ci.analyse_code(reader).public
        references = list(walk_evidence(result))
        self.assertGreater(len(references), 25)
        for ref in references:
            self.assertIn(ref["path"], reader.files, ref)
            if ref["line"] is not None:
                self.assertTrue(1 <= ref["line"] <= reader.lines(ref["path"]), ref)

    def test_every_finding_and_pattern_has_evidence_and_a_basis(self):
        result = analyse(LAYERED)
        self.assertTrue(result["findings"])
        for finding in result["findings"]:
            self.assertTrue(finding["evidence"], finding)
            self.assertIn(finding["basis"], ("observed", "inferred"))
            self.assertEqual(finding["confidence"] is not None, finding["basis"] == "inferred", finding)
        for pattern in result["patterns"]:
            self.assertTrue(pattern["evidence"], pattern)

    def test_an_architectural_feature_is_not_claimed_without_supporting_evidence(self):
        result = analyse({"util.py": "def add(a, b):\n    return a + b\n", "README.md": "x\n"})
        self.assertEqual(result["patterns"], [])
        self.assertEqual(result["routes"], [])
        self.assertEqual(result["entry_points"], [])
        self.assertIsNone(result["inferred_purpose"])
        self.assertFalse(any(f["category"] in ("pattern", "api") for f in result["findings"]))

    def test_a_route_like_call_in_a_project_that_imports_no_web_framework_is_not_called_a_framework_route(self):
        result = analyse({"a.py": "from lib import thing\n@thing.get('/x')\ndef f():\n    pass\n"})
        self.assertEqual([r["framework"] for r in result["routes"]], [None])
        self.assertTrue(any("framework could not be identified" in u for u in result["uncertainty"]))

    def test_a_layered_claim_needs_a_route_module_that_really_imports_those_layers(self):
        flat = {"api/routes.py": "from fastapi import APIRouter\nr = APIRouter()\n@r.get('/a')\ndef a():\n    pass\n", "services/x.py": "def f():\n    pass\n"}
        result = analyse(flat)
        self.assertFalse(any(p["name"].startswith("Layered") for p in result["patterns"]), "folder names alone do not make a layered architecture")

    def test_inferred_roles_are_labelled_inferred(self):
        result = analyse({"services/x.py": "def f():\n    pass\n"})
        module = result["modules"][0]
        self.assertEqual(module["role_basis"], "inferred")


class JavaScriptGoJavaTests(unittest.TestCase):
    def test_express_routes_env_and_relative_imports(self):
        result = analyse({"package.json": '{"dependencies": {"express": "4"}}', "server.js": "const express = require('express')\nconst u = require('./util')\nconst app = express()\n"
                          "app.get('/health', (q, r) => r.end())\napp.post('/orders', h)\nconst p = process.env.PORT\napp.listen(3000)\n",
                          "util.js": "module.exports = 1\n"})
        self.assertEqual({(r["method"], r["path"], r["framework"]) for r in result["routes"]}, {("GET", "/health", "Express"), ("POST", "/orders", "Express")})
        self.assertEqual([e["name"] for e in result["env_vars"]], ["PORT"])
        server = next(m for m in result["modules"] if m["path"] == "server.js")
        self.assertEqual(server["imports"], ["util.js"])

    def test_next_pages_are_routes_only_when_next_is_a_dependency(self):
        files = {"pages/index.js": "export default function Home() {}\n", "pages/blog/[slug].js": "export default function P() {}\n"}
        self.assertEqual(analyse(files)["routes"], [])
        routes = analyse({**files, "package.json": '{"dependencies": {"next": "14"}}'})["routes"]
        self.assertEqual({r["path"] for r in routes}, {"/", "/blog/:slug"})
        self.assertTrue(all(r["framework"] == "Next.js" for r in routes))

    def test_go_and_java_are_read_for_their_entry_points_and_routes(self):
        result = analyse({"go.mod": "module example.com/x\n", "cmd/main.go": 'package main\nimport (\n "net/http"\n "os"\n)\nfunc main() {\n http.HandleFunc("/ping", h)\n _ = os.Getenv("GO_PORT")\n}\n',
                          "src/Ctl.java": 'package a;\nimport org.springframework.web.bind.annotation.RestController;\n@RestController\n@RequestMapping("/api")\npublic class Ctl {\n'
                                          '  @GetMapping("/items")\n  public void items() {}\n  public static void main(String[] a) {}\n}\n'})
        routes = {(r["method"], r["path"]) for r in result["routes"]}
        self.assertEqual(routes, {("ANY", "/ping"), ("GET", "/api/items")})
        self.assertEqual({e["name"] for e in result["env_vars"]}, {"GO_PORT"})
        self.assertEqual({e["path"] for e in result["entry_points"]}, {"cmd/main.go", "src/Ctl.java"})


class HonestyTests(unittest.TestCase):
    def test_unsupported_languages_and_unreadable_files_are_reported_not_hidden(self):
        files = {"a.py": "def (:\n", "ok.py": "def f():\n    pass\n", "lib.rs": "fn main() {}\n", "x.rb": "puts 1\n", "web/big.js": "x = 1\n" * 100,
                 "gone.py": "x = 1\n", "deep.py": "x = " + "(" * 6000 + "1" + ")" * 6000 + "\n"}
        reader = FakeReader(files, broken=("gone.py",))
        result = ci.analyse_code(reader, max_file_bytes=300).public
        unreadable = {u["path"]: u["reason"] for u in result["unreadable"]}
        self.assertIn("syntax error", unreadable["a.py"])
        self.assertIn("could not be read", unreadable["gone.py"])
        self.assertIn("size limit", unreadable["deep.py"])
        self.assertEqual({n["language"]: n["files"] for n in result["not_inspected"]}, {"Rust": 1, "Ruby": 1})
        self.assertTrue(result["bounded"])
        self.assertEqual(result["files_inspected"], 1)
        text = " ".join(result["uncertainty"])
        self.assertIn("Rust", text)
        self.assertIn("could not be inspected", text)
        self.assertNotIn("web/big.js", [m["path"] for m in result["modules"]])

    def test_a_pathological_file_is_reported_not_a_crash(self):
        deep = "x = " + "(" * 20000 + "1" + ")" * 20000 + "\n"
        result = analyse({"deep.py": deep, "ok.py": "def f():\n    pass\n"}, max_file_bytes=10 ** 6)
        self.assertEqual([u["path"] for u in result["unreadable"]], ["deep.py"])
        self.assertEqual(result["files_inspected"], 1)

    def test_the_time_budget_stops_the_analysis_and_says_so(self):
        ticks = iter(range(0, 1000, 1))
        result = ci.analyse_code(FakeReader({f"m{i}.py": "x = 1\n" for i in range(20)}), time_budget=5, clock=lambda: next(ticks)).public
        self.assertTrue(result["bounded"])
        self.assertGreater(result["skipped_by_time_budget"], 0)
        self.assertLess(result["files_inspected"], 20)
        self.assertTrue(any("time budget" in u for u in result["uncertainty"]))

    def test_it_reads_only_through_the_reader_it_was_given(self):
        reader = FakeReader(LAYERED)
        with forbid_execution_and_network():
            ci.analyse_code(reader)
        self.assertTrue(set(reader.opened) <= set(LAYERED))


class SecretSafetyTests(unittest.TestCase):
    def test_a_file_that_holds_a_secret_is_not_inspected_and_nothing_from_it_appears(self):
        files = {"ok.py": '"""Fine."""\ndef f():\n    pass\n', "leak.py": f'"""Holds a key."""\nKEY = "{SECRET_VALUES[0]}"\nimport os\nos.getenv("LEAKED_NAME")\n',
                 "pw.py": f"password = '{SECRET_VALUES[2]}'\nimport boto3\n"}
        result = analyse(files)
        dumped = json.dumps(result)
        for value in SECRET_VALUES:
            self.assertNotIn(value, dumped)
        self.assertNotIn("LEAKED_NAME", dumped, "nothing is taken from a file that holds a secret")
        self.assertNotIn("Holds a key", dumped)
        reasons = {u["path"]: u["reason"] for u in result["unreadable"]}
        self.assertIn("secret", reasons["leak.py"])
        self.assertIn("secret", reasons["pw.py"])

    def test_secret_shaped_text_taken_from_a_clean_file_is_withheld(self):
        token = SECRET_VALUES[3]
        files = {"a.py": f'"""Deploy with {token} please."""\nfrom fastapi import FastAPI, APIRouter\nr = APIRouter()\n@r.get("/{SECRET_VALUES[1]}")\ndef f():\n    pass\n',
                 "b.py": "x = 1\n"}
        # the docstring and the route both contain secret-shaped strings: the whole file is skipped before anything is read from it
        dumped = json.dumps(analyse(files))
        for value in SECRET_VALUES:
            self.assertNotIn(value, dumped)

    def test_the_final_sweep_catches_a_secret_that_got_into_any_string(self):
        swept = ci._sweep({"a": [f"token {SECRET_VALUES[0]}", {"b": SECRET_VALUES[1]}], "n": 3})
        self.assertNotIn(SECRET_VALUES[0], json.dumps(swept))
        self.assertNotIn(SECRET_VALUES[1], json.dumps(swept))
        self.assertEqual(swept["n"], 3)

    def test_nothing_in_the_analysis_looks_like_a_secret(self):
        for text in self.strings(analyse(LAYERED)):
            self.assertFalse(find_secret(text), text)

    def strings(self, tree):
        if isinstance(tree, str):
            yield tree
        elif isinstance(tree, dict):
            for value in tree.values():
                yield from self.strings(value)
        elif isinstance(tree, list):
            for value in tree:
                yield from self.strings(value)


class NeverExecutesTests(IngestionTestCase):
    def test_inspecting_a_project_whose_code_would_leave_a_marker_never_runs_it(self):
        sample_project(self.project)
        write(self.project, "shipment/danger.py", "open('EXECUTED_DANGER.txt', 'w').write('x')\nraise SystemExit(1)\n")
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as scratch:
            os.chdir(scratch)
            try:
                with forbid_execution_and_network():
                    manifest = self.accept()[1]
                    reader = ing.SnapshotStore(Path(self.runs) / "projects").reader(manifest["project_id"], manifest["snapshot_id"])
                    result = ci.analyse_code(reader).public
                self.assertEqual(os.listdir(scratch), [], "no project code was executed")
            finally:
                os.chdir(cwd)
        for marker in ("EXECUTED_SETUP.txt", "EXECUTED_CONFTEST.txt", "EXECUTED_INIT.txt", "EXECUTED_DANGER.txt"):
            self.assertFalse((self.project / marker).exists())
        self.assertIn("shipment/main.py", {e["path"] for e in result["entry_points"]})

    def test_the_summary_stored_with_a_snapshot_carries_the_content_analysis_and_equals_the_preview_of_it(self):
        sample_project(self.project)
        root = ing.validate_root(str(self.project), self.runs)
        previewed = ing.summarise_scan(ing.MemoryReader(ing.scan(root, ing.resolve_limits())), ing.scan(root, ing.resolve_limits()), ing.resolve_limits())
        _, manifest, stored, _ = self.accept()
        self.assertEqual(stored["code"], previewed["code"], "what the user previewed is what was stored")
        self.assertGreater(stored["code"]["files_inspected"], 0)
        self.assertEqual(stored["code"]["source_files"], 7)
        self.assertIn("FastAPI", {f["name"] for f in stored["code"]["frameworks"]})
        for value in SECRET_VALUES:
            self.assertNotIn(value, json.dumps(stored))
        self.assertEqual(stored["purpose"]["basis"], "observed")   # the README states it
        self.assertEqual(manifest["summary_id"], ing.sha256_hex(json.dumps(stored, sort_keys=True).encode("utf-8"))[:16])


if __name__ == "__main__":
    unittest.main()
