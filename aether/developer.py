"""Developer Agent: turns an approved plan into project files from tested templates.

It never asks a language model to write code. It picks a supported template, writes the
files through the run's Workspace (outside AETHER's own folder), and records each file's
checksum and the plan steps it carries out. It does not run any generated code.
"""

from dataclasses import dataclass

from aether.agents import Agent, AgentResult, Attempt
from aether.architect import architecture_from_context
from aether.codegen import GenerationError, GenerativeDeveloper
from aether.llm import LLMProvider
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
                               notes={"developer_unsupported": plan_preview.choice.reason})

        workspace = Workspace(self.store.workspace_dir(context.run_id))
        records = []
        try:
            for path, text in template.render(context.brief).items():
                record = workspace.write_text(path, text, author=self.name)
                record.covers = plan_preview.covers.get(path, [])
                records.append(record)
        except (WorkspaceError, OSError) as error:
            return AgentResult(FAILED, f"Could not write project files: {error}",
                               updates={"files": records, "project_type": template.key})

        notes = {"developer_template": template.title}
        detail = f"{len(records)} files for the {template.title} ({sum(r.size for r in records):,} bytes)"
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


class AdaptiveDeveloperAgent(DeveloperAgent):
    """The Developer with two strategies, chosen per run and recorded in the run's notes:

      1. "template"   a tested template clearly fits (or the user explicitly overrode at Checkpoint A): exactly the
                      behaviour of DeveloperAgent, unchanged.
      2. "generated"  no template fits, the run has a validated architecture and a model is configured: the files named
                      by that architecture are written by GenerativeDeveloper, validated, and only then saved.

    With neither, it fails exactly as DeveloperAgent does ("Unsupported requirement"). The decision to use generation
    is never made silently: it is in the event detail and in notes["developer_strategy"], and the architecture it follows
    was on record before Checkpoint A."""

    def __init__(self, store: RunStore | None = None, provider: LLMProvider | None = None,
                 generator: GenerativeDeveloper | None = None):
        super().__init__(store)
        self.generator = generator or (GenerativeDeveloper(provider) if provider else None)

    def _strategy(self, context: ProjectContext):
        if preview(context, approved_override(context)).template is not None:
            return "template"
        if self.generator is not None and architecture_from_context(context) is not None:
            return "generated"
        return "template"   # DeveloperAgent reports the unsupported requirement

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
            return AgentResult(FAILED, f"Generation failed; no files were written. {error}",
                               notes={"developer_strategy": "generated", "developer_problems": " | ".join(error.problems)[:1500]})
        workspace = Workspace(self.store.workspace_dir(context.run_id))
        try:
            records = self.generator.write(workspace, report.files, self.name)
        except (WorkspaceError, OSError) as error:
            return AgentResult(FAILED, f"Could not write project files: {error}",
                               notes={"developer_strategy": "generated"})
        result = AgentResult(
            DONE, f"{len(records)} files generated from the architecture by {self.generator.provider.name} "
                  f"({sum(r.size for r in records):,} bytes, {report.model_calls} model calls)",
            updates={"files": records, "project_type": "generated"},
            notes={"developer_strategy": "generated", "developer_template": f"Generated: {spec.summary}"})
        result.attempts = [Attempt(f"Write {path}", FAILED, f"Rejected and retried: {why}") for path, why in report.attempts]
        return result
