"""AETHER 2.0 Mission 2: the per-role model registry, memory probe, hardened provider, and context-aware prompts.
No test here contacts Ollama or reads real memory: the provider's network, model list and memory reader are injected."""

import io
import json
import sys
import unittest
import urllib.error
from unittest import mock

from aether import sysmem
from aether.architect import spec_from_dict
from aether.codegen import GenerationError, GenerativeDeveloper, _file_prompt, signatures
from aether.llm import (
    OllamaProvider, ProviderError, ProviderTruncated, ScriptedProvider, _StreamingTransport, estimate_tokens,
)
from aether.model_registry import (
    APPROVED, BASELINE, CANDIDATE, CODE, PLANNER, UnknownModel, configured_profile, default_profile, get_profile, profiles,
)
from aether.models import TaskBrief
from aether.ollama_planner import OllamaPlanner, check_local_model
from aether2_support import EXPENSE_FILES, FakeModel, architecture_json

BRIEF = TaskBrief("Build an expense tracker.", [])
SPEC = spec_from_dict(json.loads(architecture_json()), "test")


class RegistryTests(unittest.TestCase):
    def test_roles_are_separate_and_there_is_no_shared_list(self):
        self.assertEqual([p.tag for p in profiles(PLANNER)], ["llama3.2:1b"])
        self.assertEqual([p.tag for p in profiles(CODE)], ["llama3.2:1b", "qwen2.5-coder:3b"])
        with self.assertRaises(UnknownModel):
            get_profile("qwen2.5-coder:3b", PLANNER)       # a code candidate is not a planner
        with self.assertRaises(ValueError):
            check_local_model("qwen2.5-coder:3b")           # the planner refuses it
        with self.assertRaises(UnknownModel):
            profiles("reviewer")

    def test_baseline_is_the_default_and_a_candidate_never_is(self):
        self.assertEqual(default_profile(CODE).tag, "llama3.2:1b")
        self.assertEqual(default_profile(CODE).status, BASELINE)
        self.assertEqual(get_profile("qwen2.5-coder:3b", CODE).status, CANDIDATE)
        self.assertFalse(get_profile("qwen2.5-coder:3b", CODE).is_default_eligible)
        self.assertTrue(all(p.status != APPROVED for p in profiles(CODE)))   # nothing is approved yet

    def test_qwen_7b_is_not_registered_and_arbitrary_tags_are_refused(self):
        for tag in ("qwen2.5-coder:7b", "gpt-4", "llama3.2:3b", "../x", ""):
            with self.subTest(tag=tag), self.assertRaises(UnknownModel):
                get_profile(tag, CODE)

    def test_licenses_are_recorded(self):
        for profile in profiles(CODE) + profiles(PLANNER):
            self.assertTrue(profile.license_name and profile.license_note)
        self.assertEqual(get_profile("qwen2.5-coder:3b", CODE).license_name, "Qwen Research License")

    def test_environment_selects_a_registered_model_and_bounds_every_limit(self):
        chosen = configured_profile(CODE, {"AETHER_CODE_MODEL": "qwen2.5-coder:3b", "AETHER_CODE_NUM_CTX": "4096",
                                           "AETHER_CODE_TIMEOUT": "900"})
        self.assertEqual((chosen.tag, chosen.num_ctx, chosen.total_timeout), ("qwen2.5-coder:3b", 4096, 900))
        self.assertEqual(configured_profile(CODE, {}).tag, "llama3.2:1b")
        for bad in ({"AETHER_CODE_MODEL": "qwen2.5-coder:7b"}, {"AETHER_CODE_NUM_CTX": "999999"},
                    {"AETHER_CODE_NUM_CTX": "tiny"}, {"AETHER_CODE_TIMEOUT": "0"}, {"AETHER_CODE_MAX_OUTPUT": "-5"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                configured_profile(CODE, bad)


class MemoryProbeTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows API")
    def test_windows_reports_plausible_memory_without_third_party_packages(self):
        available, total = sysmem.memory_gb()
        self.assertGreater(total, 1)
        self.assertTrue(0 < available <= total)
        self.assertNotIn("psutil", sys.modules)

    def test_unreadable_memory_is_none_not_a_number(self):
        with mock.patch.object(sysmem.sys, "platform", "plan9"), mock.patch.object(sysmem.os.path, "exists", return_value=False):
            self.assertIsNone(sysmem.memory_gb())
            self.assertIsNone(sysmem.free_ram_gb())


def provider(post=None, installed=None, free=8.0, model=None, **kwargs):
    return OllamaProvider(model, base_url="http://127.0.0.1:11434", post=post or (lambda u, p, t: {"message": {"content": "ok"}}),
                          list_models=lambda: {"llama3.2:1b", "qwen2.5-coder:3b"} if installed is None else installed,
                          free_ram=lambda: free, **kwargs)


class ProviderTests(unittest.TestCase):
    def test_only_local_servers_and_registered_models(self):
        for url in ("http://example.com:11434", "https://127.0.0.1:11434"):
            with self.assertRaises(ValueError):
                OllamaProvider(base_url=url)
        with self.assertRaises(UnknownModel):
            OllamaProvider("some-cloud-model")
        with self.assertRaises(UnknownModel):
            OllamaProvider("qwen2.5-coder:3b", role=PLANNER)

    def test_request_carries_the_profile_context_output_limit_and_streams(self):
        seen = {}

        def post(url, payload, timeout):
            seen.update(url=url, payload=payload, timeout=timeout)
            return {"message": {"content": "hello"}, "eval_count": 40, "prompt_eval_count": 100, "eval_duration": 2_000_000_000}

        p = provider(post, model="qwen2.5-coder:3b")
        self.assertEqual(p.complete("sys", "user", json_mode=True, max_tokens=500), "hello")
        options = seen["payload"]["options"]
        self.assertEqual((options["num_ctx"], options["num_predict"]), (8192, 500))
        self.assertTrue(seen["payload"]["stream"])
        self.assertEqual(seen["payload"]["format"], "json")
        self.assertEqual(seen["timeout"], 600)                       # the profile's total timeout
        p.complete("sys", "user", timeout=7)
        self.assertEqual(seen["timeout"], 7)                         # an explicit one wins
        p.complete("sys", "user", max_tokens=999_999)
        self.assertEqual(seen["payload"]["options"]["num_predict"], 2000)   # clamped to the profile
        self.assertEqual(p.tokens_per_second(), 20.0)
        self.assertEqual(p.metrics["calls"], 3)

    def test_prompt_that_cannot_fit_is_refused_before_anything_is_sent(self):
        def post(url, payload, timeout):
            raise AssertionError("must not be sent")
        p = provider(post)   # llama3.2:1b code profile: 4096-token window
        with self.assertRaises(ProviderError) as caught:
            p.complete("s", "x" * 20_000)
        self.assertIn("context", str(caught.exception))
        self.assertLess(p.prompt_budget_tokens(), 4096)
        self.assertEqual(provider().complete("s", "x" * 100), "ok")   # a small prompt is sent normally

    def test_missing_model_says_how_to_get_it(self):
        p = provider(installed={"llama3.2:1b"}, model="qwen2.5-coder:3b")
        with self.assertRaises(ProviderError) as caught:
            p.complete("s", "p")
        self.assertIn("ollama pull qwen2.5-coder:3b", str(caught.exception))
        self.assertEqual(p.ready()[0], False)

    def test_not_enough_free_memory_is_refused_unless_explicitly_disabled(self):
        p = provider(free=1.2, model="qwen2.5-coder:3b")
        with self.assertRaises(ProviderError) as caught:
            p.complete("s", "p")
        self.assertIn("1.2 GB", str(caught.exception))
        self.assertIn("3.5", str(caught.exception))
        with mock.patch.dict("os.environ", {"AETHER_SKIP_RAM_CHECK": "1"}):
            self.assertEqual(provider(free=1.2, model="qwen2.5-coder:3b").complete("s", "p"), "ok")
        self.assertEqual(provider(free=None, model="qwen2.5-coder:3b").complete("s", "p"), "ok")   # unknown: cannot check

    def test_memory_is_not_rechecked_once_ollama_holds_the_model(self):
        """After loading, the model's own size has left 'free'; refusing it then would stop a model that runs fine."""
        loaded = {"on": False}
        p = OllamaProvider("qwen2.5-coder:3b", role=CODE, post=lambda u, pl, t: {"message": {"content": "ok"}},
                           list_models=lambda: {"qwen2.5-coder:3b"}, free_ram=lambda: 1.0,
                           loaded_models=lambda: {"qwen2.5-coder:3b"} if loaded["on"] else set())
        with self.assertRaises(ProviderError):
            p.preflight()                       # not loaded and only 1.0 GB free: refused
        loaded["on"] = True
        p.preflight()                           # loaded: no memory check
        self.assertEqual(p.ready()[0], True)

    def test_unreachable_ollama_at_preflight(self):
        def boom():
            raise urllib.error.URLError("refused")
        p = OllamaProvider(post=lambda u, pl, t: {}, list_models=boom, free_ram=lambda: 8.0)
        with self.assertRaises(ProviderError) as caught:
            p.complete("s", "p")
        self.assertIn("Is Ollama running", str(caught.exception))

    def test_every_transport_failure_is_a_clean_provider_error(self):
        failures = [TimeoutError("slow"), urllib.error.URLError("refused"), urllib.error.URLError(TimeoutError()),
                    urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(b"")), ConnectionResetError("reset"), ValueError("bad")]
        for failure in failures:
            def post(url, payload, timeout, failure=failure):
                raise failure
            with self.subTest(failure=repr(failure)), self.assertRaises(ProviderError) as caught:
                provider(post).complete("s", "p")
            self.assertNotIn("Traceback", str(caught.exception))
        for bad in ({}, {"message": {}}, {"message": {"content": 5}}, None):
            with self.subTest(bad=bad), self.assertRaises(ProviderError):
                provider(lambda u, pl, t, bad=bad: bad).complete("s", "p")

    def test_a_cut_off_answer_is_reported_as_truncated(self):
        p = provider(lambda u, pl, t: {"message": {"content": "def f("}, "done_reason": "length"})
        with self.assertRaises(ProviderTruncated):
            p.complete("s", "p")


class StreamingTransportTests(unittest.TestCase):
    def fake(self, lines):
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return mock.patch("urllib.request.urlopen", return_value=Response(b"".join(json.dumps(l).encode() + b"\n" for l in lines)))

    def test_chunks_are_joined_and_stats_kept(self):
        chunks = [{"message": {"content": "he"}, "done": False}, {"message": {"content": "llo"}, "done": False},
                  {"message": {"content": ""}, "done": True, "done_reason": "stop", "eval_count": 3}]
        with self.fake(chunks):
            result = _StreamingTransport(30)("http://127.0.0.1:11434/api/chat", {"model": "m"}, 60)
        self.assertEqual(result["message"]["content"], "hello")
        self.assertEqual((result["done_reason"], result["eval_count"]), ("stop", 3))

    def test_incomplete_stream_server_error_and_total_deadline(self):
        with self.fake([{"message": {"content": "he"}, "done": False}]), self.assertRaises(ValueError):
            _StreamingTransport(30)("http://x", {}, 60)
        with self.fake([{"error": "model not found"}]), self.assertRaises(ValueError):
            _StreamingTransport(30)("http://x", {}, 60)
        with self.fake([{"message": {"content": "a"}, "done": False}, {"message": {"content": ""}, "done": True}]), \
                mock.patch("aether.llm.time.monotonic", side_effect=[0, 100, 100, 100]), self.assertRaises(TimeoutError):
            _StreamingTransport(30)("http://x", {}, 10)


class PromptContextTests(unittest.TestCase):
    def test_signatures_give_the_outline_not_the_body(self):
        outline = signatures(EXPENSE_FILES["app/core.py"])
        self.assertIn("class ExpenseTracker:", outline)
        self.assertIn("def add(self, description, amount)", outline)
        self.assertNotIn("append", outline)
        self.assertEqual(signatures("def broken(:"), "")
        self.assertIn("LIMIT = ...", signatures("LIMIT = 3\n"))

    def test_a_test_file_gets_its_module_in_full_and_other_files_as_outlines(self):
        written = {"app/core.py": EXPENSE_FILES["app/core.py"], "main.py": EXPENSE_FILES["main.py"]}
        prompt = _file_prompt(BRIEF, SPEC, "tests/test_core.py", written, "")
        self.assertIn("--- app/core.py (full) ---", prompt)
        self.assertIn("self.items.append", prompt)
        self.assertIn("--- main.py (outline) ---", prompt)
        self.assertNotIn("tracker.add('coffee', 3)", prompt)   # main.py's body is not sent

    def test_prompt_shrinks_to_fit_and_refuses_when_the_task_itself_cannot(self):
        written = {"app/core.py": EXPENSE_FILES["app/core.py"] + "# filler\n" * 400, "main.py": EXPENSE_FILES["main.py"]}
        big = _file_prompt(BRIEF, SPEC, "tests/test_core.py", written, "")
        tight = _file_prompt(BRIEF, SPEC, "tests/test_core.py", written, "", budget_tokens=estimate_tokens(big) // 2)
        self.assertLess(len(tight), len(big))
        self.assertIn("Write the file 'tests/test_core.py'", tight)       # the task is never cut
        with self.assertRaises(GenerationError):
            _file_prompt(BRIEF, SPEC, "tests/test_core.py", written, "", budget_tokens=50)

    def test_generation_prompts_respect_the_providers_context_budget(self):
        class Windowed(FakeModel):
            def prompt_budget_tokens(self, max_tokens=None):
                return 1500
        model = Windowed()
        GenerativeDeveloper(model).generate(BRIEF, SPEC)
        self.assertTrue(all(estimate_tokens(prompt) <= 1500 for prompt in model.calls if "Write the file" in prompt))

    def test_a_truncated_file_answer_is_retried_with_a_shorter_request_and_progress_is_reported(self):
        events, state = [], {"first": True}

        class Cutting(FakeModel):
            def complete(self, system, prompt, **kw):
                if "Write the file 'app/core.py'" in prompt and state["first"]:
                    state["first"] = False
                    raise ProviderTruncated("cut off")
                return super().complete(system, prompt, **kw)
        model = Cutting()
        report = GenerativeDeveloper(model, on_progress=events.append).generate(BRIEF, SPEC)
        self.assertIn("app/core.py", report.files)
        self.assertEqual(report.attempts[0][0], "app/core.py")
        stages = [e["stage"] for e in events]
        self.assertEqual(stages.count("file"), len(EXPENSE_FILES))
        self.assertIn("retry", stages)
        self.assertEqual(stages[-1], "checking")
        self.assertEqual(events[0]["total"], len(EXPENSE_FILES))

    def test_a_failing_progress_callback_cannot_break_generation(self):
        def broken(event):
            raise RuntimeError("ui exploded")
        self.assertEqual(len(GenerativeDeveloper(FakeModel(), on_progress=broken).generate(BRIEF, SPEC).files), len(EXPENSE_FILES))


class PlannerStillWorksTests(unittest.TestCase):
    def test_planner_keeps_its_registered_model_and_small_context(self):
        planner = OllamaPlanner()
        self.assertEqual(planner.model, "llama3.2:1b")
        with self.assertRaises(ValueError):
            OllamaPlanner(model="qwen2.5-coder:3b")


if __name__ == "__main__":
    unittest.main()
