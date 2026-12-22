"""Probe the installed local model as a classifier on the DEVELOPMENT sets only (never the held-out set).
    python tests/evaluation/model_probe.py [--limit N] [--sets dev|all]
Records accuracy of the model alone, latency per call, tokens/s, parse failures. Needs Ollama running with the registered planner model.
Makes no change to the model, its configuration or any file."""
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from aether.intent_model import ask_model, make_provider                      # noqa: E402
from aether.llm import OllamaProvider                          # noqa: E402
from aether.model_registry import PLANNER                      # noqa: E402
from tests.data import dev_round2                              # noqa: E402
from tests.data.intent_cases import BLIND, BLIND_2, DEVELOPMENT, HOLD_OUT  # noqa: E402


def main() -> None:
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    cases = [(t, e, c) for t, e, c in dev_round2.INTENT_CASES]
    if "--all" in sys.argv:
        cases += DEVELOPMENT + HOLD_OUT + BLIND + BLIND_2
    cases = cases[:limit]
    provider = make_provider()
    ok, reason = provider.ready()
    print("provider:", provider.name, "| ready:", ok, reason)
    if not ok:
        return
    right, fails, times, conf = 0, 0, [], Counter()
    wrong = []
    for text, expected, ctx in cases:
        # dev_round2 uses "unclear" for non-software; the model has a separate out_of_scope label, so accept either for that old label
        started = time.monotonic()
        opinion = ask_model(provider, text, in_project=ctx)
        times.append(time.monotonic() - started)
        if opinion is None:
            fails += 1
            wrong.append((text, expected, "NO ANSWER"))
            continue
        got = opinion.intent
        accepted = {expected} | ({"out_of_scope"} if expected == "unclear" else set())
        conf[(expected, got)] += 1
        if got in accepted:
            right += 1
        else:
            wrong.append((text, expected, got))
    n = len(cases)
    print(f"model alone: {right}/{n} = {right / n:.0%}; no usable answer: {fails}")
    print(f"latency per call: median {statistics.median(times):.2f}s, mean {statistics.mean(times):.2f}s, max {max(times):.2f}s")
    print("tokens/s:", provider.tokens_per_second(), "| metrics:", {k: v for k, v in provider.metrics.items() if k != 'first_token_seconds'})
    for text, expected, got in wrong:
        print(f"  - expected {expected}, got {got}: {text[:80]}")


if __name__ == "__main__":
    main()
