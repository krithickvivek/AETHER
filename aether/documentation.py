"""Documentation Agent: writes the project's engineering report from what the other agents really established.

Deterministic: it uses no model and runs nothing. It reads the shared context (requirement, plan, architecture, the
generated files, the Reviewer's findings, the Tester's report, the revision history) and renders Markdown that says what
was built and, just as plainly, what was NOT verified. It never writes into the project's files: the report is kept in the
run's notes (`documentation`), shown by the interface, so the Developer's files stay the Developer's. Claims are limited
to recorded facts; for example it says the tests were not run unless the Tester really executed them.
"""

import json

from aether.agents import Agent, AgentResult
from aether.architect import architecture_from_context
from aether.context import DONE, FAILED, ProjectContext
from aether.reviewer import report_from_json
from aether.tester import load_test_report

NOTES_KEY = "documentation"
SECTIONS_KEY = "documentation_sections"
MAX_CHARS = 60000


def _list(items) -> str:
    return "\n".join(f"- {item}" for item in items) or "- (none recorded)"


def render(context: ProjectContext) -> tuple[str, list[str]]:
    """The Markdown report and the titles of its sections."""
    sections: list[tuple[str, str]] = []
    brief = context.brief
    sections.append(("Request", f"{context.requirement}\n\nDetected features: {', '.join(brief.features) if brief and brief.features else 'none (core steps only)'}."))

    if context.plan:
        steps = "\n".join(f"{n}. **{s.phase}**: {s.description}" for n, s in enumerate(context.plan.steps, 1))
        sections.append(("Plan", f"Produced by {context.plan.planner_name}, {len(context.plan.steps)} steps.\n\n{steps}"))

    spec = architecture_from_context(context)
    if spec is not None:
        body = [spec.summary, "", f"Type: {spec.app_type}; language: {spec.language}; stack: {', '.join(spec.stack) or 'n/a'}; designed by {spec.source or 'unknown'}.", "",
                "Planned files:", _list(f"`{f.path}`: {f.purpose}" for f in spec.files)]
        if spec.entities:
            body += ["", "Data model:", _list(f"{e.name} ({', '.join(e.fields)})" for e in spec.entities)]
        if spec.endpoints:
            body += ["", "Interfaces:", _list(f"`{e.method} {e.path}`: {e.summary}" for e in spec.endpoints)]
        if spec.dependencies:
            body += ["", "Third-party packages (never installed by AETHER):", _list(spec.dependencies)]
        if spec.decisions:
            body += ["", "Design decisions:", _list(f"{d.topic}: {d.choice} ({d.reason})" for d in spec.decisions)]
        sections.append(("Architecture", "\n".join(body)))
    else:
        sections.append(("Architecture", "No architecture was produced for this run (the Developer used a built-in project template)."))

    template = context.notes.get("developer_template")
    sections.append(("Implementation", (f"Template: {template}.\n\n" if template else "") + "Files written by the Developer:\n" + _list(f"`{f.path}` ({f.size:,} bytes)" for f in context.files)))

    review = report_from_json(context.notes.get("review_report"))
    if review is None:
        sections.append(("Review", "The Reviewer did not run for this project."))
    else:
        counts = review.counts()
        lines = [f"Verdict: **{review.verdict}**. {review.files_reviewed} files reviewed: {counts['blocker']} blocker, {counts['major']} major, {counts['minor']} minor.", ""]
        lines += [f"- [{f.severity}] {f.path or 'project'}{f':{f.line}' if f.line else ''}: {f.message} Recommendation: {f.recommendation}" for f in review.findings[:25]]
        if len(review.findings) > 25:
            lines.append(f"- ... and {len(review.findings) - 25} more")
        lines += ["", "Not checked by the review:", _list(review.not_checked)]
        sections.append(("Review", "\n".join(lines)))

    revisions = context.notes.get("revision_count")
    if revisions:
        sections.append(("Revisions", f"The Manager asked the Developer for {revisions} revision cycle(s) after the review. The messages are in the run's communication record."))

    tests = load_test_report(context.notes.get("test_report"))
    if tests is None:
        sections.append(("Testing", "The Tester did not run for this project. The generated tests were not run."))
    else:
        counts = tests.counts()
        executed = tests.status in ("passed", "failed", "error", "timeout", "killed") and bool(tests.sandbox)
        lines = [f"Status: **{tests.status}**. {tests.reason}", ""]
        lines.append(f"Results: {counts['passed']} passed, {counts['failed'] + counts['error']} failed, {counts['skipped']} skipped, {counts['unexecuted']} not run."
                     if executed else "No test was executed, so none of the tests below is claimed to pass.")
        lines += ["", "Tests found:", _list(f"`{t.id}`: {t.outcome}" for t in tests.tests[:40])]
        sections.append(("Testing", "\n".join(lines)))

    limits = ["Generated code was not run on this computer.", "Static review does not prove the project works."]
    if tests is None or not (tests.sandbox and tests.status in ("passed", "failed")):
        limits.append("Behaviour is unverified: no tests were executed in a sandbox.")
    sections.append(("Known limits", _list(limits)))

    text = "# Engineering report\n\n" + "\n\n".join(f"## {title}\n\n{body}" for title, body in sections) + "\n"
    return text[:MAX_CHARS], [title for title, _ in sections]


class DocumentationAgent(Agent):
    """Records the verified engineering work. Writes nothing but its own note."""

    name = "Documentation"
    action = "Write engineering report"
    depends_on = ("Developer", "Reviewer", "Tester")   # the ones present in the run

    def run(self, context: ProjectContext) -> AgentResult:
        if not context.files:
            return AgentResult(FAILED, "There are no generated files to document.")
        text, titles = render(context)
        return AgentResult(DONE, f"{len(titles)} sections, {len(text):,} characters", notes={NOTES_KEY: text, SECTIONS_KEY: json.dumps(titles)})
