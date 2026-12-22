"""The Safety agent: evaluates a proposed action before it happens, and says allow, block or escalate.

It adds to the safety checks AETHER already has; it does not replace them. It *uses* them:
  * the Workspace's path rules (check_relative_path): nothing outside the project folder,
  * the Reviewer's deterministic rules (review_files) for the files involved: forbidden calls and modules, shell=True, hard-coded
    secrets, unsafe deserialisation, disabled TLS verification, SQL built from text, debug servers,
  * the sandbox's command allow-list (ALLOWED_COMMANDS): the Tester may run only those commands.
and it adds what none of them decides: a permission boundary per agent (what each role may do at all).

A request is a safety_check with payload {"action", ...}. Actions: "run_tests" (command), "apply_correction" (paths), "write_files"
(paths), and anything else is judged against the requester's permissions. Findings are structured (severity, rule, path, message,
recommendation); the answer carries `decision`:
  allow     nothing unsafe was found.
  escalate  major findings: the action may proceed only if a person decides so. An escalation is raised to the user.
  block     blocker findings, a command outside the allow-list, a path outside the workspace, or an action the role may not take.
            The requester must not proceed; an escalation is raised to the user, because a blocked action needs a human to decide.
Nothing is executed or modified here.
"""

from aether.bus import Reply, Request
from aether.context import DONE
from aether.reviewer import Finding, review_files
from aether.sandbox import ALLOWED_COMMANDS
from aether.workspace import MAX_FILE_BYTES, Workspace, WorkspaceError, check_relative_path

# What each role may ask to do. Reviewer and Tester never write; only the Developer changes project files; nobody deletes or reaches the network.
PERMISSIONS = {
    "Developer": {"write_files", "apply_correction", "probe_tests"},   # probe_tests: run the project's own tests on the UNCHANGED snapshot to show the model real failures (same checks as run_tests)
    "Reviewer": set(),
    "Tester": {"run_tests"},
    "Documentation": set(),
    "Debugger": set(),   # reads the recorded test output and the working copy; never writes or runs anything
}
BLOCKING_RULES = {"forbidden-call", "forbidden-import", "shell-true", "unsafe-path"}
ESCALATING_RULES = {"hardcoded-secret", "unsafe-deserialisation", "tls-verification-off", "sql-injection-risk", "debug-server"}


def _finding(severity: str, rule: str, path: str, message: str, recommendation: str) -> dict:
    return {"severity": severity, "rule": rule, "path": path, "message": message, "recommendation": recommendation}


class SafetyAgent:
    service = True   # answers requests from other agents; the Manager does not schedule it
    name = "Safety"

    def __init__(self, store):
        self.store = store

    def handle(self, request: Request) -> Reply:
        context, payload, who = request.context, request.message.payload, request.message.sender
        action = str(payload.get("action") or "")
        findings: list[dict] = []

        if action not in PERMISSIONS.get(who, set()):
            findings.append(_finding("blocker", "permission-boundary", "", f"{who} is not allowed to {action or 'take an unnamed action'}.",
                                     "Ask the Manager to delegate this to the agent that owns it."))
        paths = [str(p) for p in payload.get("paths", [])][:50]
        for path in paths:
            try:
                check_relative_path(path)
            except WorkspaceError as error:
                findings.append(_finding("blocker", "unsafe-path", path[:120], f"The path is not safe: {error}", "Use a path inside the project."))
        if action in ("run_tests", "probe_tests"):
            command = tuple(payload.get("command") or ())
            if command not in ALLOWED_COMMANDS:
                findings.append(_finding("blocker", "command-not-allowed", "", f"The command {' '.join(command)[:120] or '(none)'} is not on the sandbox allow-list.",
                                         "Only the allow-listed unittest commands may be run."))
        if payload.get("network") or payload.get("delete") or payload.get("outside_workspace"):
            findings.append(_finding("blocker", "destructive-or-external", "", "The action needs the network, deletes data or reaches outside the project.",
                                     "AETHER's agents may not do this."))

        if not any(f["severity"] == "blocker" and f["rule"] in ("unsafe-path",) for f in findings):
            findings.extend(self._file_findings(request, paths))

        blocking = [f for f in findings if f["severity"] == "blocker"]
        major = [f for f in findings if f["severity"] == "major"]
        decision = "block" if blocking else "escalate" if major else "allow"
        raised = [{"kind": "safety_finding", "summary": f"{f['severity']} {f['rule']}{' in ' + f['path'] if f['path'] else ''}: {f['message']}"[:280],
                   "payload": f, "status": "open"} for f in (blocking + major)[:5]]
        if decision != "allow":
            raised.append({"kind": "escalation",
                           "summary": f"Safety {decision}ed {who}'s {action or 'action'}: {len(blocking)} blocking, {len(major)} major finding(s). A person must decide."[:300],
                           "payload": {"decision": decision, "action": action, "requester": who}, "status": "open"})
        summary = {"allow": f"Allowed: {who}'s {action} has no safety findings",
                   "escalate": f"Escalated: {len(major)} major finding(s) need a person's decision",
                   "block": f"Blocked: {len(blocking)} blocking finding(s)"}[decision]
        return Reply(DONE, summary, {"decision": decision, "action": action, "findings": findings[:20]}, raised=raised, action=f"Check {who}'s {action or 'action'}")

    def _file_findings(self, request: Request, paths: list[str]) -> list[dict]:
        """The Reviewer's rules, applied to the files involved (from the request's attachments, else read from the workspace)."""
        texts = dict(request.attachments.get("texts", {}))
        if not texts:
            root = self.store.workspace_dir(request.context.run_id)
            if root.is_dir():
                workspace = Workspace(root)
                wanted = set(paths) if paths else {f.path for f in request.context.files}
                for record in request.context.files:
                    if record.path not in wanted:
                        continue
                    try:
                        target = workspace.resolve(record.path)
                        if target.is_file() and target.stat().st_size <= MAX_FILE_BYTES:
                            texts[record.path] = target.read_text(encoding="utf-8", errors="replace")
                    except (WorkspaceError, OSError):
                        continue
        if not texts:
            return []
        report = review_files(request.context, texts)
        out = []
        for f in report.findings:
            if f.rule in BLOCKING_RULES:
                out.append(_finding("blocker", f.rule, f.path, f.message, f.recommendation))
            elif f.rule in ESCALATING_RULES:
                out.append(_finding("major", f.rule, f.path, f.message, f.recommendation))
        return out


def guard(bus, action: str, summary: str, texts: dict | None = None, **payload) -> tuple[bool, str]:
    """Ask the Safety agent whether `action` may go ahead. Returns (allowed, reason).

    Without a bus, or when the run has no Safety agent, nothing is asked and the action is allowed (the agent's own checks still
    apply). When Safety is in the run it fails closed: a block, an escalation (a person must decide), a refusal to deliver the
    request, an unanswered or failed check all mean "do not proceed", and the reason says which."""
    from aether.bus import BusError
    if bus is None or not bus.has("Safety"):
        return True, "no Safety agent in this run"
    try:
        reply = bus.request("Safety", "safety_check", summary, {"action": action, **payload}, attachments={"texts": texts or {}})
    except BusError as error:
        return False, f"Safety could not be asked: {error}"
    if reply.status != DONE:
        return False, f"Safety could not evaluate the action: {reply.summary}"
    decision = reply.payload.get("decision")
    if decision == "allow":
        return True, reply.summary
    return False, reply.summary
