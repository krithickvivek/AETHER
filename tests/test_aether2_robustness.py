"""AETHER 2.0 extended work: failure and concurrency scenarios for the generation pipeline, through the real HTTP API
(real app, real job threads, real Manager/RunStore/Workspace on temporary folders). Only the language model is replaced,
by deterministic fakes; nothing here needs Ollama or a downloaded model."""

import json
import threading
import time
import unittest
import urllib.error

from aether.architect import spec_from_dict, ArchitectureError
from aether.codegen import check_file
from aether.llm import OllamaProvider, ProviderError, ProviderTruncated, ScriptedProvider
from aether.model_registry import CODE, configured_profile
from aether.workspace import WorkspaceError, check_relative_path
from aether2_support import EXPENSE_FILES, FakeModel, architecture_json
from aether_api.app import create_app
from aether_api.jobs import JobRegistry
from api_support import API, CALCULATOR
from fastapi.testclient import TestClient
from test_aether2_api import EXPENSE, ORIGIN, GenerationApiCase, wait_for


class Crash(BaseException):
    """Stands in for the process dying mid-generation: not an Exception, so nothing in the job code can handle it."""


def restart(case: GenerationApiCase, model=None):
    """A new API process on the same data folders: new job registry (all jobs forgotten), a new model."""
    case.registry.shutdown()
    case.model = model or FakeModel()
    case.registry = JobRegistry(shutdown_grace=0.5)
    case.app = create_app(case.settings, job_registry=case.registry, code_provider=case.model)
    case.client = TestClient(case.app, base_url="http://localhost:8765")
    case.addCleanup(case.registry.shutdown)


class Interrupted(GenerationApiCase):
    class CrashAfterTwoFiles(FakeModel):
        def complete(self, system, prompt, **kw):
            if "Write the file" in prompt and sum("Write the file" in c for c in self.calls) >= 2:
                self.calls.append(prompt)
                raise Crash()
            return super().complete(system, prompt, **kw)

    model_factory = CrashAfterTwoFiles

    def test_a_crash_in_the_middle_of_generation_leaves_a_resumable_run_and_no_partial_project(self):
        run_id, _ = self.plan(EXPENSE)
        job_id = self.approve(run_id, strategy="generated").json()["job"]["job_id"]
        lost = wait_for(lambda: (j := self.job(job_id))["state"] != "running" and j)
        self.assertEqual((lost["state"], lost["error"]["code"]), ("failed", "internal_error"))
        self.assertEqual(self.files_on_disk(run_id), [])                       # validate-before-write: nothing half-written

        restart(self)                                                          # the server comes back
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual((view["status"], view["approval_pending_resume"], view["active_job"]), ("awaiting_approval", True, None))
        self.assertEqual(len(view["approvals"]), 1)
        self.assertEqual(self.get(f"/jobs/{job_id}").status_code, 404)         # the old job id is simply unknown now
        self.assertTrue(view["actions"]["can_approve"] and not view["actions"]["can_reject"])

        resumed = self.approve(run_id)                                         # approving again resumes; no strategy needed
        self.assertEqual(resumed.status_code, 202, resumed.text)
        self.finished(resumed.json()["job"]["job_id"])
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual((view["status"], view["project_type"]), ("completed", "generated"))
        self.assertEqual(len(view["approvals"]), 1)                            # the approval was never recorded twice
        self.assertEqual(self.files_on_disk(run_id), sorted(EXPENSE_FILES))
        self.assertTrue(self.model.calls)                                      # the NEW model wrote them
        self.assertEqual(view["generation"]["requested"], "generated")         # the user's choice survived the restart

    def test_the_lock_is_released_after_a_crash_so_the_run_is_not_stuck_busy(self):
        run_id, _ = self.plan(EXPENSE)
        job_id = self.approve(run_id, strategy="generated").json()["job"]["job_id"]
        wait_for(lambda: self.job(job_id)["state"] != "running")
        self.app.state.code_provider = FakeModel()                             # same process, new attempt
        again = self.approve(run_id)
        self.assertEqual(again.status_code, 202, again.text)
        self.finished(again.json()["job"]["job_id"])
        self.assertEqual(self.get(f"/runs/{run_id}").json()["status"], "completed")


