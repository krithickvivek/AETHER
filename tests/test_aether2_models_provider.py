"""AETHER 2.0 Mission 2: the per-role model registry, memory probe, hardened provider, and context-aware prompts.
No test here contacts Ollama or reads real memory: the provider's network, model list and memory reader are injected."""

import http.server
import io
import json
import sys
import threading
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
    kwargs.setdefault("loaded_models", set)   # hermetic: never ask the real Ollama which models it currently holds (a resident model skips the memory check)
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
    """The transport's behaviour on the wire. Mission 2.9.2 moved it from urllib to http.client (so a run can be cancelled while the model is silent), so these now
    talk to a real local socket server instead of patching urlopen; the assertions are the ones that were here before."""

    @staticmethod
    def read_request(conn):
        """Read the whole request (headers and body), as a real server does; closing with the body unread would make Windows reset the connection."""
        data = b""
        while b"\r\n\r\n" not in data:
            data += conn.recv(65536)
        head, _, body = data.partition(b"\r\n\r\n")
        length = next((int(l.split(b":")[1]) for l in head.split(b"\r\n") if l.lower().startswith(b"content-length")), 0)
        while len(body) < length:
            body += conn.recv(65536)

    def serve(self, lines, hold=0.0, pause=0.0):
        """A one-shot server that answers with these ndjson lines (a pause between them if asked), then keeps the connection open for `hold` seconds."""
        import socket
        import threading
        import time
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.addCleanup(sock.close)

        def answer():
            try:
                conn, _ = sock.accept()
                self.read_request(conn)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n\r\n")
                for line in lines:
                    conn.sendall(json.dumps(line).encode() + b"\n")
                    time.sleep(pause)
                time.sleep(hold)
                conn.close()
            except OSError:
                pass
        threading.Thread(target=answer, daemon=True).start()
        return f"http://127.0.0.1:{sock.getsockname()[1]}/api/chat"

    def test_chunks_are_joined_and_stats_kept(self):
        chunks = [{"message": {"content": "he"}, "done": False}, {"message": {"content": "llo"}, "done": False},
                  {"message": {"content": ""}, "done": True, "done_reason": "stop", "eval_count": 3}]
        result = _StreamingTransport(30)(self.serve(chunks), {"model": "m"}, 60)
        self.assertEqual(result["message"]["content"], "hello")
        self.assertEqual((result["done_reason"], result["eval_count"]), ("stop", 3))

    def test_incomplete_stream_server_error_and_total_deadline(self):
        with self.assertRaises(ValueError):   # the stream ended without a final "done" line
            _StreamingTransport(30)(self.serve([{"message": {"content": "he"}, "done": False}]), {}, 60)
        with self.assertRaises(ValueError):   # the server reported an error in the stream
            _StreamingTransport(30)(self.serve([{"error": "model not found"}]), {}, 60)
        slow = [{"message": {"content": "a"}, "done": False}] * 6   # a stream that keeps going past the total deadline
        with self.assertRaises(TimeoutError):
            _StreamingTransport(30)(self.serve(slow, pause=0.4), {}, 1)

    def test_an_http_error_status_is_an_http_error(self):
        import socket
        import threading
        import urllib.error
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.addCleanup(sock.close)

        def answer():
            conn, _ = sock.accept()
            self.read_request(conn)
            conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            conn.close()
        threading.Thread(target=answer, daemon=True).start()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            _StreamingTransport(30)(f"http://127.0.0.1:{sock.getsockname()[1]}/api/chat", {}, 10)
        self.assertEqual(caught.exception.code, 404)


class FakeOllama(http.server.BaseHTTPRequestHandler):
    """A real HTTP server speaking the three Ollama endpoints AETHER uses, on a free local port."""

    installed = ["llama3.2:1b"]
    loaded = []
    seen = []

    def log_message(self, *args):
        pass

    def _send(self, body: bytes, content_type="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        key = "models"
        names = self.installed if self.path == "/api/tags" else self.loaded
        self._send(json.dumps({key: [{"name": n} for n in names]}).encode())

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append(payload)
        chunks = [{"message": {"role": "assistant", "content": part}, "done": False} for part in ("def ", "f():", " pass")]
        chunks.append({"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
                       "eval_count": 6, "eval_duration": 500_000_000, "prompt_eval_count": 20})
        body = b"".join(json.dumps(c).encode() + b"\n" for c in chunks)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RealSocketTests(unittest.TestCase):
    """The unmocked provider code path: real URL checks, real streaming, real preflight, against a local fake server."""

    def setUp(self):
        FakeOllama.installed, FakeOllama.loaded, FakeOllama.seen = ["llama3.2:1b"], [], []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def test_streamed_answer_metrics_and_request_over_a_real_socket(self):
        p = OllamaProvider(base_url=self.url, free_ram=lambda: 8.0)
        self.assertEqual(p.complete("system", "write f", max_tokens=300), "def f(): pass")
        sent = FakeOllama.seen[0]
        self.assertEqual((sent["model"], sent["stream"], sent["options"]["num_ctx"], sent["options"]["num_predict"]),
                         ("llama3.2:1b", True, 4096, 300))
        self.assertEqual(p.tokens_per_second(), 12.0)
        self.assertEqual(p.metrics["prompt_tokens"], 20)

    def test_missing_model_is_found_by_the_real_tags_call_and_nothing_is_sent_to_chat(self):
        p = OllamaProvider("qwen2.5-coder:3b", base_url=self.url, free_ram=lambda: 8.0)
        ready, reason = p.ready()
        self.assertFalse(ready)
        self.assertIn("ollama pull qwen2.5-coder:3b", reason)
        with self.assertRaises(ProviderError):
            p.complete("s", "p")
        self.assertEqual(FakeOllama.seen, [])

    def test_a_loaded_model_passes_even_when_free_memory_looks_low(self):
        FakeOllama.installed = ["qwen2.5-coder:3b"]
        p = OllamaProvider("qwen2.5-coder:3b", base_url=self.url, free_ram=lambda: 0.5)
        self.assertFalse(p.ready()[0])                        # not loaded: refused for lack of memory
        FakeOllama.loaded = ["qwen2.5-coder:3b"]
        self.assertTrue(p.ready()[0])                         # loaded: the model's own size is not held against it

    def test_the_generator_runs_end_to_end_over_the_real_provider(self):
        provider = OllamaProvider(base_url=self.url, free_ram=lambda: 8.0)
        architecture = {"app_type": "library", "summary": "A tiny library.", "language": "Python", "stack": ["Python"],
                        "modules": ["lib"], "entities": [], "endpoints": [], "dependencies": [], "decisions": [],
                        "files": [{"path": "README.md", "purpose": "Docs"}, {"path": "lib.py", "purpose": "Code"}]}
        FakeOllama.do_POST_original = FakeOllama.do_POST
        try:
            spec = spec_from_dict(architecture, "test")
            report = GenerativeDeveloper(provider).generate(BRIEF, spec)
        finally:
            del FakeOllama.do_POST_original
        self.assertEqual(sorted(report.files), ["README.md", "lib.py"])
        self.assertEqual(report.files["lib.py"].strip(), "def f(): pass")
        self.assertEqual(len(FakeOllama.seen), 2)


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
