"""Settings the owner can change from the interface, kept in one small JSON file next to the history file.

Today there is one: how much verification a build gets (off | review | review+test). It used to be only the
AETHER_VERIFICATION environment variable. Precedence, highest first:

  1. AETHER_VERIFICATION, when it is set and not empty. The environment is the owner's explicit, outer choice, so the
     interface shows it as pinned and refuses to change it (nothing the interface does can contradict it).
  2. The saved setting (this file).
  3. "off", exactly the behaviour before this file existed.

A run reads the effective value once, when it starts; a change never alters a run already in progress.
The file holds only the choice, never secrets. A damaged or unknown value is ignored (and reported), never guessed at.
"""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

VERIFICATION_CHOICES = ("off", "review", "review+test")
SETTINGS_ENV = "AETHER_SETTINGS_FILE"
ENV_NAME = "AETHER_VERIFICATION"


def settings_path() -> Path:
    explicit = os.environ.get(SETTINGS_ENV, "").strip()
    if explicit:
        return Path(explicit)
    from aether_ui.history import history_path   # beside the history file, wherever the owner keeps it
    return history_path().with_name("settings.json")


@dataclass(frozen=True)
class SavedSettings:
    verification: str | None
    problem: str | None   # why the file was ignored, or None


def read_saved() -> SavedSettings:
    path = settings_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return SavedSettings(None, None)
    except OSError as error:
        return SavedSettings(None, f"The settings file could not be read ({type(error).__name__}).")
    try:
        data = json.loads(text)
        value = data.get("verification") if isinstance(data, dict) else None
    except ValueError:
        return SavedSettings(None, "The settings file is damaged and was ignored.")
    if value is None:
        return SavedSettings(None, None)
    if value not in VERIFICATION_CHOICES:
        return SavedSettings(None, f"The saved verification value {str(value)[:30]!r} is not one of {', '.join(VERIFICATION_CHOICES)}; it was ignored.")
    return SavedSettings(value, None)


def save_verification(value: str) -> None:
    """Atomic: write a sibling temporary file, then replace. Raises ValueError for an unknown choice, OSError if unwritable."""
    if value not in VERIFICATION_CHOICES:
        raise ValueError(f"verification must be one of {', '.join(VERIFICATION_CHOICES)}.")
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        data = existing if isinstance(existing, dict) else {}
    except (OSError, ValueError):
        pass
    data["verification"] = value
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def environment_value() -> str | None:
    value = os.environ.get(ENV_NAME, "").strip().lower()
    return value or None


def effective_verification() -> tuple[str, str]:
    """(value, source) with source one of environment | saved | default. An invalid environment value raises ValueError,
    as it always has (a typo must not silently turn verification off)."""
    env = environment_value()
    if env is not None:
        if env not in VERIFICATION_CHOICES:
            raise ValueError(f"{ENV_NAME} must be one of {', '.join(VERIFICATION_CHOICES)}, not {env!r}.")
        return env, "environment"
    saved = read_saved().verification
    return (saved, "saved") if saved is not None else ("off", "default")
