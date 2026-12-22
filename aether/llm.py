"""Language-model providers for the agents that generate (the Architect and the generative Developer).

An agent depends only on `LLMProvider`, so the model can be swapped without changing the agent. The only real provider is
`OllamaProvider`, which talks to an Ollama server on THIS computer and nothing else. Which model it may use, with what
context window, output limit, timeouts and memory, comes from the model registry (aether/model_registry.py) for the
provider's ROLE. Before the first call it checks that the model is downloaded and that enough memory is free, and every
prompt is checked against the context window, so a request that cannot work fails at once with a message that says why
instead of being silently truncated or running out of memory.
"""

import http.client
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from typing import Callable, Iterable

from aether import runcontrol, sysmem
from aether.model_registry import CODE, ModelProfile, configured_profile, get_profile
from aether.ollama_planner import DEFAULT_URL, check_local_url

CHARS_PER_TOKEN = 3.2          # conservative: source code tokenises worse than prose, so this over-estimates tokens
PROMPT_MARGIN_TOKENS = 64      # for the chat template around the messages
MAX_RESPONSE_CHARS = 120_000   # an answer larger than this is cut off and reported


class ProviderError(Exception):
    """The model could not be reached or gave an unusable answer. The message is safe to show to a user."""


class ProviderUnavailable(ProviderError):
    """Ollama could not be reached, or the model is not downloaded. (A subclass only so a caller can tell why; handled as ProviderError.)"""


class ProviderMemoryRefused(ProviderError):
    """The memory guard refused to load the model: too little memory is free. (A subclass only so a caller can tell why.)"""


class ProviderTruncated(ProviderError):
    """The answer hit the output limit, so it is incomplete. Asking for something shorter can fix it. `partial` is what was received (diagnostics only: it is incomplete and must never be applied)."""

    def __init__(self, message: str, partial: str = ""):
        super().__init__(message)
        self.partial = partial


class ProviderCancelled(ProviderError):
    """The person cancelled the run while the model was working. The partial answer is discarded: it is never parsed or applied."""


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def default_ollama_url() -> str:
    return os.environ.get("AETHER_OLLAMA_URL", "").strip() or DEFAULT_URL


class LLMProvider(ABC):
    name = "provider"
    profile: ModelProfile | None = None

    @abstractmethod
    def complete(self, system: str, prompt: str, *, max_tokens: int | None = None, json_mode: bool = False,
                 timeout: float | None = None) -> str:
        """Return the model's text answer, or raise ProviderError. `timeout` (seconds, whole answer) defaults to the profile's."""

    def ready(self) -> tuple[bool, str]:
        """(usable, reason). Must not raise."""
        return True, ""

    def prompt_budget_tokens(self, max_tokens: int | None = None) -> int | None:
        """How many tokens of prompt fit, leaving room for the answer. None if the provider has no fixed window."""
        return None


