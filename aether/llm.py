"""Language-model providers for the agents that generate (the Architect and the generative Developer).

An agent depends only on `LLMProvider`, so the model can be swapped without changing the agent. The only real
provider is `OllamaProvider`, which talks to an Ollama server on THIS computer and nothing else (same rules as
OllamaPlanner: localhost only, approved models only). `ScriptedProvider` returns prepared answers; it is for tests.
"""

import json
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from typing import Callable, Iterable

from aether.ollama_planner import DEFAULT_MODEL, DEFAULT_URL, check_local_model, check_local_url

MAX_PROMPT_CHARS = 24_000      # a prompt larger than this is a bug in the caller, not something to send
MAX_RESPONSE_CHARS = 120_000   # an answer larger than this is cut off and reported


class ProviderError(Exception):
    """The model could not be reached or gave an unusable answer. The message is safe to show to a user."""


class LLMProvider(ABC):
    name = "provider"

    @abstractmethod
    def complete(self, system: str, prompt: str, *, max_tokens: int = 2000, json_mode: bool = False,
                 timeout: float = 120) -> str:
        """Return the model's text answer, or raise ProviderError."""

    def ready(self) -> tuple[bool, str]:
        """(usable, reason). Must not raise."""
        return True, ""


class OllamaProvider(LLMProvider):
    def __init__(self, model: str = DEFAULT_MODEL, base_url: str = DEFAULT_URL,
                 post: Callable[[str, dict, float], dict] | None = None):
        self.model = check_local_model(model)
        self.base_url = check_local_url(base_url)
        self.name = f"ollama:{self.model}"
        self._post = post or _post_json

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2000, json_mode: bool = False,
                 timeout: float = 120) -> str:
        if len(system) + len(prompt) > MAX_PROMPT_CHARS:
            raise ProviderError("The prompt is too large to send to the model.")
        payload = {
            "model": self.model, "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "options": {"temperature": 0.2, "num_predict": max_tokens},
        }
        if json_mode:
            payload["format"] = "json"
        try:
            data = self._post(f"{self.base_url}/api/chat", payload, timeout)
            content = data["message"]["content"]
        except TimeoutError as error:
            raise ProviderError(f"The local model did not answer within {timeout:g} seconds.") from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise ProviderError(f"The local model did not answer within {timeout:g} seconds.") from error
            raise ProviderError("The local model (Ollama) could not be reached.") from error
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ProviderError("The local model returned an answer AETHER could not read.") from error
        if not isinstance(content, str):
            raise ProviderError("The local model returned an answer AETHER could not read.")
        return content[:MAX_RESPONSE_CHARS]

    def ready(self) -> tuple[bool, str]:
        from aether.ollama_planner import ollama_status
        try:
            return ollama_status(self.model, self.base_url)
        except Exception as error:  # status must never raise
            return False, str(error) or type(error).__name__


class ScriptedProvider(LLMProvider):
    """Returns prepared answers in order (the last one repeats). Records every call. For tests only."""

    name = "scripted"

    def __init__(self, answers: Iterable[str | Exception]):
        self.answers = list(answers)
        self.calls: list[dict] = []

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2000, json_mode: bool = False,
                 timeout: float = 120) -> str:
        self.calls.append({"system": system, "prompt": prompt, "json_mode": json_mode})
        answer = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _post_json(url: str, payload: dict, timeout: float) -> dict:
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())
