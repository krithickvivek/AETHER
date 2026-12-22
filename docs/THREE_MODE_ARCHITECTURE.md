# Three engineering modes on one architecture (proposal)

Status: **proposal only; no ML agent is implemented.** Modes: Software Engineering (SE), Machine Learning Engineering (MLE),
Hybrid (HE).

## 1. Principle

One pipeline, one run store, one approval model, one API and UI. A *mode* is a configuration that selects which agents, which
artifact types and which validators a run uses. It is not a separate application.

```
requirement --> Intake/Planner --> [mode router] --> Architect(mode) --> Checkpoint A
                                                          |
                    +-------------------------------------+------------------------------+
                    v                                     v                              v
              SE: Developer                    MLE: Data + Experiment agents      HE: both, ordered by a
              (code, tests)                    (data checks, training script,     dependency graph (e.g. train
                    |                           metrics, model card)               then build the service)
                    +--------------------> Reviewer --> Tester/Sandbox --> Reporter <-----+
                                   Manager (state, approvals, budgets) governs everything
```

## 2. Shared vs domain-specific

| Agent / component | SE | MLE | HE | Notes |
|---|---|---|---|---|
| Manager (state machine, checkpoints, budgets, resume) | shared | shared | shared | unchanged; already domain-neutral |
| Planner (requirement -> brief) | shared | shared | shared | brief gains a `mode` and `domain_fields` |
| Architect (brief -> file/artifact spec) | shared core | mode-specific spec schema | composes both | spec lists *artifacts*, each with a type (`source`, `test`, `dataset_card`, `train_script`, `eval_script`, `model_card`) |
| Developer (writes files, validate-before-write) | shared | reused for scripts | reused | generator + validators are per artifact type |
| Reviewer | shared | + ML checks | + both | ML checks: leakage patterns, missing seed, train/test split present, metric named |
| Tester + sandbox | shared | + dataset-free smoke training | + both | same isolation rules (Mission 3 design) |
| Data agent | - | **MLE-only** | HE | profiles a *user-provided or synthetic* dataset, reports schema/missing/imbalance; never downloads data without approval |
| Experiment agent | - | **MLE-only** | HE | proposes baselines, writes the training/eval scripts, records metrics; runs only in the sandbox on small data |
| Model-card/Report writer | shared (README) | model card + metrics | both | |
| Provider layer, registry, evaluation harness | shared | shared | shared | registry gets a new role per agent (`data`, `experiment`) |

## 3. What must change in the existing code (all additive)

1. `brief.mode` (`software|ml|hybrid`) chosen by the user, default `software`; stored in the run; rule-based Planner infers a
   suggestion only.
2. `ArchitectureSpec.files[*].kind` (artifact type). Path/suffix checks stay in the Workspace; add data-adjacent suffixes
   (`.csv` small, `.ipynb` excluded) only by explicit decision.
3. A `validators` registry keyed by kind (Python syntax and import checks today; later: config schema, metric present).
4. Agent list builder (`agents_for_run`) returns the agent list from a per-mode recipe instead of a fixed list.
5. UI: a mode selector on Planning; panels render artifact kinds generically (the file list already does).

## 4. Hybrid

Hybrid is a dependency graph over the same agents: e.g. `Data -> Experiment -> (model artifact + metrics) -> Developer builds a
service that loads it -> Tester`. The Manager already runs an ordered agent list with a checkpoint before each stage; Hybrid
needs only the dependency ordering and an artifact hand-off contract (`ArtifactRef{path, sha256, kind}`).

## 5. Constraints specific to ML work

* Training is **compute-heavy** and this machine is CPU-only with 3 GB free RAM: MLE runs are limited to small tabular or toy
  datasets; larger work must be an explicit "export a runnable project" with no execution.
* **Data safety:** no dataset leaves the machine; no automatic download; user data is mounted read-only into the sandbox only
  after approval, and never the user's real folders (a copied subset).
* **Reproducibility:** fixed seeds, recorded library versions, metrics stored with the artifact hash.
* **Honest claims:** a model card states data size, split, metric, and "not validated beyond this data".

## 6. Phasing

1. Mission 3 (Reviewer/Tester/sandbox) - prerequisite for any ML execution.
2. Mode plumbing (items 1-5 above) with SE as the only mode: a refactor with no behaviour change, proven by the existing suite.
3. MLE read-only: Data agent (profiling) and generated scripts that are **not** executed.
4. MLE execution in the sandbox on toy data.
5. Hybrid composition.

Decision for the owner: whether MLE targets tabular/classical ML first (recommended, feasible on this hardware) or deep
learning (not feasible locally).
