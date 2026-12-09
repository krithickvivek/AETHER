"""The Context agent: prepares the task-specific context another agent asked for.

It does not own the shared ProjectContext (the Manager does) and it does not store knowledge (Memory does). It answers an
info_request by assembling a small package from what the run already holds, and by asking the Memory agent, directly, for stored
knowledge that is relevant. It says what it could not find, so the requester knows what is missing instead of guessing.

Package: the requirement and features, the plan steps that matter, the architecture summary, the files that carry those steps
(path, size, plan steps covered, never their content), open review findings, relevant memories with their provenance, and `missing`.
Asking twice for the same thing is answered from the first answer by the bus (no duplicate work).
"""

from aether.architect import architecture_from_context
from aether.bus import BusError, Reply, Request
from aether.context import DONE
from aether.reviewer import NOTES_KEY as REVIEW_KEY, report_from_json

MAX_FILES = 12


class ContextAgent:
    service = True   # answers requests from other agents; the Manager does not schedule it
    name = "Context"

    def handle(self, request: Request) -> Reply:
        context, payload, bus = request.context, request.message.payload, request.bus
        task = str(payload.get("task") or "").strip()
        want = [str(w) for w in (payload.get("want") or ["files", "plan", "memory"])]
        missing: list[str] = []
        package: dict = {"requirement": context.requirement[:300], "features": list(context.brief.features) if context.brief else []}
        refs: dict = {}

        if "plan" in want:
            if context.plan is None:
                missing.append("plan")
            else:
                steps = [{"number": i + 1, "phase": st.phase, "description": st.description[:120]} for i, st in enumerate(context.plan.steps)][:20]
                package["plan_steps"] = steps
        spec = architecture_from_context(context)
        if "architecture" in want or "plan" in want:
            if spec is None:
                if "architecture" in want:
                    missing.append("architecture")
            else:
                package["architecture"] = spec.summary[:300]

        if "files" in want:
            words = set(task.lower().replace("/", " ").replace(".", " ").split())
            files = [{"path": f.path, "size": f.size, "covers": f.covers} for f in context.files]
            relevant = [f for f in files if words & set(f["path"].lower().replace("/", " ").replace(".", " ").replace("_", " ").split())] if words else []
            package["files"] = (relevant or files)[:MAX_FILES]
            package["files_selected_by"] = "matching the task" if relevant else "all files (nothing in the task singled any out)"
            if not files:
                missing.append("files")

        if "findings" in want:
            report = report_from_json(context.notes.get(REVIEW_KEY))
            if report is None:
                missing.append("review")
            else:
                package["findings"] = [{"severity": f.severity, "rule": f.rule, "path": f.path} for f in report.findings
                                       if f.severity in ("blocker", "major")][:10]

        if "memory" in want:
            if bus.has("Memory"):
                try:
                    answer = bus.request("Memory", "info_request", f"Stored knowledge relevant to: {(task or context.requirement)[:120]}",
                                         {"op": "retrieve", "query": f"{task} {context.requirement}", "features": package["features"]})
                except BusError as error:
                    missing.append(f"memory ({error})")
                else:
                    if answer.status == DONE:
                        package["memories"] = answer.payload.get("memories", [])
                        refs = {"messages": [i for i in (answer.request_id, answer.response_id) if i is not None]}
                    else:
                        missing.append(f"memory ({answer.summary})")
            else:
                missing.append("memory (the Memory agent is not in this run)")

        package["missing"] = missing
        found = len(package.get("memories", []))
        parts = ([f"{len(package['files'])} file(s)"] if "files" in package else []) + [f"{found} memor{'y' if found == 1 else 'ies'}"]
        summary = (f"Context ready: {', '.join(parts)}"
                   + (f"; missing: {', '.join(missing)}" if missing else ""))
        return Reply(DONE, summary, {"package": package}, refs, action="Prepare a context package")
