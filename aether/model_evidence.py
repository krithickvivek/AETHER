"""Evidence of the Architect's language-model requests, kept with the run so a failed generation can be diagnosed later
without asking the model again.

What is kept, per request attempt (ModelCall): the model, which request (architecture or data model), the attempt number,
the start and finish times, the outcome (accepted / rejected / failed), where it failed (the model, the JSON parser or the
validation), the exact rejection reason, whether another attempt followed, and the model's raw answer.

What is NOT kept: the prompt (only its length and SHA-256; the requirement it contains is already in the run), environment
variables, or anything the model was not asked to produce.

Where: <runs folder>/<run id>/model_evidence.json, next to context.json and outside the workspace, so it belongs to one run
only, is never part of the generated project and is never served by the API (the API reads only context.json, events.jsonl
and the workspace files the run lists). Read it on this computer with:

    python -m aether.model_evidence <run id> [--raw] [--runs-dir PATH]

Protections: secrets are redacted from every stored text (aether.inspection.redact, plus the values of environment variables
whose names say they are secret), the home folder is replaced by "~", each answer is cut to MAX_RESPONSE_CHARS (its full
length and SHA-256 are kept), reasons to MAX_REASON_CHARS, and the file to MAX_CALLS records. Writing the evidence can never
fail a run: a write problem is reported in the run notes instead.
"""

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from aether.inspection import redact
from aether.llm import ProviderCancelled, ProviderError, ProviderMemoryRefused, ProviderTruncated, ProviderUnavailable

EVIDENCE_FILE = "model_evidence.json"
SCHEMA = 1
MAX_RESPONSE_CHARS = 16_000      # an answer is at most 2,000 tokens (about 8,000 characters); twice that leaves room
MAX_REASON_CHARS = 1_000
MAX_CALLS = 20                   # a run makes at most 4 Architect requests; the rest is headroom for re-planning

ARCHITECTURE, DATA_MODEL = "architecture", "data_model"
ACCEPTED, REJECTED, FAILED = "accepted", "rejected", "failed"
# Where an attempt failed. The first five mean the MODEL gave no usable text; "parse" and "validation" mean it answered and
# AETHER refused the answer.
STAGES = ("model_unreachable", "memory_guard", "model_error", "truncated", "cancelled", "parse", "validation", "coverage")
# "coverage": the answer was valid but did not cover every requirement stated in the request (aether/coverage.py). Such an
# answer is "rejected" when a correction was asked for, and "accepted" with this stage when it was kept although incomplete.

_SECRET_ENV_NAME = re.compile(r"(?i)(key|token|secret|password|passwd|credential|auth)")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def clean(text: str) -> str:
    """Redact anything that looks like a secret, the values of secret-named environment variables and the home folder."""
    text = redact(text)
    for name, value in os.environ.items():
        if value and len(value) >= 8 and _SECRET_ENV_NAME.search(name) and value in text:
            text = text.replace(value, "[redacted]")
    home = str(Path.home())
    if len(home) > 3:
        for form in {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}:
            text = text.replace(form, "~")
    return text


def provider_stage(error: ProviderError) -> str:
    """Which part of the model call failed, from the provider's exception type (never from its message)."""
    if isinstance(error, ProviderMemoryRefused):
        return "memory_guard"
    if isinstance(error, ProviderUnavailable):
        return "model_unreachable"
    if isinstance(error, ProviderTruncated):
        return "truncated"
    if isinstance(error, ProviderCancelled):
        return "cancelled"
    return "model_error"


@dataclass
class ModelCall:
    request: str                 # ARCHITECTURE or DATA_MODEL
    model: str                   # the provider's name, e.g. "ollama:llama3.2:1b"
    attempt: int                 # 1-based
    max_attempts: int
    started_at: str              # UTC, ISO 8601 with milliseconds
    finished_at: str
    outcome: str                 # ACCEPTED, REJECTED (answered, but refused) or FAILED (no usable answer)
    failure_stage: str | None    # one of STAGES, None when accepted
    reason: str                  # the exact rejection or failure reason ("" when accepted)
    retried: bool                # whether another attempt of the same request followed this one
    response: str                # the raw answer (redacted, cut to MAX_RESPONSE_CHARS); "" when the model gave none
    response_chars: int          # the answer's full length before cutting
    response_sha256: str         # of the full answer as received ("" when there was none)
    response_truncated: bool     # True when `response` is shorter than the answer
    prompt_chars: int            # the prompt itself is not stored
    prompt_sha256: str