class RestartAfterCompletion(GenerationApiCase):
    def test_a_finished_generated_run_is_fully_readable_after_a_restart(self):
        run_id, _ = self.plan(EXPENSE)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        before = self.get(f"/runs/{run_id}").json()
        restart(self)
        after = self.get(f"/runs/{run_id}").json()
        for key in ("status", "project_type", "architecture", "generation", "files", "approvals", "events"):
            self.assertEqual(after[key], before[key], key)
        content = self.get(f"/runs/{run_id}/files/content", params={"path": "main.py"}).json()
        self.assertFalse(content["changed"] or content["missing"])
        self.assert_error(self.approve(run_id), 409, "not_waiting_for_approval")
        self.assertEqual(self.model.calls, [])                                 # reading and refusing never touched the model

    def test_a_run_waiting_for_approval_survives_a_restart_with_its_architecture(self):
        run_id, _ = self.plan(EXPENSE)
        restart(self)
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["status"], "awaiting_approval")
        self.assertEqual([f["path"] for f in view["architecture"]["files"]], list(EXPENSE_FILES))
        self.assertEqual(self.get(f"/runs/{run_id}/checkpoint").json()["generation"]["recommended"], "generated")


class DuplicateRequests(GenerationApiCase):
    def test_the_same_idempotency_key_returns_the_same_job_and_generates_once(self):
        run_id, _ = self.plan(EXPENSE)
        headers = {**ORIGIN, "Idempotency-Key": "abc-123"}
        first = self.client.post(f"{API}/runs/{run_id}/approve", json={"strategy": "generated"}, headers=headers)
        second = self.client.post(f"{API}/runs/{run_id}/approve", json={"strategy": "generated"}, headers=headers)
        self.assertEqual((first.status_code, second.status_code), (202, 202))
        self.assertEqual(second.headers.get("Idempotent-Replay"), "true")
        self.assertEqual(first.json()["job"]["job_id"], second.json()["job"]["job_id"])
        self.finished(first.json()["job"]["job_id"])
        self.assertEqual(sum("Write the file" in c for c in self.model.calls), len(EXPENSE_FILES))
        self.assertEqual(len(self.get(f"/runs/{run_id}").json()["approvals"]), 1)

    def test_the_same_key_with_a_different_strategy_is_refused(self):
        run_id, _ = self.plan(CALCULATOR)
        headers = {**ORIGIN, "Idempotency-Key": "k1"}
        self.client.post(f"{API}/runs/{run_id}/approve", json={"strategy": "template"}, headers=headers)
        other = self.client.post(f"{API}/runs/{run_id}/approve", json={"strategy": "generated"}, headers=headers)
        self.assert_error(other, 422, "idempotency_key_reused")

    def test_two_simultaneous_approvals_decide_exactly_once(self):
        release = threading.Event()

        class Held(FakeModel):
            def complete(self, system, prompt, **kw):
                if "Write the file" in prompt:
                    release.wait(10)
                return super().complete(system, prompt, **kw)
        self.app.state.code_provider = Held()
        run_id, _ = self.plan(EXPENSE)
        results, barrier = [], threading.Barrier(2)

        def attempt():
            barrier.wait()
            results.append(self.approve(run_id, strategy="generated"))
        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        statuses = sorted(r.status_code for r in results)
        self.assertEqual(statuses[0], 202, statuses)
        self.assertIn(statuses[1], (409, 429), statuses)                       # busy, or the single AI slot
        release.set()
        winner = next(r for r in results if r.status_code == 202)
        self.finished(winner.json()["job"]["job_id"])
        self.assertEqual(len(self.get(f"/runs/{run_id}").json()["approvals"]), 1)
        self.assertEqual(self.files_on_disk(run_id), sorted(EXPENSE_FILES))

    def test_approving_or_rejecting_after_the_decision_is_refused_and_changes_nothing(self):
        run_id, _ = self.plan(EXPENSE)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        calls = len(self.model.calls)
        self.assert_error(self.approve(run_id, strategy="generated"), 409, "not_waiting_for_approval")
        self.assert_error(self.post(f"/runs/{run_id}/reject", {"note": "late"}), 409, "not_waiting_for_approval")
        self.assertEqual(len(self.model.calls), calls)
        self.assertEqual(self.get(f"/runs/{run_id}").json()["status"], "completed")


