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
| `qwen2.5-coder:3b` | code | **opt-in** (registered; downloaded on the development machine on 2026-12-16 with the owner's approval; used only when `AETHER_CODE_MODEL=qwen2.5-coder:3b` is set; never the default; **non-commercial use only**) | Qwen Research License | ~1.9 GB |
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
* AETHER's use today: **opt-in only.** It was downloaded on the development machine on 2026-12-16 (with the owner's
  approval) for the Mission 2.9.1 validation of the code-modification route. It is used only when the process
  environment sets `AETHER_CODE_MODEL=qwen2.5-coder:3b`; it is not the default and nothing is persisted. The licence
  text shipped with the downloaded model (`ollama show qwen2.5-coder:3b --license`) was read: "Non-Commercial" means
  "for research or evaluation purposes only", and "if you are commercially using the Materials, you shall request a
  license from us". **Do not use this model in any commercial setting without a licence from Alibaba Cloud.**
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

---

## Verified licence record (read 2026-12-15, Mission 2.6)

Research and documentation only. **Nothing was downloaded or installed, and the default model is unchanged
(`llama3.2:1b`).** Facts below were read from the publishers' Hugging Face model cards and LICENSE files and from
Ollama library pages by an automated page reader; they are still not legal advice. Items marked *not read* must be
checked before any adoption. The licence file *inside the downloaded Ollama tag* has not been read (Ollama pages show
no licence text) and must be read after a separately approved download.

| Model (repository) | Params | Ollama tag / size | Licence | Source read | Commercial use |
|---|---|---|---|---|---|
| Qwen2.5-Coder-7B-Instruct (`Qwen/Qwen2.5-Coder-7B-Instruct`) | 7.61B | `qwen2.5-coder:7b` 4.7 GB (also `latest`) | Apache License 2.0 (Jan 2004), Copyright 2024 Alibaba Cloud | HF card + LICENSE | Yes; no user/revenue threshold |
| Qwen2.5-Coder-1.5B-Instruct | 1.54B | `qwen2.5-coder:1.5b` 986 MB | Apache 2.0 (identical text) | HF card + LICENSE | Yes |
| Qwen2.5-Coder-3B-Instruct | 3.09B | `qwen2.5-coder:3b` 1.9 GB | **Qwen Research License Agreement** (release 2024-09-19) | HF card + LICENSE | **No**: "Non-Commercial" = research or evaluation only; commercial use needs a licence from Alibaba Cloud |
| Granite 3.3 8B / 2B (IBM) | 8B / 2B | `granite3.3:8b` 4.9 GB, `:2b` 1.5 GB | Apache 2.0 per the Ollama page | Ollama page only; HF card *not read* | Yes per Apache 2.0 (conditions text not read in this pass) |
| Granite Code 8B instruct 4k | 8B | `granite-code:8b` 4.6 GB, `:3b` 2.0 GB | Apache 2.0 per HF card | HF card + Ollama page | Yes, but the card is bannered "not recommended for use in new projects", historical/scientific purposes |
| Llama 3.2 1B (`llama3.2:1b`, installed) | 1B | 1.3 GB | Llama 3.2 Community License Agreement (release 2024-09-25) + Acceptable Use Policy | Meta licence page (AUP text *not read*) | Yes, with conditions below |
| StarCoder2-7B (`bigcode/starcoder2-7b`) | 7B | – | BigCode OpenRAIL-M v1 | HF card only; the agreement text was *not read* (the page rendered no text) | Not determined: restrictions unknown until the agreement is read |

### Conditions by licence

**Apache 2.0 (Qwen2.5-Coder 7B and 1.5B).** Perpetual, worldwide, royalty-free copyright and patent licence including
distribution and sublicensing. Redistribution (with or without modification) requires: a copy of the licence for
recipients; modified files carry a notice that they were changed; keep copyright, patent, trademark and attribution
notices; include the contents of a NOTICE file if one exists. You may add your own terms for your own modifications.
No "Built with" line is required.

**Qwen Research License (Qwen2.5-Coder 3B).** Rights are granted "for non-commercial purposes only" (section 2(a));
commercial use requires a separate licence from Alibaba Cloud (2(b)). Redistribution allowed with a copy of the
agreement, change notices on modified files and a Notice file with the line "Qwen is licensed under the Qwen RESEARCH
LICENSE AGREEMENT, Copyright (c) Alibaba Cloud. All Rights Reserved." Derivative works are allowed, non-commercially;
if the materials or outputs are used to create/train/fine-tune/improve a distributed AI model, "Built with Qwen" or
"Improved using Qwen" must be displayed in the documentation (4(b)). Also: export-control compliance (4(a));
termination if you sue Alibaba (5(c)); indemnity to Alibaba (6(d)); governing law China, courts of Hangzhou (8).
**Therefore it cannot be AETHER's default and cannot be used in any commercial offering.**

**Llama 3.2 Community License (installed baseline).** Non-exclusive, worldwide, royalty-free licence to use,
reproduce, distribute, modify. Distributors must provide the agreement and prominently display "Built with Llama";
keep a Notice file reading "Llama 3.2 is licensed under the Llama 3.2 Community License, Copyright © Meta Platforms,
Inc. All Rights Reserved."; a distributed model trained or improved with the materials or outputs must have a name
beginning with "Llama". Licensees with more than 700 million monthly active users must obtain a licence from Meta.
Use must follow the Acceptable Use Policy. Licence ends if you sue Meta; indemnity to Meta; California law.
AETHER only runs the model locally and distributes nothing, so no notice ships today.

**StarCoder2 (BigCode OpenRAIL-M).** Card says the model can reproduce training code verbatim, whose own licence may
require attribution. Use restrictions and redistribution terms: *not read*.

### Assessment for AETHER (not a decision)

- Permitted as a default only if the licence is permissive (Apache 2.0 class) **and** the model measurably beats the
  baseline in `aether/evaluation.py`. Eligible by licence: Qwen2.5-Coder 7B and 1.5B, Granite 3.3 (once its HF card is
  read). Llama 3.2 is acceptable with its conditions. **Not eligible as default: Qwen2.5-Coder 3B** (research only).
- Hardware: the project machine has 15.7 GB RAM and was observed with as little as 0.13 GB free during evaluation. A 7B
  model (~4.7 GB download) is the main risk; 1.5B (~1 GB) fits comfortably but is likely weak for whole-project work.
- Granite Code 8B is flagged by its publisher as not recommended for new projects; prefer Granite 3.3 if IBM is considered.
- No registry entry was added or changed. Adding `qwen2.5-coder:7b` / `:1.5b` as **candidates** needs your approval, and
  downloading any of them needs a separate approval stating name and size.