def make_call(request: str, model: str, attempt: int, max_attempts: int, started_at: str, prompt: str,
              response: str | None, outcome: str, stage: str | None = None, reason: str = "") -> ModelCall:
    """One attempt's record, with every stored text cleaned and limited."""
    if outcome not in (ACCEPTED, REJECTED, FAILED) or (stage is not None and stage not in STAGES):
        raise ValueError(f"Unknown outcome {outcome!r} or stage {stage!r}.")
    raw = response or ""
    stored = clean(raw)
    return ModelCall(request=request, model=clean(model)[:120], attempt=attempt, max_attempts=max_attempts, started_at=started_at,
                     finished_at=utc_now(), outcome=outcome, failure_stage=stage, reason=clean(reason)[:MAX_REASON_CHARS],
                     retried=False, response=stored[:MAX_RESPONSE_CHARS], response_chars=len(raw),
                     response_sha256=_sha(raw) if raw else "", response_truncated=len(stored) > MAX_RESPONSE_CHARS,
                     prompt_chars=len(prompt), prompt_sha256=_sha(prompt))


def mark_retries(calls: list[ModelCall]) -> list[ModelCall]:
    """Set `retried` on every attempt that another attempt of the same request followed."""
    for index, call in enumerate(calls):
        call.retried = any(later.request == call.request for later in calls[index + 1:])
    return calls


# ------------------------------------------------------------------------------------------------ storage

def evidence_path(store, run_id: str) -> Path:
    return store.run_dir(run_id) / EVIDENCE_FILE   # run_dir refuses an id that is not letters and digits


def write_evidence(store, run_id: str, calls: list[ModelCall]) -> int:
    """Add `calls` to the run's evidence file; returns how many records it now holds. Raises OSError on a write problem."""
    from aether.context import _write_atomic   # the same atomic write the run's own files use
    existing = read_evidence(store, run_id) or {"calls": [], "dropped": 0}
    records = existing["calls"] + [asdict(c) for c in calls]
    dropped = existing.get("dropped", 0) + max(0, len(records) - MAX_CALLS)
    records = records[-MAX_CALLS:]   # the newest are the ones a diagnosis needs
    path = evidence_path(store, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, json.dumps({"schema": SCHEMA, "run_id": run_id, "calls": records, "dropped": dropped}, indent=2))
    return len(records)


def read_evidence(store, run_id: str) -> dict | None:
    """The run's evidence, or None if it has none. A damaged file is reported as such, never guessed at."""
    path = evidence_path(store, run_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"The evidence file of run {run_id} could not be read: {error}") from error
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("run_id") != run_id or not isinstance(data.get("calls"), list):
        raise ValueError(f"The evidence file of run {run_id} is not a valid evidence file.")
    return data


def summary_lines(evidence: dict) -> list[str]:
    """One line per attempt, plus what each request finally came to: which request and attempt failed, where and why."""
    lines: list[str] = []
    last: dict = {}
    for c in evidence["calls"]:
        where = (f" at {c['failure_stage']}" if c["outcome"] != ACCEPTED
                 else " (incomplete: requirements missing)" if c["failure_stage"] == "coverage" else "")
        why = f": {c['reason']}" if c["reason"] else ""
        then = " -> retried" if c["retried"] else ""
        lines.append(f"{c['request']} attempt {c['attempt']}/{c['max_attempts']} ({c['model']}, {c['started_at']} to {c['finished_at']}): "
                     f"{c['outcome']}{where}{why}{then}")
        if c["outcome"] == ACCEPTED or last.get(c["request"], {}).get("outcome") != ACCEPTED:
            last[c["request"]] = c   # the attempt whose answer was used, else the last one
    for request, c in last.items():
        if c["outcome"] == ACCEPTED and c["attempt"] < max(x["attempt"] for x in evidence["calls"] if x["request"] == request):
            lines.append(f"{request}: attempt {c['attempt']} kept; the correction that followed was not better")
        elif c["outcome"] == ACCEPTED and c["failure_stage"] == "coverage":
            lines.append(f"{request}: attempt {c['attempt']} used, but it still misses stated requirements")
        elif c["outcome"] == ACCEPTED:
            lines.append(f"{request}: accepted" + (f" after {c['attempt'] - 1} rejected attempt(s); the retry corrected it" if c["attempt"] > 1 else " on the first attempt"))
        else:
            lines.append(f"{request}: not accepted after {c['attempt']} attempt(s)")
    if evidence.get("dropped"):
        lines.append(f"({evidence['dropped']} older record(s) were dropped to keep the file small)")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aether.model_evidence",
                                     description="Show the Architect's recorded model requests for one run (local, read-only).")
    parser.add_argument("run_id")
    parser.add_argument("--raw", action="store_true", help="also print each raw answer")
    parser.add_argument("--runs-dir", help="the runs folder (default: AETHER_RUNS_DIR or ~/AETHER-projects)")
    args = parser.parse_args(argv)
    from aether.context import RunStore
    store = RunStore(Path(args.runs_dir) if args.runs_dir else None)
    try:
        evidence = read_evidence(store, args.run_id)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    if evidence is None:
        print(f"Run {args.run_id} has no recorded model requests.")
        return 0
    for line in summary_lines(evidence):
        print(line)
    if args.raw:
        for c in evidence["calls"]:
            cut = f", cut from {c['response_chars']} characters" if c["response_truncated"] else ""
            print(f"\n----- {c['request']} attempt {c['attempt']} raw answer{cut} -----\n{c['response'] or '(no answer)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