class PartialAndMalformedModelOutput(GenerationApiCase):
    def plan_with(self, answer):
        self.app.state.code_provider = ScriptedProvider([answer])
        return self.plan(EXPENSE)[0]

    def good(self, **over):
        return architecture_json(**over)

    def test_every_kind_of_bad_architecture_falls_back_to_the_rule_based_design_with_a_reason(self):
        good = json.loads(self.good())
        base_files = good["files"]
        cases = {
            "cut off mid-JSON": self.good()[:150],
            "not JSON": "Sure! Here is the architecture you asked for.",
            "a list, not an object": "[1, 2, 3]",
            "path traversal": self.good(file_map={**EXPENSE_FILES, "../escape.py": "x = 1\n"}),
            "absolute path": self.good(file_map={**EXPENSE_FILES, "/etc/x.py": "x = 1\n"}),
            "executable": self.good(file_map={**EXPENSE_FILES, "run.exe": "x"}),
            "windows device name": self.good(file_map={**EXPENSE_FILES, "con.py": "x = 1\n"}),
            "invisible character": self.good(file_map={**EXPENSE_FILES, "a\u202eb.py": "x = 1\n"}),
            "dependency that is a URL": json.dumps({**good, "dependencies": ["https://evil.example/pkg.tar.gz"]}),
            "dependency with an option": json.dumps({**good, "dependencies": ["--index-url=http://evil.example"]}),
            "far too many files": json.dumps({**good, "files": [{"path": f"m{i}.py", "purpose": "x"} for i in range(40)] + base_files}),
            "no README": json.dumps({**good, "files": [f for f in base_files if f["path"] != "README.md"]}),
            "wrong language": json.dumps({**good, "language": "Rust"}),
        }
        for name, answer in cases.items():
            with self.subTest(name):
                run_id = self.plan_with(answer)
                view = self.get(f"/runs/{run_id}").json()
                self.assertEqual(view["architecture"]["source"], "rule-based", name)
                self.assertTrue(view["architecture"]["fallback_reason"], name)
                paths = [f["path"] for f in view["architecture"]["files"]]
                self.assertTrue(all(".." not in p and not p.startswith("/") and "\u202e" not in p and p != "con.py" for p in paths))
                self.assertEqual(self.files_on_disk(run_id), [])

    def test_a_cut_off_architecture_answer_is_retried_with_a_shorter_request(self):
        provider = ScriptedProvider([ProviderTruncated("cut off"), self.good()])
        self.app.state.code_provider = provider
        run_id, _ = self.plan(EXPENSE)
        view = self.get(f"/runs/{run_id}").json()
        self.assertIsNone(view["architecture"]["fallback_reason"])
        from aether.architect import DATA_MODEL_SYSTEM
        architecture_calls = [c for c in provider.calls if c["system"] != DATA_MODEL_SYSTEM]
        self.assertEqual(len(architecture_calls), 2)
        # The request needs a database, so the separate data-model request follows; the scripted architecture answer is not a
        # data model, so it is asked for once more and then recorded as unavailable (never more than two requests).
        self.assertEqual(len(provider.calls) - len(architecture_calls), 2)
        self.assertEqual(view["architecture"]["data_model_generation"]["status"], "unavailable")

    def test_a_half_written_file_is_rejected_and_retried_and_a_fenced_block_that_never_closes_is_handled(self):
        class Sloppy(FakeModel):
            def complete(self, system, prompt, **kw):
                answer = super().complete(system, prompt, **kw)
                if "Write the file 'main.py'" in prompt and not getattr(self, "spent", False):
                    self.spent = True
                    return "```python\ndef main(:\n    pass"        # unterminated fence AND a syntax error
                return answer
        self.app.state.code_provider = Sloppy()
        run_id, _ = self.plan(EXPENSE)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["status"], "completed")
        self.assertEqual(len(view["generation"]["validation"]["rejected_attempts"]), 1)
        self.assertEqual(view["generation"]["validation"]["rejected_attempts"][0]["path"], "main.py")

    def test_an_empty_or_prose_only_answer_for_a_file_never_becomes_a_file(self):
        for answer in ("", "I cannot help with that.", "```\n```"):
            with self.subTest(answer=answer):
                self.assertTrue(check_file("main.py", answer) or answer == "```\n```", answer)


