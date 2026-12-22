"""A labelled demonstration of the Reviewer -> Developer correction loop, using the real agents and the real message bus.

Nothing here writes a message. The loop is: the Reviewer finds a file that no longer matches what the Developer wrote
(rule file-modified), asks the Developer directly to correct it (correction_request), the Developer restores the file
from the template after asking Safety, and the Reviewer re-reviews. In a normal run nothing damages a file between those
steps, so the loop rarely appears. For a demonstration the owner asks, at approval, for one real fault to be introduced:
this agent appends one line to the generated README.md in the run's own workspace (never anywhere else), as a faulty
edit by something else would. It is a separate, visibly named step ("Demonstration"), and the run carries the note
`demonstration=correction_loop`, so it can never be mistaken for an organic run.

Available only for a template project with verification on (the Reviewer must run; the Developer can only restore
template files, and says so when it cannot).
"""

from aether.agents import Agent, AgentResult
from aether.context import DONE, FAILED, ProjectContext, RunStore
from aether.workspace import Workspace, WorkspaceError

DEMO_KEY = "demonstration"          # notes key
CORRECTION_LOOP = "correction_loop"
TARGET = "README.md"
MARK = "\n<!-- demonstration: edited on purpose so the Reviewer can find it -->\n"


class DemonstrationAgent(Agent):
    name = "Demonstration"
    action = "Introduce one fault on purpose (demonstration)"

    def __init__(self, store: RunStore | None = None):
        self.store = store or RunStore()

    def preview(self, context: ProjectContext) -> str:
        return f"Append one line to {TARGET} in this run's workspace so the Reviewer finds a real fault. Nothing else is touched."

    def run(self, context: ProjectContext) -> AgentResult:
        if not any(r.path == TARGET for r in context.files):
            return AgentResult(FAILED, f"The project has no {TARGET}, so the demonstration cannot introduce its fault.")
        try:
            target = Workspace(self.store.workspace_dir(context.run_id)).resolve(TARGET)
            text = target.read_text(encoding="utf-8")
            if MARK not in text:   # idempotent: a resumed run does not damage the file twice
                target.write_text(text + MARK, encoding="utf-8")
        except (WorkspaceError, OSError) as error:
            return AgentResult(FAILED, f"The demonstration could not introduce its fault: {error}")
        return AgentResult(DONE, f"Demonstration: appended one line to {TARGET} on purpose. The Reviewer should now find it and ask the Developer to correct it.")
