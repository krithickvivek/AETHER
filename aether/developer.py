"""Developer Agent: turns an approved plan into project files from tested templates.

It never asks a language model to write code. It picks a supported template, writes the
files through the run's Workspace (outside AETHER's own folder), and records each file's
checksum and the plan steps it carries out. It does not run any generated code.
"""

import json
from dataclasses import dataclass

from aether.agents import Agent, AgentResult, Attempt
from aether.architect import architecture_from_context
from aether.bus import BusError
from aether.codegen import GenerationError, GenerativeDeveloper
from aether.llm import LLMProvider
from aether.safety import guard
from aether.context import APPROVED, DONE, FAILED, ProjectContext, RunStore
from aether.templates import TEMPLATES, ProjectTemplate, TemplateChoice, choose_template, map_coverage
from aether.workspace import Workspace, WorkspaceError


@dataclass
class DevelopmentPreview:
    """What the Developer would generate, shown at Checkpoint A before anything is written."""

    choice: TemplateChoice
    files: list[str]
    covers: dict[str, list[int]]
    uncovered_steps: list[int]

    @property
    def template(self) -> ProjectTemplate | None:
        return self.choice.template

    def summary(self) -> str:
        if self.template is None:
            return self.choice.reason
        text = f"{self.template.title}: {len(self.files)} files planned"
        if self.choice.unsupported:
            text += f"; not covered: {', '.join(self.choice.unsupported)}"
        return text


def approved_override(context: ProjectContext) -> str | None:
    """The template the user explicitly chose when approving Checkpoint A, if any."""
    for approval in reversed(context.approvals):
        if approval.checkpoint == DeveloperAgent.checkpoint and approval.decision == APPROVED:
            return approval.choice or None
    return None


def preview(context: ProjectContext, override: str | None = None) -> DevelopmentPreview:
    choice = choose_template(context.brief, override)
    if choice.template is None or context.plan is None:
        return DevelopmentPreview(choice, [], {}, [])
    covers, uncovered = map_coverage(context.plan, choice.template)
    return DevelopmentPreview(choice, [f.path for f in choice.template.files], covers, uncovered)