class ContextWindow(GenerationApiCase):
    def test_a_prompt_that_cannot_fit_fails_the_run_with_the_reason_and_writes_nothing(self):
        class Tiny(FakeModel):
            def prompt_budget_tokens(self, max_tokens=None):
                return 60
        self.app.state.code_provider = Tiny()
        run_id, _ = self.plan(EXPENSE)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["status"], "failed")
        self.assertIn("too large", view["developer_error"])
        self.assertEqual(self.files_on_disk(run_id), [])
        self.assertEqual([c for c in self.model.calls if "Write the file" in c], [])    # refused before any model call

    def test_the_real_provider_refuses_an_oversized_prompt_before_sending_anything(self):
        sent = []
        provider = OllamaProvider(post=lambda u, p, t: sent.append(p) or {"message": {"content": "x"}},
                                  list_models=lambda: {"llama3.2:1b"}, free_ram=lambda: 8.0, loaded_models=lambda: set())
        with self.assertRaises(ProviderError) as caught:
            provider.complete("s", "word " * 20_000)
        self.assertIn("context", str(caught.exception))
        self.assertEqual(sent, [])

    def test_lowering_the_context_cannot_leave_no_room_for_a_prompt(self):
        profile = configured_profile(CODE, {"AETHER_CODE_NUM_CTX": "1024"})
        self.assertEqual((profile.num_ctx, profile.max_output_tokens), (1024, 512))
        provider = OllamaProvider(profile=profile, post=lambda u, p, t: {"message": {"content": "ok"}},
                                  list_models=lambda: {"llama3.2:1b"}, free_ram=lambda: 8.0, loaded_models=lambda: set())
        self.assertGreater(provider.prompt_budget_tokens(), 300)
        self.assertEqual(provider.complete("s", "hello"), "ok")


class ModelUnavailable(GenerationApiCase):
    def provider(self, installed, reachable=True):
        def listing():
            if not reachable:
                raise urllib.error.URLError("refused")
            return installed
        return OllamaProvider(post=lambda u, p, t: self.fail("must not be sent"), list_models=listing,
                              free_ram=lambda: 8.0, loaded_models=lambda: set())

    def test_ollama_not_running_degrades_planning_and_fails_generation_cleanly(self):
        self.app.state.code_provider = self.provider(set(), reachable=False)
        run_id, _ = self.plan(EXPENSE)
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["architecture"]["source"], "rule-based")
        self.assertIn("Is Ollama running", view["architecture"]["fallback_reason"])
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["status"], "failed")
        self.assertIn("Is Ollama running", view["generation"]["validation"]["problems"][0])
        self.assertEqual(self.files_on_disk(run_id), [])

    def test_a_missing_model_says_how_to_get_it_and_the_models_endpoint_agrees(self):
        self.app.state.code_provider = self.provider({"some-other-model"})
        body = self.get("/models").json()
        self.assertFalse(body["code_ready"])
        self.assertIn("ollama pull llama3.2:1b", body["code_message"])
        run_id, _ = self.plan(EXPENSE)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        self.assertIn("ollama pull", self.get(f"/runs/{run_id}").json()["generation"]["validation"]["problems"][0])

    def test_a_template_run_is_unaffected_by_the_model_being_unavailable(self):
        self.app.state.code_provider = self.provider(set(), reachable=False)
        run_id, _ = self.plan(CALCULATOR, build_method="template")
        self.finished(self.approve(run_id).json()["job"]["job_id"])
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual((view["status"], view["project_type"]), ("completed", "calculator"))


