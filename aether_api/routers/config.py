import threading
import time
from typing import Callable

from fastapi import APIRouter, Depends, Request

from aether import sysmem
from aether.config import planner_setting
from aether.llm import OllamaProvider, default_ollama_url, _installed_models
from aether.model_registry import CODE, REGISTRY, ROLES, configured_profile, default_profile
from aether.ollama_planner import DEFAULT_MODEL, check_local_url, ollama_status
from aether_api import schemas
from aether_api.deps import get_repository
from aether_api.presenters import (
    EXAMPLES, PLANNER_LABELS, REQUIREMENT_MAX_CHARS, RUNS_FOLDER_MESSAGE, display_path, scrub,
)
from aether_api.repository import RunRepository
from aether_api.routers import ERRORS
from aether_ui import history

router = APIRouter(tags=["config"])


class StatusCache:
    """Remembers the Ollama check for a few seconds, as the Streamlit app does (a check can take 2 seconds)."""

    def __init__(self, ttl: float = 15.0, clock: Callable[[], float] = time.monotonic):
        self.ttl, self.clock = ttl, clock
        self._lock = threading.Lock()
        self._value: tuple[bool, str] | None = None
        self._at = 0.0

    def get(self, load: Callable[[], tuple[bool, str]]) -> tuple[bool, str]:
        with self._lock:
            if self._value is None or self.clock() - self._at >= self.ttl:
                self._value, self._at = load(), self.clock()
            return self._value


@router.get("/config", response_model=schemas.ConfigResponse, responses=ERRORS, operation_id="getConfig")
def get_config(request: Request, repository: RunRepository = Depends(get_repository)) -> schemas.ConfigResponse:
    """Planner choices, limits, examples and where data is kept (short ~/ paths only)."""
    warnings = []
    try:
        default = planner_setting()
    except ValueError as error:
        default = "rule"
        warnings.append(schemas.ConfigWarning(code="invalid_planner_setting",
                                              message=f"{scrub(str(error))} The rule-based planner is used."))
    folder = repository.runs_folder()
    if not folder.valid:
        warnings.append(schemas.ConfigWarning(code="runs_folder_invalid", message=RUNS_FOLDER_MESSAGE))
    return schemas.ConfigResponse(
        planners=[schemas.PlannerOption(key=key, label=label) for key, label in PLANNER_LABELS.items()],
        default_planner=default, model=DEFAULT_MODEL,
        limits=schemas.Limits(requirement_max_chars=REQUIREMENT_MAX_CHARS, history_max_entries=history.MAX_ENTRIES),
        examples=[schemas.ExampleRequirement(label=label, text=text) for label, text in EXAMPLES],
        locations=schemas.Locations(runs=display_path(folder.root) if folder.valid else None,
                                   history=display_path(history.history_path()), runs_folder_valid=folder.valid),
        warnings=warnings, writes_enabled=not request.app.state.settings.read_only)


def build_models_status(provider=None) -> schemas.ModelsResponse:
    """What the registry allows for each role, which of those models are downloaded, and whether the code model is
    usable right now. Only ever contacts this computer; reading it downloads and runs nothing."""
    installed: set[str] | None
    try:
        installed = _installed_models(check_local_url(default_ollama_url()))
    except (OSError, ValueError):
        installed = None
    in_use, config_error = {}, None
    for role in ROLES:
        try:
            in_use[role] = configured_profile(role).tag
        except ValueError as error:
            in_use[role], config_error = default_profile(role).tag, scrub(str(error))
    models = [schemas.ModelInfo(
        role=p.role, tag=p.tag, status=p.status, is_default=p.tag == default_profile(p.role).tag, in_use=p.tag == in_use[p.role],
        num_ctx=p.num_ctx, max_output_tokens=p.max_output_tokens, min_free_ram_gb=p.min_free_ram_gb, download_gb=p.download_gb,
        license_name=p.license_name, license_note=p.license_note, installed=None if installed is None else p.tag in installed)
        for p in REGISTRY]
    free = sysmem.free_ram_gb()
    try:
        ready, message = (provider or OllamaProvider(role=CODE)).ready()
    except ValueError as error:
        ready, message = False, scrub(str(error)) or "The code model is not configured correctly."
    return schemas.ModelsResponse(ollama_reachable=installed is not None, free_ram_gb=None if free is None else round(free, 2),
                                  models=models, code_ready=ready, code_message=scrub(message) or "", config_error=config_error)


@router.get("/models", response_model=schemas.ModelsResponse, responses=ERRORS, operation_id="getModels")
def get_models(request: Request) -> schemas.ModelsResponse:
    """The registered models per role (planner, code), whether each is downloaded, free memory, and whether code
    generation can run now. Kept for a few seconds."""
    return request.app.state.models_cache.get(lambda: build_models_status(getattr(request.app.state, "code_provider", None)))


@router.get("/planners/ollama/status", response_model=schemas.OllamaStatusResponse, responses=ERRORS,
            operation_id="getOllamaStatus")
def get_ollama_status(request: Request) -> schemas.OllamaStatusResponse:
    """Is the local Ollama server running with the approved model? Only ever contacts this computer."""
    ready, message = request.app.state.ollama_cache.get(ollama_status)
    return schemas.OllamaStatusResponse(ready=ready, message=message, model=DEFAULT_MODEL)
