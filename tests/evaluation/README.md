# Task-understanding evaluation

**`run_heldout.py` is the authoritative independent evaluation entry point.** There is no other evaluation command; earlier names
(`run_evaluation.py`, `unseen_prompts.py`) no longer exist.

```
python tests/evaluation/run_heldout.py --mode rules  [--out results.txt]    # deterministic rules only (the default behaviour of AETHER)
python tests/evaluation/run_heldout.py --mode hybrid [--out results.txt]    # rules + local-model second opinion (needs Ollama + llama3.2:1b)
python tests/evaluation/run_heldout.py --mode hybrid --set dev2             # same, on DEVELOPMENT data (already seen; for iterating)
```

It reports overall and per-category accuracy, a confusion list, project-matching accuracy and, in hybrid mode, how often the model was asked,
how many of its readings were adopted (right/wrong), latency and tokens/s. It never fails a build and changes nothing.

## Rules of the held-out set (`heldout_round3.py`, 102 intent cases, 20 matching cases)
* It was written before the hybrid code or the new rules existed, and has been run once per mode on the final code.
* **Never tune against it.** If anything is ever changed because of one of its cases, move that case to `tests/data/` (development data)
  and write a replacement; do not edit the file in place. SHA-256 when frozen (2026-12-16):
  `eb1ae20792dc477e446574428dc8f7cc37a6b6d298cbc3c83f43769c530b52a0`.
* The author wrote both the analyser and the set, and it is small: indicative only, not a claim of general language understanding.

## Other files
* `RESULTS_round3_2026-12-16.txt` - the preserved final held-out results (rules-only and hybrid), with the category comparison.
* `RESULTS_2026-12-15.txt` - the round-2 record (57 prompts, 67%); that set is now development data in `tests/data/dev_round2.py`.
* `model_probe.py`, `model_probe_binary.py` - probe the local model ALONE on development data only (latency, tokens/s, accuracy, unusable
  answers). They are diagnostics, not the evaluation.
* Unit and regression tests (tuned sets, guards against regressions only): `tests/test_understanding.py`, `tests/test_intent_model.py`,
  `tests/test_llm_deadline.py`, `tests/data/`.