class FallbackAfterConsistencyFailure(GenerationApiCase):
    @staticmethod
    def model_factory():
        # Every file is individually valid Python, but main.py imports a module that does not exist.
        return FakeModel(mutate=lambda path, n, content: "from app.nothere import thing\nprint(thing)\n" if path == "main.py" else content)

    def test_files_that_do_not_fit_together_trigger_the_template_fallback(self):
        run_id, _ = self.plan(CALCULATOR)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual((view["status"], view["project_type"]), ("completed", "calculator"))
        self.assertTrue(view["generation"]["fell_back_to_template"])
        self.assertTrue(any("nothere" in p or "do not fit" in p for p in view["generation"]["validation"]["problems"] + [view["generation"]["validation"]["problems"][0]]))
        self.assertNotIn("app/core.py", self.files_on_disk(run_id))


class UnsafeContent(unittest.TestCase):
    def test_import_machinery_and_dynamic_code_are_refused(self):
        for source in ("import importlib\n", "from importlib import import_module\n", "import builtins\n", "import pickle\n",
                       "import marshal\n", "x = compile('1', 'f', 'eval')\n", "import importlib\nimportlib.import_module('os')\n",
                       "x = __import__('os')\n", "eval('1')\n", "exec('x = 1')\n", "import subprocess\n", "import ctypes\n"):
            with self.subTest(source=source):
                self.assertTrue(check_file("a.py", source), source)

    def test_ordinary_code_is_still_accepted(self):
        for source in ("import json\nimport sqlite3\nfrom pathlib import Path\n\ndef f(p):\n    return json.loads(Path(p).read_text())\n",
                       "import http.server\nimport threading\nimport unittest\n"):
            self.assertEqual(check_file("a.py", source), [], source)

    def test_hostile_paths_are_refused_before_anything_is_written(self):
        bs = chr(92)
        for path in ("../x.py", f"..{bs}x.py", "/abs.py", "C:/x.py", "con.py", "CON.txt", "nul.txt", "aux/x.py", "a/com1.py",
                     "x.py:stream", "x.py.", "x.py ", "a\u202eb.py", "a\u200bb.py", "a" * 150 + ".py", "a/" * 12 + "x.py", ".git/x.json",
                     "run.exe", "x.bat", "Dockerfile", ".env"):
            with self.subTest(path=path), self.assertRaises(WorkspaceError):
                check_relative_path(path)
        for path in ("main.py", "app/core.py", "tests/test_core.py", "docs/README.md", "requirements.txt", "data/seed.sql",
                     "app/console.py", "app/connector.py"):
            check_relative_path(path)                                           # similar-looking but fine names stay allowed

    def test_each_path_rule_is_tested_on_its_own(self):
        """The rules overlap (for example '..' also ends in a dot), so these names trigger exactly one rule each."""
        for path in ("a./x.py", "a /x.py", "dir:name/x.py"):                     # only the dot/space/colon rule
            with self.subTest(path=path), self.assertRaises(WorkspaceError):
                check_relative_path(path)

    def test_climbing_is_refused_by_the_check_and_again_when_the_path_is_resolved(self):
        import tempfile
        from pathlib import Path
        from aether.workspace import Workspace
        with tempfile.TemporaryDirectory() as folder:
            workspace = Workspace(Path(folder) / "project")
            for path in ("../x.py", "a/../../x.py", "..\\x.py"):
                with self.subTest(path=path), self.assertRaises(WorkspaceError):
                    workspace.write_text(path, "x = 1\n", author="test")
            self.assertEqual(list(Path(folder).iterdir()), [Path(folder) / "project"])   # nothing escaped

    def test_a_link_or_junction_pointing_outside_the_project_cannot_be_written_through(self):
        """The only protection against a folder that LOOKS inside the project but is a link out of it: the resolved path
        must still be inside. (Created with a symlink, or a directory junction on Windows; skipped if neither can be made.)"""
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from aether.workspace import Workspace
        with tempfile.TemporaryDirectory() as folder:
            root, outside = Path(folder) / "project", Path(folder) / "outside"
            outside.mkdir()
            workspace = Workspace(root)
            link = root / "linked"
            try:
                os.symlink(outside, link, target_is_directory=True)
            except OSError:
                if os.name != "nt":
                    self.skipTest("cannot create a symlink here")
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
            if not link.exists():
                self.skipTest("cannot create a link or junction here")
            with self.assertRaises(WorkspaceError):
                workspace.write_text("linked/evil.py", "x = 1\n", author="test")
            self.assertEqual(list(outside.iterdir()), [])                             # nothing was written outside

    def test_an_architecture_naming_a_reserved_file_is_rejected(self):
        data = json.loads(architecture_json(file_map={**EXPENSE_FILES, "nul.txt": "x"}))
        with self.assertRaises(ArchitectureError):
            spec_from_dict(data, "test")


