"""AETHER 2.0: the LLM provider layer and the Architect Agent (contract, validation, fallback, persistence)."""

import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from aether.architect import (
    ArchitectAgent, ArchitectureError, FallbackArchitect, LLMArchitect, NOTES_KEY, RuleBasedArchitect,
    architecture_from_context, spec_from_dict,
)
from aether.context import DONE, FAILED, ProjectContext, RunStore
from aether.llm import OllamaProvider, ProviderError, ScriptedProvider
from aether.models import Plan, PlanStep, TaskBrief
from aether2_support import architecture_json

BRIEF = TaskBrief("Build an expense tracker.", [])
PLAN = Plan("Build an expense tracker.", "RuleBasedPlanner", [PlanStep("Design", "Choose the stack")])


class OllamaProviderTests(unittest.TestCase):
    def test_only_local_servers_and_approved_models(self):
        with self.assertRaises(ValueError):
            OllamaProvider(base_url="http://example.com:11434")
        with self.assertRaises(ValueError):
            OllamaProvider(base_url="https://127.0.0.1:11434")
        with self.assertRaises(ValueError):
            OllamaProvider(model="some-cloud-model")

    def test_request_shape_and_answer(self):
        seen = {}

        def post(url, payload, timeout):
            seen.update(url=url, payload=payload, timeout=timeout)
            return {"message": {"content": "hello"}}

        provider = OllamaProvider(post=post)
        self.assertEqual(provider.complete("sys", "user", json_mode=True, timeout=7), "hello")
        self.assertEqual(seen["url"], "http://127.0.0.1:11434/api/chat")
        self.assertEqual(seen["payload"]["format"], "json")
        self.assertFalse(seen["payload"]["stream"])
        self.assertEqual(seen["timeout"], 7)

    def test_every_failure_becomes_a_provider_error_without_internals(self):
        failures = [TimeoutError("slow"), urllib.error.URLError("refused"), urllib.error.URLError(TimeoutError()),
                    ConnectionResetError("reset"), ValueError("bad json")]
        for failure in failures:
            def post(url, payload, timeout, failure=failure):
                raise failure
            with self.subTest(failure=repr(failure)), self.assertRaises(ProviderError) as caught:
                OllamaProvider(post=post).complete("s", "p")
            self.assertNotIn("Traceback", str(caught.exception))
        for bad in ({}, {"message": {}}, {"message": {"content": 5}}, None):
            with self.subTest(bad=bad), self.assertRaises(ProviderError):
                OllamaProvider(post=lambda u, p, t, bad=bad: bad).complete("s", "p")

    def test_oversized_prompt_is_refused_before_sending(self):
        def post(url, payload, timeout):
            raise AssertionError("must not be sent")
        with self.assertRaises(ProviderError):
            OllamaProvider(post=post).complete("s", "x" * 30_000)


class SpecValidationTests(unittest.TestCase):
    def good(self, **overrides):
        return json.loads(architecture_json(**overrides))

    def test_valid_spec_round_trips(self):
        spec = spec_from_dict(self.good())
        self.assertEqual(spec_from_dict(json.loads(spec.to_json())).to_dict(), spec.to_dict())
        self.assertIn("app/core.py", spec.file_paths())

    def test_unsafe_or_invalid_files_are_refused(self):
        bad_paths = ["../evil.py", "/etc/passwd.py", "C:\\Windows\\x.py", "a/../../b.py", "run.exe", "noextension",
                     "bad\0name.py", "", "   "]
        for path in bad_paths:
            with self.subTest(path=path), self.assertRaises(ArchitectureError):
                spec_from_dict(self.good(files=[{"path": path, "purpose": "x"}]))

    def test_other_structural_problems(self):
        cases = {
            "duplicate": {"files": [{"path": "a.py", "purpose": "x"}, {"path": "A.py", "purpose": "y"}]},
            "no files": {"files": []},
            "too many files": {"files": [{"path": f"f{i}.py", "purpose": "x"} for i in range(16)]},
            "unknown type": {"app_type": "spaceship"},
            "not python": {"language": "Rust"},
            "dependency url": {"dependencies": ["https://evil.example/pkg.tar.gz"]},
            "dependency option": {"dependencies": ["requests --index-url http://evil"]},
            "dependency not text": {"dependencies": [5]},
            "bad method": {"endpoints": [{"method": "HACK", "path": "/x"}]},
            "path without slash": {"endpoints": [{"method": "GET", "path": "x"}]},
            "huge text": {"summary": "x" * 400},
            "entities wrong type": {"entities": "Expense"},
        }
        for name, override in cases.items():
            with self.subTest(name), self.assertRaises(ArchitectureError):
                spec_from_dict(self.good(**override))
        with self.assertRaises(ArchitectureError):
            spec_from_dict([1, 2])

    def test_the_limit_is_fifteen_files(self):
        spec_from_dict(self.good(files=[{"path": f"f{i}.py", "purpose": "x"} for i in range(15)]))

    def test_plain_package_names_are_accepted(self):
        spec = spec_from_dict(self.good(dependencies=["requests", "python-dateutil", "numpy"]))
        self.assertEqual(spec.dependencies, ["requests", "python-dateutil", "numpy"])


