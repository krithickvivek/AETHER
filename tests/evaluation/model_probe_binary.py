"""Probe: can the installed local model answer the narrow question 'is this request about software?' (development data only)."""
import json, statistics, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from aether.intent_model import make_provider            # noqa: E402
from tests.data import dev_round2                        # noqa: E402
from tests.data.intent_cases import DEVELOPMENT, HOLD_OUT, BLIND, BLIND_2   # noqa: E402

SYSTEM = ('Decide whether a request is about software engineering: building, changing, fixing, reviewing, explaining or designing computer '
          'programs, websites, apps, scripts, databases, APIs or code, or asking about the state of such work. General knowledge, writing, '
          'advice, maths, translation, travel, cooking, shopping or chat are NOT software. Reply with JSON only: {"software": true} or {"software": false}.')
NON_SOFTWARE = {t for t, e, c in dev_round2.INTENT_CASES[-8:]} | {"Tell me a joke", "The weather"}
cases = [(t, t not in NON_SOFTWARE) for t, e, c in dev_round2.INTENT_CASES if e != "unclear" or t in NON_SOFTWARE]
cases += [(t, True) for t, e, c in (DEVELOPMENT + HOLD_OUT + BLIND + BLIND_2)[:40] if e not in ("unclear", "out_of_scope")]
p = make_provider()
print(p.ready())
tp = tn = fp = fn = bad = 0
times = []
errs = []
for text, software in cases:
    t = time.monotonic()
    try:
        out = p.complete(SYSTEM, f'Request: """{text}"""\nJSON:', max_tokens=20, json_mode=True, timeout=60)
        said = json.loads(out).get("software")
        if not isinstance(said, bool): raise ValueError
    except Exception:
        bad += 1; errs.append((text, software, "NO ANSWER")); continue
    finally:
        times.append(time.monotonic() - t)
    if said and software: tp += 1
    elif not said and not software: tn += 1
    elif said and not software: fp += 1; errs.append((text, software, said))
    else: fn += 1; errs.append((text, software, said))
n = len(cases)
print(f"cases {n} (non-software {sum(1 for _, s in cases if not s)}): correct {tp+tn}, software->'not' (false reject) {fn}, "
      f"non-software->'software' {fp}, no answer {bad}")
print(f"latency median {statistics.median(times):.2f}s mean {statistics.mean(times):.2f}s max {max(times):.2f}s")
for e in errs: print("  ", e)
