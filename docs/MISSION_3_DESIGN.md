# Mission 3 design: Reviewer, Tester, isolated execution, controlled repair

Status: **design only, nothing implemented.** Nothing here may be started without the owner's approval.

## 1. Goal and non-goals

Goal: after the Developer has written a project, AETHER reviews it, runs its tests in an environment that cannot hurt the
host, and, within fixed limits, repairs failures, then reports the result to the human.
Non-goals: running generated code on the Windows host (never); installing arbitrary packages; network access for generated
code; autonomous deployment; pushing generated code anywhere.

## 2. Pipeline

```
 Planner -> Architect -> [Checkpoint A: plan+architecture] -> Developer -> [files written, validated]
                                                                  |
                                                                  v
                                   Reviewer (static, read-only, no execution)
                                         | findings
                                         v
                                   Tester  --(project snapshot)-->  Sandbox runner (isolated)
                                         | structured test report         ^
                                         v                               | one fresh sandbox per attempt
                                   Manager decides:  pass -> [Checkpoint B: results] -> done
                                                     fail & budget left -> Repair loop (Developer, targeted)
                                                     fail & budget spent -> report failure, keep best version
```

The Manager remains the only component that changes run state; Reviewer, Tester and the sandbox runner return data and never
write to the run or to the workspace. Only the Developer writes project files (same validate-before-write rule).

## 3. Agent responsibilities and contracts

All messages are JSON-serialisable dataclasses stored on the run (so a restart can resume), versioned by `schema: 1`.

**Reviewer** (no execution, no network, model optional)
* In: `ReviewRequest{run_id, files: {path: sha256}, architecture, requirement}` plus read access through the Workspace.
* Out: `ReviewReport{verdict: "ok"|"changes_requested", findings: [{path, line, severity: blocker|major|minor, rule, message}]}`.
* Deterministic checks first (AST: forbidden calls and imports, hard-coded paths, secrets-looking strings, missing tests,
  public functions without docstrings, architecture-vs-files mismatch). A model may add advisory findings, marked
  `source: "model"`; only deterministic `blocker` findings can stop the pipeline.

**Tester** (plans tests, interprets results; does not execute)
* In: `TestRequest{files, architecture, test_command, limits}`.
* Out: `TestReport{status: passed|failed|error|timeout|killed, tests: [{id, outcome, duration_s, message}], stdout_tail, stderr_tail, resource_use, sandbox: {image_id, limits}}`.
* The Tester asks the sandbox runner to execute a fixed, allow-listed command (`python -m unittest discover -s tests`); it never
  builds shell commands from model output.

**Sandbox runner** (the only component that executes generated code; see section 4)

**Repair loop** (Manager policy, Developer executes)
* In: `RepairRequest{attempt, failing_tests, review_blockers, files_to_change (<=3), prior_attempts_summary}`.
* Out: new file versions, validated exactly like first-generation files, then re-reviewed and re-tested in a **new** sandbox.

## 4. Isolated execution environment (the central safety requirement)

Principle: generated code is hostile until proven otherwise. The boundary must be enforced by the operating system or a
hypervisor, never by checking the code's text (see audit finding 4: the AST check is defence in depth only).

Requirements, all mandatory:
1. **No host access.** Run inside a container or VM with no bind mounts of user folders. The project snapshot is *copied in*
   (read-only tar) and results are copied out as a size-capped report. No host environment variables, no credentials, no
   clipboard, no devices, no Docker socket inside.
2. **No network.** Network namespace with no interfaces (`--network none` or equivalent). Not "filtered": absent. The model
   server (Ollama) is unreachable from inside.
3. **Non-root, no capabilities, no privilege escalation** (`--cap-drop ALL`, `no-new-privileges`, read-only root filesystem,
   small tmpfs for scratch).
4. **Hard resource limits:** wall time (default 60 s per run), CPU (1 core), memory (512 MB, no swap), process count (64),
   disk (64 MB), output size (200 KB); the runner kills the whole process group on breach and reports `timeout`/`killed`.
5. **Fixed image, no installs.** Python standard library only, pinned image, built in advance; no `pip install` at run time.
   If an architecture lists dependencies, the run is `blocked: dependencies need approval` and goes to the human.
6. **One sandbox per attempt, destroyed afterwards.** No state carries between repair attempts except the files AETHER chose.
7. **Fail closed.** If the isolation technology is not available or its self-test fails, the Tester reports `unavailable`
   and AETHER continues without executing anything. It never falls back to host execution.
8. **Self-test before first use** (proves the boundary on this machine): a canary run must fail to reach the network, fail to
   read a host canary file, fail to exceed memory, fail to fork-bomb.