class RuleBasedArchitectTests(unittest.TestCase):
    def test_every_feature_combination_gives_a_valid_deterministic_spec(self):
        features = ["authentication", "database", "web_ui", "api"]
        for mask in range(16):
            chosen = [f for i, f in enumerate(features) if mask >> i & 1]
            brief = TaskBrief("x", chosen)
            first = RuleBasedArchitect().design(brief, PLAN)
            self.assertEqual(first.to_dict(), RuleBasedArchitect().design(brief, PLAN).to_dict())
            self.assertIn("tests/test_core.py", first.file_paths())
            self.assertEqual("app/storage.py" in first.file_paths(), "database" in chosen)
            self.assertEqual("app/api.py" in first.file_paths(), "api" in chosen)
            self.assertEqual(first.app_type, "rest_api" if "api" in chosen else "web_app" if "web_ui" in chosen else "cli_app")
            self.assertEqual(first.entities, [])  # never invents business entities


class LLMArchitectTests(unittest.TestCase):
    def test_accepts_valid_json_even_when_fenced(self):
        provider = ScriptedProvider(["```json\n" + architecture_json() + "\n```"])
        spec = LLMArchitect(provider).design(BRIEF, PLAN)
        self.assertEqual(spec.source, "scripted")
        self.assertTrue(provider.calls[0]["json_mode"])
        self.assertIn("Build an expense tracker.", provider.calls[0]["prompt"])

    def test_retry_tells_the_model_what_was_wrong(self):
        provider = ScriptedProvider(["not json at all", architecture_json()])
        LLMArchitect(provider).design(BRIEF, PLAN)
        self.assertEqual(len(provider.calls), 2)
        self.assertIn("did not return valid JSON", provider.calls[1]["prompt"])

    def test_unsafe_answer_is_never_accepted(self):
        evil = architecture_json(files=[{"path": "../../outside.py", "purpose": "x"}])
        provider = ScriptedProvider([evil])
        with self.assertRaises(ArchitectureError) as caught:
            LLMArchitect(provider, attempts=2).design(BRIEF, PLAN)
        self.assertIn("Unsafe file", str(caught.exception))
        self.assertEqual(len(provider.calls), 2)

    def test_unreachable_model_is_not_retried(self):
        provider = ScriptedProvider([ProviderError("The local model (Ollama) could not be reached.")])
        with self.assertRaises(ArchitectureError):
            LLMArchitect(provider, attempts=3).design(BRIEF, PLAN)
        self.assertEqual(len(provider.calls), 1)

    def test_fallback_uses_rules_and_remembers_why(self):
        fallback = FallbackArchitect(LLMArchitect(ScriptedProvider(["nonsense"])), RuleBasedArchitect())
        spec = fallback.design(BRIEF, PLAN)
        self.assertEqual(spec.source, "rule-based")
        self.assertIn("not acceptable", fallback.fallback_reason)


class ArchitectAgentTests(unittest.TestCase):
    def context(self):
        context = ProjectContext.new("Build an expense tracker.")
        context.brief, context.plan = BRIEF, PLAN
        return context

    def test_contract_result_notes_and_persistence(self):
        agent = ArchitectAgent(RuleBasedArchitect())
        result = agent.run(self.context())
        self.assertEqual(result.status, DONE)
        self.assertEqual(set(result.updates), set())   # it changes no project state except notes
        context = self.context()
        context.notes.update(result.notes)
        with tempfile.TemporaryDirectory() as folder:
            store = RunStore(Path(folder))
            store.save(context)
            loaded = store.load(context.run_id)
        spec = architecture_from_context(loaded)
        self.assertEqual(spec.source, "rule-based")
        self.assertIn(NOTES_KEY, loaded.notes)

    def test_failure_cases(self):
        self.assertEqual(ArchitectAgent(RuleBasedArchitect()).run(ProjectContext.new("x")).status, FAILED)
        broken = ArchitectAgent(LLMArchitect(ScriptedProvider(["nonsense"])))
        result = broken.run(self.context())
        self.assertEqual(result.status, FAILED)
        self.assertIn("No acceptable architecture", result.detail)

    def test_fallback_is_recorded_as_a_failed_attempt(self):
        agent = ArchitectAgent(FallbackArchitect(LLMArchitect(ScriptedProvider(["nonsense"])), RuleBasedArchitect()))
        result = agent.run(self.context())
        self.assertEqual(result.status, DONE)
        self.assertEqual(result.attempts[0].status, FAILED)
        self.assertIn("architect_fallback", result.notes)

    def test_tampered_stored_architecture_is_ignored(self):
        context = self.context()
        context.notes[NOTES_KEY] = architecture_json(files=[{"path": "../x.py", "purpose": "x"}])
        self.assertIsNone(architecture_from_context(context))
        context.notes[NOTES_KEY] = "{not json"
        self.assertIsNone(architecture_from_context(context))


if __name__ == "__main__":
    unittest.main()