class OllamaProvider(LLMProvider):
    def __init__(self, model: str | None = None, base_url: str | None = None, role: str = CODE, *,
                 profile: ModelProfile | None = None,
                 post: Callable[[str, dict, float], dict] | None = None,
                 list_models: Callable[[], set[str]] | None = None,
                 free_ram: Callable[[], float | None] | None = None,
                 loaded_models: Callable[[], set[str]] | None = None):
        # `model` may only be a tag registered for `role`; with neither, the configured profile for the role applies.
        self.profile = profile or (get_profile(model, role) if model else configured_profile(role))
        self.role = role
        self.model = self.profile.tag
        self.base_url = check_local_url(base_url or default_ollama_url())
        self.name = f"ollama:{self.model}"
        self._post = post or _StreamingTransport(self.profile.idle_timeout)
        self._list_models = list_models or (lambda: _installed_models(self.base_url))
        self._free_ram = free_ram or sysmem.free_ram_gb
        self._loaded_models = loaded_models or (lambda: _loaded_models(self.base_url))
        self._checked_at = 0.0
        self.metrics = {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "eval_seconds": 0.0, "wall_seconds": 0.0,
                        "first_token_seconds": []}   # one entry per call: request sent -> first answer text

    # -------------------------------------------------------------------------------- checks

    def _output_limit(self, max_tokens: int | None) -> int:
        return max(1, min(max_tokens or self.profile.max_output_tokens, self.profile.max_output_tokens))

    def prompt_budget_tokens(self, max_tokens: int | None = None) -> int:
        return self.profile.num_ctx - self._output_limit(max_tokens) - PROMPT_MARGIN_TOKENS

    def preflight(self) -> None:
        """Raise ProviderError unless Ollama is running, the model is downloaded and enough memory is free."""
        try:
            installed = self._list_models()
        except (OSError, ValueError) as error:
            raise ProviderUnavailable("The local model (Ollama) could not be reached. Is Ollama running?") from error
        if self.model not in installed:
            raise ProviderUnavailable(f"The model {self.model} is not downloaded. Download it with: ollama pull {self.model}")
        # Memory is only checked before the model is loaded: once Ollama holds it, the model's own size is already gone
        # from "free", and refusing it then would stop a model that is running fine.
        if self._is_loaded():
            return
        free = self._free_ram()
        if free is not None and free < self.profile.min_free_ram_gb and not _ram_check_disabled():
            raise ProviderMemoryRefused(
                f"Only {free:.1f} GB of memory is free and {self.model} needs about {self.profile.min_free_ram_gb:g} GB. "
                "Close other programs (browsers, editors) and try again.")

    def _is_loaded(self) -> bool:
        try:
            return self.model in self._loaded_models()
        except (OSError, ValueError):
            return False

    def ready(self) -> tuple[bool, str]:
        try:
            self.preflight()
        except ProviderError as error:
            return False, str(error)
        return True, f"{self.model} is downloaded and enough memory is free."

    # -------------------------------------------------------------------------------- the call

    def complete(self, system: str, prompt: str, *, max_tokens: int | None = None, json_mode: bool = False,
                 timeout: float | None = None) -> str:
        limit = self._output_limit(max_tokens)
        tokens = estimate_tokens(system) + estimate_tokens(prompt)
        budget = self.prompt_budget_tokens(max_tokens)
        if tokens > budget:
            raise ProviderError(f"The prompt (about {tokens} tokens) does not fit the {self.profile.num_ctx}-token context "
                                f"window with room for a {limit}-token answer (limit {budget}).")
        if time.monotonic() - self._checked_at > 30:
            self.preflight()
            self._checked_at = time.monotonic()
        total = timeout or self.profile.total_timeout
        payload = {
            "model": self.model, "stream": True, "keep_alive": self.profile.keep_alive,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "options": {"temperature": 0.2, "num_predict": limit, "num_ctx": self.profile.num_ctx},
        }
        if json_mode:
            payload["format"] = "json"
        started = time.monotonic()
        try:
            data = self._post(f"{self.base_url}/api/chat", payload, total)
            content = data["message"]["content"]
        except TimeoutError as error:
            raise ProviderError(f"The local model did not answer within {total:g} seconds.") from error
        except urllib.error.HTTPError as error:
            raise ProviderError(f"Ollama refused the request (HTTP {error.code}). Is {self.model} downloaded?") from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise ProviderError(f"The local model did not answer within {total:g} seconds.") from error
            raise ProviderUnavailable("The local model (Ollama) could not be reached.") from error
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ProviderError("The local model returned an answer AETHER could not read.") from error
        if not isinstance(content, str):
            raise ProviderError("The local model returned an answer AETHER could not read.")
        self._record(data, time.monotonic() - started)
        if data.get("done_reason") == "length":
            raise ProviderTruncated(f"The answer was cut off at {limit} tokens.", partial=content[:MAX_RESPONSE_CHARS])
        return content[:MAX_RESPONSE_CHARS]

    def _record(self, data: dict, wall: float) -> None:
        m = self.metrics
        m["calls"] += 1
        m["prompt_tokens"] += int(data.get("prompt_eval_count") or 0)
        m["output_tokens"] += int(data.get("eval_count") or 0)
        m["eval_seconds"] += float(data.get("eval_duration") or 0) / 1e9
        m["wall_seconds"] += wall
        if data.get("_first_token_seconds") is not None:
            m["first_token_seconds"].append(float(data["_first_token_seconds"]))

    def tokens_per_second(self) -> float | None:
        seconds = self.metrics["eval_seconds"]
        return round(self.metrics["output_tokens"] / seconds, 1) if seconds > 0 else None


class ScriptedProvider(LLMProvider):
    """Returns prepared answers in order (the last one repeats). Records every call. For tests only."""

    name = "scripted"

    def __init__(self, answers: Iterable[str | Exception]):
        self.answers = list(answers)
        self.calls: list[dict] = []

    def complete(self, system: str, prompt: str, *, max_tokens: int | None = None, json_mode: bool = False,
                 timeout: float | None = None) -> str:
        self.calls.append({"system": system, "prompt": prompt, "json_mode": json_mode})
        answer = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _ram_check_disabled() -> bool:
    return os.environ.get("AETHER_SKIP_RAM_CHECK", "").strip().lower() in ("1", "true", "yes")


def _installed_models(base_url: str, timeout: float = 3) -> set[str]:
    with urllib.request.urlopen(urllib.request.Request(f"{base_url}/api/tags"), timeout=timeout) as response:
        return {m.get("name") for m in json.loads(response.read()).get("models", []) if isinstance(m, dict)}


