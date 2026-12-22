"""Run the round-3 HELD-OUT set. Reports; never fails a build; changes nothing.

    python tests/evaluation/run_heldout.py --mode rules|hybrid [--out results.txt]

hybrid needs Ollama running with the registered planner model (llama3.2:1b); it records how often the model was asked, how long each
opinion took, and how many opinions were unusable. Run it ONCE for the final report; do not tune against it."""
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from aether.intent_model import combine, get_opinion, make_provider, needs_opinion, understand_with_opinion   # noqa: E402
from aether.understanding import ProjectDigest, analyse                                          # noqa: E402
if "--set" in sys.argv and sys.argv[sys.argv.index("--set") + 1] == "dev2":    # DEVELOPMENT data only (already seen): for iterating
    sys.path.insert(0, str(ROOT))
    from tests.data.dev_round2 import INTENT_CASES, MATCH_CASES, PROJECTS      # noqa: E402
    DEV = True
else:
    from heldout_round3 import INTENT_CASES, MATCH_CASES, PROJECTS             # noqa: E402
    DEV = False


class Counting:
    """Wraps the provider to count calls and time each one (the numbers reported)."""

    def __init__(self, inner):
        self.inner, self.times, self.calls = inner, [], 0

    def complete(self, *args, **kwargs):
        self.calls += 1
        started = time.monotonic()
        try:
            return self.inner.complete(*args, **kwargs)
        finally:
            self.times.append(time.monotonic() - started)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def main() -> None:
    mode = sys.argv[sys.argv.index("--mode") + 1] if "--mode" in sys.argv else "rules"
    provider = Counting(make_provider()) if mode == "hybrid" else None
    if provider is not None:
        ok, reason = provider.inner.ready()
        print("model:", provider.inner.name, "| ready:", ok, reason)
        if not ok:
            return
    lines = [f"{'DEV round 2 (already seen)' if DEV else 'HELD-OUT round 3'}, mode={mode}"]
    wrong, confusion, by_class = [], Counter(), defaultdict(lambda: [0, 0])
    adopted = Counter()
    wall = []
    for text, expected, ctx in INTENT_CASES:
        started = time.monotonic()
        if provider is None:
            analysis = analyse(text, has_project_context=ctx)
        else:
            analysis = analyse(text, has_project_context=ctx)
            if needs_opinion(analysis):
                analysis = combine(analysis, get_opinion(provider, text, in_project=ctx), has_project_context=ctx)
        wall.append(time.monotonic() - started)
        got = analysis.intent
        if DEV and expected == "unclear" and got == "out_of_scope":
            got = "unclear"   # the dev set predates the out_of_scope label
        confusion[(expected, got)] += 1
        by_class[expected][1] += 1
        if got == expected:
            by_class[expected][0] += 1
        else:
            wrong.append((text, expected, got, analysis.confidence, analysis.source))
        if analysis.source == "model":
            adopted[got == expected] += 1
    total = len(INTENT_CASES)
    right = total - len(wrong)
    lines.append(f"INTENT overall: {right}/{total} = {right / total:.0%}")
    for label in sorted(by_class):
        r, n = by_class[label]
        lines.append(f"  {label:16} {r}/{n} = {r / n:.0%}")
    lines.append("CONFUSION (expected -> got : count), errors only:")
    for (e, g), n in sorted(confusion.items()):
        if e != g:
            lines.append(f"  {e:16} -> {g:16} {n}")
    if provider is not None:
        lines.append(f"MODEL: asked {provider.calls}/{total} times; readings adopted from the model: {adopted[True]} right, {adopted[False]} wrong")
        times = provider.times
        if times:
            lines.append(f"  latency per opinion: median {statistics.median(times):.1f}s mean {statistics.mean(times):.1f}s max {max(times):.1f}s; "
                         f"total {sum(times):.0f}s; tokens/s {provider.inner.tokens_per_second()}")
            metrics = {k: v for k, v in provider.inner.metrics.items() if k != "first_token_seconds"}
            lines.append(f"  metrics: {metrics}")
    lines.append("WRONG:")
    for text, expected, got, confidence, source in wrong:
        lines.append(f"  expected {expected}, got {got} ({confidence}, {source}): {text[:100]}")

    digests = [ProjectDigest(pid, name, texts) for pid, name, texts in PROJECTS]
    bad = []
    for text, decision, project, context in MATCH_CASES:
        result = understand_with_opinion(text, digests, context_project_id=context, provider=provider)
        got = (result.match.decision, result.match.project_id)
        if got != (decision, project):
            bad.append((text, (decision, project), got))
    lines.append(f"PROJECT MATCHING: {len(MATCH_CASES) - len(bad)}/{len(MATCH_CASES)}")
    for text, expected, got in bad:
        lines.append(f"  expected {expected}, got {got}: {text[:100]}")
    report = "\n".join(lines)
    print(report)
    if "--out" in sys.argv:
        Path(sys.argv[sys.argv.index("--out") + 1]).write_text(report + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
