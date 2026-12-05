# Model licenses and terms

AETHER does not bundle or download any model. Models are pulled by the user with `ollama pull`, from the model's own
publisher, under that publisher's license. This page records what AETHER's registry (`aether/model_registry.py`) lists
and the terms that apply. It is a record for the project's documentation, **not legal advice**, and it was written from
the publishers' model cards as understood at the time. **Re-read the license that ships with a model before you pull it,
and before any use beyond coursework or personal experimentation.** (Not re-verified against the live pages in this
session: there was no network access to the publishers' pages.)

| Model | Role(s) | Registry status | License | Download size* |
|---|---|---|---|---|
| `llama3.2:1b` | planner, code | baseline (installed and measured on the project's machine) | Llama 3.2 Community License | ~1.3 GB |
| `qwen2.5-coder:3b` | code | **candidate** (registered; not downloaded; never the default) | Qwen Research License | ~1.9 GB |
| `qwen2.5-coder:7b` | none | **not registered** (decided out of scope for Mission 2) | Apache 2.0 | ~4.7 GB |

\*Approximate, from the Ollama library listing; not measured here.

## Llama 3.2 1B (Meta)

* License: **Llama 3.2 Community License Agreement**, plus Meta's **Acceptable Use Policy**.
* What it means for AETHER: use, reproduction and modification are allowed under those terms. Redistribution of the
  model, or of a product built on it, must include the license and the attribution **"Built with Llama"** where the
  license requires it. Very large services (above the license's monthly-active-user threshold) need a separate license.
  The Acceptable Use Policy forbids certain uses regardless of who the user is.
* AETHER's use: runs the model locally through Ollama for planning and, as a baseline, for code generation. Nothing is
  redistributed with AETHER, so no attribution notice ships in the repository; if AETHER is ever distributed together
  with the model, add the notice.

## Qwen2.5-Coder 3B (Alibaba Cloud / Qwen team): candidate only

* License: **Qwen Research License**, which is *not* Apache 2.0. (The 0.5B, 1.5B, 7B, 14B and 32B Qwen2.5-Coder models are
  Apache 2.0; the 3B model is the exception, which is easy to get wrong.)
* What it means: research and non-commercial use are allowed; commercial use needs a separate agreement with Alibaba
  Cloud. Coursework, demonstrations and personal experimentation fall within research use. Redistribution carries
  attribution and license-notice obligations.
* AETHER's use today: **none.** The model is only registered so it can be evaluated with `scripts/eval_models.py`. It is
  not downloaded, not enabled and not the default. If it is later adopted, this page and the registry must be updated
  after reading the license file in the downloaded model.
* Why it matters for the decision: if AETHER were ever offered commercially, the 3B model would not be usable under its
  research license, and a different model (for example an Apache 2.0 one) would be needed.

## Qwen2.5-Coder 7B: not used

* License: Apache 2.0 (permissive), per the model card.
* Not registered, not downloaded, not evaluated. On this machine (15.7 GB RAM, about 3 GB typically free, CPU-only) it
  is expected to be too slow to be useful; that is an estimate, not a measurement. Adding it requires a new registry
  entry and a decision.

## Rules the code enforces

* A model is usable only for a role it is registered for (`aether/model_registry.py`); there is no shared allow-list.
* A **candidate** is never selected by default. It is used only when the owner sets `AETHER_CODE_MODEL=<tag>`.
* A candidate becomes `approved` only by editing the registry after it passes the evaluation criteria
  (`aether/evaluation.py`, `docs/model-evaluations/`).
* Only a local Ollama server is contacted; no cloud model is reachable.