def _loaded_models(base_url: str, timeout: float = 3) -> set[str]:
    """The models Ollama currently holds in memory (GET /api/ps)."""
    with urllib.request.urlopen(urllib.request.Request(f"{base_url}/api/ps"), timeout=timeout) as response:
        return {m.get("name") for m in json.loads(response.read()).get("models", []) if isinstance(m, dict)}


def _abort(response, expired: threading.Event) -> None:
    """Called by the watchdog at the deadline: mark the call expired and cut the connection so a blocked read returns."""
    expired.set()
    try:
        response.fp.raw._sock.shutdown(socket.SHUT_RDWR)   # shutdown (not close) is what interrupts a blocked recv from another thread
    except (AttributeError, OSError):
        try:
            response.close()
        except OSError:
            pass


def _abort_connection(sock, flag: threading.Event) -> None:
    """Cut the connection from another thread (a deadline or a cancellation): mark why, then shut the socket down, which wakes a blocked read at once.
    The local model server notices the client has gone and stops generating."""
    flag.set()
    try:
        sock.shutdown(socket.SHUT_RDWR)   # the socket object is captured at connect time: http.client forgets `conn.sock` once a close-delimited reply starts
    except OSError:
        pass


class _StreamingTransport:
    """POST to /api/chat and read the streamed answer. `idle` is how long silence is tolerated (a slow CPU is silent while
    it reads the prompt); the per-call `total` caps the whole answer. Returns the same dict a non-streamed call would.

    Cancellation: if the run executing this call has a cancel flag (aether.runcontrol), a watcher thread shuts the connection down the moment it is set,
    including while the model is still reading the prompt and has sent nothing. That is a real cancel of the request (the server sees the client leave),
    not just ignoring the answer."""

    def __init__(self, idle: float):
        self.idle = idle

    def __call__(self, url: str, payload: dict, total: float) -> dict:
        cancel = runcontrol.CURRENT.get()
        if cancel is not None and cancel.is_set():
            raise ProviderCancelled("The run was cancelled before the model was asked.")
        parts = urllib.parse.urlsplit(url)
        body = json.dumps(payload).encode("utf-8")
        started = time.monotonic()
        deadline = started + total
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=min(self.idle, total))
        expired, cancelled, finished = threading.Event(), threading.Event(), threading.Event()
        watchdog = None
        try:
            try:
                conn.connect()
            except OSError as error:
                raise urllib.error.URLError(error) from error
            sock = conn.sock
            watchdog = threading.Timer(max(0.0, deadline - time.monotonic()), _abort_connection, args=(sock, expired))
            watchdog.daemon = True
            watchdog.start()   # the socket timeout restarts on every byte, so a stream that dribbles bytes would never time out: this enforces `total`
            if cancel is not None:
                def watch() -> None:
                    while not finished.is_set():
                        if cancel.wait(0.1):
                            if not finished.is_set():
                                _abort_connection(sock, cancelled)
                            return
                threading.Thread(target=watch, daemon=True, name="aether-cancel-watch").start()
            try:
                conn.request("POST", parts.path or "/", body, {"Content-Type": "application/json"})
                response = conn.getresponse()
                if response.status >= 400:
                    raise urllib.error.HTTPError(url, response.status, response.reason, response.headers, None)
                return self._read(response, started, deadline, expired, cancelled)
            except urllib.error.HTTPError:
                raise
            except (OSError, ValueError, http.client.HTTPException) as error:
                if cancelled.is_set():
                    raise ProviderCancelled("The run was cancelled while the model was answering; the unfinished answer was discarded.") from None
                if expired.is_set():
                    raise TimeoutError("total time exceeded") from None
                if isinstance(error, TimeoutError):
                    raise urllib.error.URLError(error) from error   # the idle timeout: reported as "did not answer within"
                if isinstance(error, http.client.HTTPException):
                    raise ValueError("the model server sent a reply AETHER could not read") from error
                raise
        finally:
            finished.set()
            if watchdog is not None:
                watchdog.cancel()
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _read(response, started: float, deadline: float, expired, cancelled=None) -> dict:
        first = None
        parts: list[str] = []
        final: dict = {}
        for raw in response:
            if cancelled is not None and cancelled.is_set():
                raise ProviderCancelled("The run was cancelled while the model was answering; the unfinished answer was discarded.")
            if time.monotonic() > deadline or expired.is_set():
                raise TimeoutError("total time exceeded")
            if not raw.strip():
                continue
            chunk = json.loads(raw)
            if "error" in chunk:
                raise ValueError("the model server reported an error")
            piece = (chunk.get("message") or {}).get("content", "")
            if piece and first is None:
                first = time.monotonic() - started
            parts.append(piece)
            if chunk.get("done"):
                final = chunk
                break
        if not final:
            raise ValueError("the answer ended before it was complete")
        return {**final, "message": {"role": "assistant", "content": "".join(parts)}, "_first_token_seconds": first}