class DeveloperAgent(Agent):
    name = "Developer"
    action = "Generate project files"
    checkpoint = "A"
    checkpoint_title = "Approve the plan before files are generated"
    depends_on = ("Planner", "Architect")   # the Architect only when the run has one

    def __init__(self, store: RunStore | None = None):
        self.store = store or RunStore()

    def preview(self, context: ProjectContext) -> str:
        return preview(context).summary()

    def run(self, context: ProjectContext) -> AgentResult:
        if context.brief is None or context.plan is None:
            return AgentResult(FAILED, "There is no approved plan to build from.")
        override = approved_override(context)
        plan_preview = preview(context, override)  # without an override, only a clearly fitting template is used
        template = plan_preview.template
        if template is None:
            supported = ", ".join(t.title for t in TEMPLATES)
            return AgentResult(FAILED, f"Unsupported requirement: no template fits it. Supported: {supported}.",
                               notes={"developer_unsupported": plan_preview.choice.reason},
                               raised=[{"kind": "clarification_request", "summary": "No project template fits this requirement. Rephrase it, or choose a template at the checkpoint.",
                                        "payload": {"supported": [t.title for t in TEMPLATES], "reason": plan_preview.choice.reason}}])

        rendered = template.render(context.brief)
        informed = self._ask_context(context)
        allowed, why = guard(self.bus, "write_files", f"Write {len(rendered)} template file(s)", rendered, paths=sorted(rendered))
        if not allowed:
            return AgentResult(FAILED, f"Safety did not allow the files to be written: {why}", notes={"developer_safety": why})
        workspace = Workspace(self.store.workspace_dir(context.run_id))
        records = []
        try:
            for path, text in rendered.items():
                record = workspace.write_text(path, text, author=self.name)
                record.covers = plan_preview.covers.get(path, [])
                records.append(record)
        except (WorkspaceError, OSError) as error:
            return AgentResult(FAILED, f"Could not write project files: {error}",
                               updates={"files": records, "project_type": template.key})

        notes = {"developer_template": template.title, **informed}
        detail = f"{len(records)} files for the {template.title} ({sum(r.size for r in records):,} bytes)"
        if informed:
            detail += f"; {informed['context_summary']}"
        self._request_review(records)
        if override:
            notes["developer_override"] = (f"The user explicitly chose the {template.title} template at Checkpoint A, "
                                           "although it does not fully fit the requirement.")
            detail += "; built by explicit override"
        if plan_preview.choice.unsupported:
            notes["developer_unsupported"] = ", ".join(plan_preview.choice.unsupported)
            detail += f"; not covered: {notes['developer_unsupported']}"
        if plan_preview.uncovered_steps:
            notes["developer_uncovered_steps"] = ", ".join(map(str, plan_preview.uncovered_steps))
            detail += f"; plan steps without a file: {notes['developer_uncovered_steps']}"
        return AgentResult(DONE, detail, updates={"files": records, "project_type": template.key}, notes=notes)

    REVISABLE_RULES = ("file-missing", "file-modified")

    # -- direct communication (aether.bus). Every call is optional: with no bus, or no such agent in the run, the Developer works alone.
    def _ask_context(self, context: ProjectContext) -> dict:
        """Ask the Context agent for the task's context (which asks Memory in turn). The answer is recorded in the run's notes with
        its message references. It informs the record and the Documentation; template output itself does not change with it."""
        bus = self.bus
        if bus is None or not bus.has("Context"):
            return {}
        try:
            reply = bus.request("Context", "info_request", f"Context for building: {context.requirement[:100]}", {"task": context.requirement[:200], "want": ["plan", "memory"]})
        except BusError:
            return {}
        if reply.status != "done":
            return {}
        package = reply.payload.get("package", {})
        memories = package.get("memories", [])
        return {"context_package": json.dumps({"memories": [{"id": m["id"], "title": m["title"], "run": m.get("provenance", {}).get("run_id")} for m in memories],
                                               "missing": package.get("missing", []), "request": reply.request_id, "response": reply.response_id}),
                "context_summary": f"informed by {len(memories)} stored memor{'y' if len(memories) == 1 else 'ies'}" if memories else "no stored memory applied"}

    def _request_review(self, records) -> None:
        """Tell the Reviewer directly which files are ready (it reads this from its inbox when it starts)."""
        bus = self.bus
        if bus is None or not bus.has("Reviewer"):
            return
        try:
            bus.notify("Reviewer", "review_request", f"{len(records)} file(s) are ready for review", {"files": [r.path for r in records][:40]})
        except BusError:
            pass

    def handle(self, request) -> "Reply":
        """Answer a correction_request sent directly by the Reviewer: ask Safety, then restore what can be restored without guessing.
        The files change only through the returned updates, which the bus applies."""
        from aether.bus import Reply
        rows = list(request.message.payload.get("findings", []))
        paths = sorted({str(r.get("path", "")) for r in rows if r.get("path")})
        allowed, why = guard(request.bus, "apply_correction", f"Restore {len(paths)} file(s) the Reviewer flagged", paths=paths)
        if not allowed:
            return Reply("declined", f"Not corrected: {why}", {"reason": why}, action="Decline a correction")
        result = self.revise(request.context, rows)
        if result.status != DONE:
            return Reply("declined", result.detail, {"reason": result.detail}, action="Decline a correction")
        return Reply(DONE, result.detail, {"files": result.notes.get("revised_files", "")}, updates=result.updates, notes=result.notes, action="Correct reviewed files")

    def revise(self, context: ProjectContext, findings: list[dict]) -> AgentResult:
        """Correct what the Reviewer found, when that can be done without guessing. Called only by the Manager, with the
        findings as concrete tasks.

        What it can do: put back a template file that is missing or no longer matches what the Developer wrote (rules
        file-missing and file-modified). Everything else (a defect in model-written code, a design problem) is declined
        with the reason, so the finding stays open for the human instead of being "fixed" by a guess."""
        wanted = sorted({f.get("path", "") for f in findings if f.get("rule") in self.REVISABLE_RULES and f.get("path")})
        if not wanted:
            return AgentResult(FAILED, "None of these findings can be corrected automatically; they need a person or a new run.")
        if context.brief is None or context.plan is None or architecture_from_context(context) is not None:
            return AgentResult(FAILED, "Revision is only available for template projects; model-written projects are not revised automatically.")
        template = preview(context, approved_override(context)).template
        if template is None or (context.project_type and context.project_type != template.key):
            return AgentResult(FAILED, "The template this project was built from could not be identified.")
        rendered = template.render(context.brief)
        workspace = Workspace(self.store.workspace_dir(context.run_id))
        records = {r.path: r for r in context.files}
        restored = []
        try:
            for path in wanted:
                if path not in rendered:
                    continue
                record = workspace.write_text(path, rendered[path], author=self.name)
                record.covers = records[path].covers if path in records else []
                records[path] = record
                restored.append(path)
        except (WorkspaceError, OSError) as error:
            return AgentResult(FAILED, f"Could not write the corrected files: {error}")
        if not restored:
            return AgentResult(FAILED, "The flagged files are not part of the template, so they were left alone.")
        return AgentResult(DONE, f"Restored {len(restored)} file(s) from the template: {', '.join(restored)}", updates={"files": list(records.values())},
                           notes={"revised_files": ", ".join(restored)})


VALIDATION_KEY = "developer_validation"          # notes key: JSON describing what was checked and what was rejected
STRATEGY_REQUESTED_KEY = "strategy_requested"    # notes key: "template" or "generated", recorded when the user approves


