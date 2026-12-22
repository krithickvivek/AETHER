# AETHER 2.0 agent contracts and orchestration design

Status: **original design document** for the agent contracts. What is implemented today is described in
`AETHER_AGENT_CAPABILITY_MATRIX.md` and `AETHER_PROJECT_ARCHITECTURE.md`; where they differ from this design, they describe the code.

## 1. The common contract (already in code)

Every agent extends `aether.agents.Agent`: `name`, `action`, optional `checkpoint`, `preview(context)`, and
`run(context) -> AgentResult(status, detail, updates, notes, attempts)`. The Manager applies the result, records the
events, saves after every step, and skips later agents when one fails. Agents never call each other and never mutate
the context directly. New agents follow the same rules plus:

1. **Typed input/output.** Each agent reads named `ProjectContext` fields (or `notes` keys holding validated JSON) and
   writes only those it declares. Anything it writes is validated on the way out, the way `architecture_from_context`
   re-validates the stored architecture. A stored value that fails validation is treated as absent.
2. **Untrusted model output.** Anything a model returns is parsed and validated before it is used; paths go through
   `check_relative_path`; nothing a model returns is executed.
3. **Fallback.** An agent that can use a model also has a deterministic path (as the Planner and Architect do) or fails
   with a reason a person can act on.
4. **Events.** Failed attempts and fallbacks are recorded as `Attempt`s so the activity log shows what really happened.

## 2. Orchestration extensions

Present: sequential pipeline, shared context, checkpoints, cancel on rejection, resume, persistence, failure isolation, and
(Mission 1) `RetryingAgent`. Planned, in order of value:

- **Stages with dependencies.** `Agent.requires: set[str]` (context fields or note keys it needs) and `provides`.
  The Manager orders agents topologically and refuses a pipeline with a missing provider. Agents with no dependency
  between them (for example Reviewer and Documentation after Developer) may run in parallel threads; each writes only
  its own result keys, and the Manager applies results in a fixed order so runs stay reproducible.
- **Cancellation.** A cooperative `context.cancel_requested` flag, checked between model calls.
- **Recovery.** Already: a restarted API resumes an approved-but-unfinished run. Extend to any agent via "last DONE event".
- **Checkpoints beyond A.** A second checkpoint after Review for human sign-off before documentation/report.

## 3. Software-engineering agents

| Agent | Responsibility | Reads | Writes | Needs before it can be built |
|---|---|---|---|---|
| Reviewer | Static review of the generated files against the architecture: consistency, forbidden patterns, missing tests, security smells. Findings are structured `{file, line, severity, message}`. | architecture, files | `notes["review"]` (JSON) | Nothing new: reuses `codegen.check_file`/`check_consistency`; model optional for style comments. Safest next agent. |
| Tester | Generate tests, **run them in a sandbox**, report pass/fail per test. | architecture, files | test files (via Workspace), `notes["test_report"]` | A container sandbox: no network, read-only root, CPU/memory/time limits, non-root user. Docker is not installed on the dev machine; running on the host is not acceptable. |
| Documentation | README, API reference, architecture summary from the architecture and the files. | architecture, files | `README.md`, `docs/*.md` (via Workspace) | Nothing new. Deterministic skeleton, model fills prose. |

## 4. Machine-learning engineering agents

Target flow: **Dataset -> Dataset Analysis -> ML Planning -> Experimentation -> Model Evaluation -> Verification -> Engineering Report.**
These are engineering components that operate on data and measured numbers; they are not chat agents. Any number in a
report must come from a recorded run, never from a model's text.

| Agent | Contract | Notes |
|---|---|---|
| Dataset Intelligence | In: a user-supplied CSV (size-capped, read with the standard `csv` module or an approved library). Out: `DatasetProfile` {rows, columns, dtypes, missing %, cardinality, target candidates, leakage suspects, class balance, duplicates}. | Pure computation, deterministic, no model needed. Never loads a file outside the run's data folder. |
| ML Planning | In: profile + requirement. Out: `MLPlan` {task type, target, metric, split strategy, baselines, candidate models, feature steps, risks}. | Rule-based first (task type from target dtype); a model may propose, the validator enforces: metric must fit task type, split must avoid leakage. Approval checkpoint before experiments run. |
| Experimentation | In: MLPlan + data. Out: `ExperimentLog` {runs: params, metrics, seed, duration, artifact hash}. | Executes training code **in the sandbox** with a fixed seed and time/memory limits; records every run, including failures. Needs the sandbox. |
| Model Evaluation | In: ExperimentLog + held-out data. Out: `EvaluationReport` {metrics with intervals, baseline comparison, error slices}. | Recomputes metrics itself; does not trust numbers printed by training code. |
| Verification (roadmap addition) | Re-runs the best experiment from its recorded seed and params and checks the result reproduces within tolerance; checks no test data in training; checks the claim in the report against the log. | The check that turns "a model said it works" into "it reproduced". |
| Engineering Report (roadmap addition) | In: everything above. Out: `report.md` where every number cites an `ExperimentLog`/`EvaluationReport` entry. | Template-driven; a model may phrase prose but cannot introduce numbers (validated by diffing numbers against the log). |

Prerequisites shared by all ML agents: the sandbox (Section 3), a data-handling policy (size cap, local only, no upload),
and a decision on allowed libraries (standard library only versus an approved list such as numpy/scikit-learn installed
in the sandbox image, never on the host). **None of this ML workflow exists yet.**

## 5. Recommended next missions

1. Surface the architecture and the "generated" strategy in the API and approval UI (checkpoint shows the file list the model proposed).
2. Reviewer agent (no new infrastructure needed).
3. Sandbox runner (Docker image, `--network none`, limits) then Tester.
4. Dataset Intelligence and ML Planning (deterministic first).