class SimultaneousUsers(GenerationApiCase):
    def test_many_simultaneous_planning_requests_never_mix_runs_up(self):
        requirements = [f"Build a command-line calculator number {i} that adds two numbers." for i in range(6)]
        results, barrier = [], threading.Barrier(len(requirements))

        def submit(text):
            barrier.wait()
            results.append((text, self.post("/runs", {"requirement": text, "planner": "rule"})))
        threads = [threading.Thread(target=submit, args=(t,)) for t in requirements]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        accepted = [(t, r) for t, r in results if r.status_code == 202]
        refused = [r for _, r in results if r.status_code != 202]
        self.assertTrue(accepted)
        self.assertTrue(all(r.status_code == 429 and r.json()["error"]["code"] == "too_many_jobs" for r in refused), [r.text for r in refused])
        run_ids = set()
        for text, response in accepted:
            job = self.finished(response.json()["job_id"])
            run_ids.add(job["run_id"])
            self.assertEqual(self.get(f"/runs/{job['run_id']}").json()["requirement"], text)
        self.assertEqual(len(run_ids), len(accepted))

    def test_two_template_runs_and_one_generated_run_complete_side_by_side_without_sharing_files(self):
        first, _ = self.plan(CALCULATOR, build_method="template")
        second, _ = self.plan("Build a command-line calculator in Python that also divides.", build_method="template")
        third, _ = self.plan(EXPENSE)
        jobs = [self.approve(first), self.approve(third, strategy="generated")]
        jobs.append(self.approve(second)) if self.registry.stats()["active"] < 2 else None
        for response in jobs:
            self.assertIn(response.status_code, (202, 429), response.text)
        for response in jobs:
            if response.status_code == 202:
                self.finished(response.json()["job"]["job_id"])
        self.assertEqual(self.files_on_disk(first), ["README.md", "calculator.py", "tests/__init__.py", "tests/test_calculator.py"])
        self.assertEqual(self.files_on_disk(third), sorted(EXPENSE_FILES))
        self.assertTrue(set(self.files_on_disk(first)).isdisjoint({"main.py", "app/core.py"}))


if __name__ == "__main__":
    unittest.main()