class AdaptiveDeveloperAgent(DeveloperAgent):
    """The Developer with two strategies, chosen per run and recorded in the run's notes:

      "template"   a tested template clearly fits (or the user explicitly overrode at Checkpoint A): exactly the behaviour
                   of DeveloperAgent, unchanged.
      "generated"  the files named by the run's validated architecture are written by GenerativeDeveloper, validated, and
                   only then saved (nothing is written if any check fails).

    Which one runs: if the user asked for one when approving (notes["strategy_requested"]) that is used; otherwise a fitting
    template wins and generation is used only when no template fits. If generation was requested or chosen and fails, and a
    template fits, the template is built instead as a recorded fallback (the failed attempt and its reasons are in the
    activity log and in notes); with no fitting template the run fails and nothing was written.
    With neither strategy possible it fails exactly as DeveloperAgent does ("Unsupported requirement")."""

    def __init__(self, store: RunStore | None = None, provider: LLMProvider | None = None,
                 generator: GenerativeDeveloper | None = None, progress=None):
        super().__init__(store)
        self.progress = progress   # optional callable(dict): per-file generation progress, set by the API job
        self.generator = generator or (GenerativeDeveloper(provider) if provider else None)
        if self.generator is not None and self.generator.on_progress is None:
            self.generator.on_progress = self._forward_progress

    def _forward_progress(self, event: dict) -> None:
        if self.progress is not None:
            self.progress(event)

    def _template_fits(self, context: ProjectContext) -> bool:
        return preview(context, approved_override(context)).template is not None

    def _strategy(self, context: ProjectContext) -> str:
        generation_possible = self.generator is not None and architecture_from_context(context) is not None
        requested = context.notes.get(STRATEGY_REQUESTED_KEY)
        if approved_override(context):
            return "template"
        if requested == "generated" and generation_possible:
            return "generated"
        if requested == "template" or self._template_fits(context):
            return "template"
        return "generated" if generation_possible else "template"   # "template" then reports the unsupported requirement

    def preview(self, context: ProjectContext) -> str:
        if self._strategy(context) == "generated":
            spec = architecture_from_context(context)
            return f"Generated from the {spec.app_type.replace('_', ' ')} architecture: {len(spec.files)} files planned"
        return super().preview(context)

    def run(self, context: ProjectContext) -> AgentResult:
        if context.brief is None or context.plan is None:
            return AgentResult(FAILED, "There is no approved plan to build from.")
        if self._strategy(context) == "template":
            result = super().run(context)
            result.notes.setdefault("developer_strategy", "template")
            return result

        spec = architecture_from_context(context)
        try:
            report = self.generator.generate(context.brief, spec)
        except GenerationError as error:
            return self._after_failed_generation(context, error)
        workspace = Workspace(self.store.workspace_dir(context.run_id))
        try:
            records = self.generator.write(workspace, report.files, self.name)
        except (WorkspaceError, OSError) as error:
            return AgentResult(FAILED, f"Could not write project files: {error}",
                               notes={"developer_strategy": "generated"})
        model = self.generator.provider.name
        validation = {"status": "passed", "model": model, "model_calls": report.model_calls, "files_checked": len(records),
                      "consistency": "passed", "rejected_attempts": [{"path": p, "reason": r} for p, r in report.attempts],
                      "tokens_per_second": getattr(self.generator.provider, "tokens_per_second", lambda: None)()}
        result = AgentResult(
            DONE, f"{len(records)} files generated from the architecture by {model} "
                  f"({sum(r.size for r in records):,} bytes, {report.model_calls} model calls)",
            updates={"files": records, "project_type": "generated"},
            notes={"developer_strategy": "generated", "developer_template": f"Generated: {spec.summary}",
                   VALIDATION_KEY: json.dumps(validation)})
        result.attempts = [Attempt(f"Write {path}", FAILED, f"Rejected and retried: {why}") for path, why in report.attempts]
        return result

    def _after_failed_generation(self, context: ProjectContext, error: GenerationError) -> AgentResult:
        validation = {"status": "failed", "model": self.generator.provider.name, "problems": error.problems[:10],
                      "rejected_attempts": [{"path": p, "reason": r} for p, r in error.attempts]}
        attempts = [Attempt(f"Write {path}", FAILED, f"Rejected and retried: {why}") for path, why in error.attempts]
        notes = {VALIDATION_KEY: json.dumps(validation), "developer_problems": " | ".join(error.problems)[:1500]}
        if self._template_fits(context):
            # Nothing was written by the failed generation, so the template starts from an empty workspace.
            result = super().run(context)
            result.notes.update(notes)
            result.notes["developer_strategy"] = "template (fallback after failed generation)"
            result.attempts = attempts + [Attempt("Generate the project with the language model", FAILED,
                                                  f"{error} A tested template was built instead.")] + result.attempts
            if result.status == DONE:
                result.detail += "; template used because generation failed"
            return result
        notes["developer_strategy"] = "generated"
        return AgentResult(FAILED, f"Generation failed; no files were written. {error}", notes=notes,
                           attempts=attempts)