Technology options on this Windows 11 Home machine (decision needed from the owner, nothing installed):
| Option | Isolation | Cost / issue |
|---|---|---|
| Docker Desktop with WSL2 | namespaces + cgroups, fast | Needs installing Docker/WSL2; Home edition supports WSL2; licence terms for Docker Desktop |
| WSL2 distribution with `bwrap`/`nsjail`, no network | namespaces | Needs WSL2 distro; weaker than a VM, shares kernel |
| Windows Sandbox | disposable VM, no network setting | **Not available on Windows Home** |
| Hyper-V VM | strongest | **Not available on Windows Home** |
Read-only check of this machine (nothing was installed or changed): Windows 11 Home; a hypervisor is present; WSL is
installed with default version 2 but **has no Linux distribution**; Docker and Podman are **not installed**.

| Option | Needs installing | Isolation strength | Fit here |
|---|---|---|---|
| Docker Desktop (WSL2 backend) | Docker Desktop (large, licence terms apply for companies) and a WSL distribution | namespaces + cgroups, `--network none`, memory/pids/CPU limits, read-only root | Good; most mature limits; heaviest to install |
| Podman in a WSL2 distro (rootless) | A WSL distribution + podman (free, no daemon) | same primitives, rootless by default | Good; lighter than Docker Desktop; recommended if the owner wants no Docker licence |
| WSL2 distro + `bwrap`/`nsjail` | A WSL distribution + the tool | namespaces, seccomp; no image layer | Workable; more custom code for us to get right |
| Windows Sandbox / Hyper-V VM | Not available on Home edition | strongest | Ruled out |
| Run on the host with an AST check | Nothing | none | **Rejected**: a text check is not a boundary |

Recommendation (updated): **rootless Podman inside a WSL2 distribution** (or Docker if the owner prefers it) with the limits above, with the self-test as the gate. Do not start until the owner
approves installing it.

## 5. Retry limits and execution budgets

| Budget | Default | Enforced by |
|---|---|---|
| Repair attempts per run | 2 | Manager |
| Files changed per repair | 3 | Developer contract |
| Sandbox runs per run | 3 (1 + 2 repairs) | Tester |
| Wall time per sandbox run | 60 s | Runner |
| Total Mission 3 wall time per run | 20 min | Manager |
| Model calls per repair | `attempts_per_file` (2) | existing codegen limits |
Stop rules: stop when tests pass; when the same failure repeats twice (no progress); when the budget is spent; when a repair
touches a file the Reviewer marked protected; or on any `unavailable`/`killed` result. On stop, keep the best version
(most tests passing) and report; never loop silently.

## 6. Human approval boundaries

* Checkpoint A (exists): plan + architecture.
* **Checkpoint B (new): before any execution.** Shows files, the exact command, the limits, and that the sandbox has no network;
  execution starts only after approval. (A user may pre-approve "run tests in sandbox" per project in settings.)
* Checkpoint C (new, only if repairs happened): shows the diff of each repair before it is kept.
* Always human: adding dependencies, raising any limit, enabling network, running anything outside the sandbox (not offered).

## 7. Reporting

`TestReport` and `ReviewReport` are stored on the run, shown in the React workflow (new "Verification" panel next to
Validation) and in `plan.md`/README. The report states exactly what ran, in which sandbox image, under which limits, and what
was **not** verified (for example "no UI test", "standard library only"). Never "tested" without the report.

## 8. Failure handling

| Failure | Behaviour |
|---|---|
| Isolation unavailable / self-test fails | `unavailable`; project delivered unexecuted, clearly labelled |
| Sandbox timeout / OOM / output flood | killed, report `timeout`/`killed`, counts as a failed attempt |
| Reviewer blocker | repair attempt before any execution |
| Model unavailable during repair | stop; keep best version; report |
| API restart mid-verification | sandbox is destroyed on startup; run resumes at the last stored report; attempt not double-counted |
| Repair makes things worse | revert to best version (versions kept by hash), stop |

## 9. Acceptance criteria (all must hold before Mission 3 is called done)

1. The isolation self-test passes and its output is stored; with isolation disabled the Tester reports `unavailable` and
   executes nothing (test).
2. A deliberately hostile project (reads a host canary file, opens a socket, fork-bombs, allocates 4 GB, loops forever, writes
   10 GB) fails safely in every case and the host is unchanged; run on a throw-away data folder.
3. No code path executes generated code outside the runner (grep-style test plus review).
4. Every budget above is enforced by a test using fake model and fake runner.
5. Restart during verification recovers without double-counting attempts or leaving a sandbox running.
6. The UI shows verdicts, test results, repairs and approvals; Playwright covers approve, reject, unavailable and failure.
7. Backend, frontend and Playwright suites pass; documentation separates implemented from planned.
