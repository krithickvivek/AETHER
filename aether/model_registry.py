"""The registry of local models AETHER may use, separately for each ROLE.

There is no single global allow-list. A model is usable only for a role it is registered for, and each registration carries
what is needed to run it safely on this kind of hardware: context window, output limit, timeouts, memory it needs, and its
license. Adding a model means adding an entry here (and a test), never passing an arbitrary tag.

Status:
  baseline   tested on the project's hardware; the default for its role until something is approved.
  candidate  registered so it can be evaluated (aether/evaluation.py) but NEVER a default. It is used only when the owner
             selects it explicitly (AETHER_CODE_MODEL). It becomes "approved" only after it passes the evaluation criteria
             and the owner records that decision here.
  approved   passed the evaluation; may become the default.

Sizes and speeds are estimates from published figures, not measurements on this machine (see docs/model-evaluations/).
"""

import os
from dataclasses import dataclass, replace

PLANNER, CODE = "planner", "code"
ROLES = (PLANNER, CODE)
BASELINE, CANDIDATE, APPROVED = "baseline", "candidate", "approved"


class UnknownModel(ValueError):
    """The model is not registered for the role. The message lists what is."""


@dataclass(frozen=True)
class ModelProfile:
    tag: str                    # the Ollama tag, exactly
    role: str
    status: str
    num_ctx: int                # context window AETHER asks Ollama for (prompt + answer)
    max_output_tokens: int      # the most a single answer may use
    total_timeout: float        # seconds allowed for one whole answer
    idle_timeout: float         # seconds of silence allowed (covers prompt processing before the first token)
    min_free_ram_gb: float      # free memory needed before the model is loaded
    download_gb: float          # approximate size to download (for the user's information)
    keep_alive: str             # how long Ollama keeps it loaded after a call ("0" frees memory at once)
    license_name: str
    license_note: str

    @property
    def is_default_eligible(self) -> bool:
        return self.status in (BASELINE, APPROVED)


REGISTRY: tuple[ModelProfile, ...] = (
    ModelProfile(
        tag="llama3.2:1b", role=PLANNER, status=BASELINE, num_ctx=2048, max_output_tokens=900,
        total_timeout=300, idle_timeout=300, min_free_ram_gb=1.5, download_gb=1.3, keep_alive="0",
        license_name="Llama 3.2 Community License",
        license_note="Llama 3.2 Community License and Acceptable Use Policy (Meta). Use is allowed under those terms; "
                     "products must state 'Built with Llama' where required."),
    ModelProfile(
        tag="llama3.2:1b", role=CODE, status=BASELINE, num_ctx=4096, max_output_tokens=1500,
        total_timeout=300, idle_timeout=240, min_free_ram_gb=1.5, download_gb=1.3, keep_alive="5m",
        license_name="Llama 3.2 Community License",
        license_note="As above. Kept as the code-role baseline and fallback; it is not a capable code generator "
                     "(see docs/model-evaluations/)."),
    ModelProfile(
        tag="qwen2.5-coder:3b", role=CODE, status=CANDIDATE, num_ctx=8192, max_output_tokens=2000,
        total_timeout=600, idle_timeout=240, min_free_ram_gb=3.5, download_gb=1.9, keep_alive="5m",
        license_name="Qwen Research License",
        license_note="Qwen2.5-Coder 3B is released under the Qwen Research License, not Apache 2.0: research and "
                     "non-commercial use are allowed; commercial use needs a separate agreement with Alibaba Cloud. "
                     "Coursework and demonstration are within research use. Re-read the license shipped with the model "
                     "before any other use."),
)
# Deliberately NOT registered: qwen2.5-coder:7b (Apache 2.0). Decided out of scope for Mission 2.


def profiles(role: str) -> list[ModelProfile]:
    if role not in ROLES:
        raise UnknownModel(f"Unknown role {role!r}. Roles: {', '.join(ROLES)}.")
    return [p for p in REGISTRY if p.role == role]


def default_profile(role: str) -> ModelProfile:
    """The first registered baseline or approved model for the role. A candidate is never the default."""
    for profile in profiles(role):
        if profile.is_default_eligible:
            return profile
    raise UnknownModel(f"No default model is registered for the {role} role.")


def get_profile(tag: str, role: str) -> ModelProfile:
    for profile in profiles(role):
        if profile.tag == tag:
            return profile
    allowed = ", ".join(p.tag for p in profiles(role))
    raise UnknownModel(f"Model {tag!r} is not registered for the {role} role. Registered: {allowed}.")


def _bounded(env: dict, name: str, low: float, high: float, default: float) -> float:
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be a number, not {raw!r}.") from error
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low:g} and {high:g}, not {value:g}.")
    return value


def configured_profile(role: str, environ: dict | None = None) -> ModelProfile:
    """The profile in effect for the role: the registered model chosen by AETHER_<ROLE>_MODEL (default: the role's
    default), with limits optionally changed by AETHER_<ROLE>_NUM_CTX, _MAX_OUTPUT, _TIMEOUT and _IDLE_TIMEOUT. Every
    value is range-checked; an unregistered model is refused. Raises UnknownModel or ValueError."""
    env = os.environ if environ is None else environ
    prefix = f"AETHER_{role.upper()}_"
    tag = (env.get(prefix + "MODEL") or "").strip()
    profile = get_profile(tag, role) if tag else default_profile(role)
    num_ctx = int(_bounded(env, prefix + "NUM_CTX", 1024, 32768, profile.num_ctx))
    return replace(
        profile,
        num_ctx=num_ctx,
        # An answer may use at most half the window, so lowering the context alone can never leave no room for a prompt.
        max_output_tokens=min(int(_bounded(env, prefix + "MAX_OUTPUT", 128, 8192, profile.max_output_tokens)), num_ctx // 2),
        total_timeout=_bounded(env, prefix + "TIMEOUT", 10, 3600, profile.total_timeout),
        idle_timeout=_bounded(env, prefix + "IDLE_TIMEOUT", 10, 1800, profile.idle_timeout))
