"""What happens to a message the person posts to a project (Mission 2.7): it goes to the Manager, and the Manager does one of three real things.

  1. A question about where the project stands ("status", "what happened", "any update") is answered from the project's own stored runs, nothing else.
  2. Anything else is a request. It is handed to the same planning flow as POST /runs, inside this project (`start_planning` with the project's id):
     understanding, capability check, snapshot pin, Manager, Planner and Checkpoint A. The agents' own messages then appear in the project's rooms
     because they are recorded in that task's run. Nothing is simulated here.
  3. A request AETHER cannot start (unclear, not software engineering, too many jobs) is refused, and the refusal is recorded as the Manager's reply.

The message and the Manager's reply are written to the project's conversation either way, so reopening the project restores them. This module never
writes a reply on behalf of an agent."""

import re

from aether.config import planner_setting
from aether.context import RunStore
from aether.conversation import MANAGER, MANAGER_REPLY, USER, USER_MESSAGE, ConversationStore, Entry, clean_text
from aether.projects import ProjectStore
from aether_api.jobs import AdmissionError, ClarificationNeeded, JobRegistry, OutOfScope
from aether_api.planning import start_planning

_STATUS = re.compile(r"\b(?:status|progress|update|what(?:'s| is| has)? (?:happening|happened|going on|done)|where (?:are|is)|how(?:'s| is) it going|state of)\b", re.I)


def is_status_question(text: str) -> bool:
    return (bool(_STATUS.search(text)) and len(text.split()) <= 12) or bool(re.fullmatch(r"\s*(?:status|progress|update)\s*[?.!]*\s*", text, re.I))


def status_reply(projects: ProjectStore, runs: RunStore, project_id: str) -> str:
    project = projects.load(project_id)
    lines = []
    for index, run_id in enumerate(project.task_ids, 1):
        try:
            context = runs.load(run_id)
        except (OSError, ValueError):
            lines.append(f"task {index}: could not be read")
            continue
        lines.append(f"task {index} “{context.requirement[:60]}”: {context.status}, {len(context.events)} recorded event(s), {len(context.files)} file(s)")
    if not lines:
        return "This project has no tasks yet. Ask for something and I will start one."
    return f"{project.name} has {len(lines)} task(s). " + "; ".join(lines[-5:]) + "."


def post_message(jobs: JobRegistry, root, project_id: str, text: str, room: str, provider=None, understanding_provider=None) -> tuple[Entry, Entry]:
    text = clean_text(text)
    projects, runs = ProjectStore(root), RunStore(root)
    store = ConversationStore(projects)
    projects.load(project_id)   # unknown or damaged project: nothing is recorded
    posted = store.append(project_id, room, USER, MANAGER, USER_MESSAGE, text, status="sent")
    if is_status_question(text):
        reply = store.append(project_id, room, MANAGER, USER, MANAGER_REPLY, status_reply(projects, runs, project_id), status="answered", reply_to=posted.id)
        return posted, reply
    try:
        planner = planner_setting()
    except ValueError:
        planner = "rule"
    try:
        job, _replayed, assignment = start_planning(jobs, root, text, planner, None, "template", provider, project_id, False, understanding_provider)
    except ClarificationNeeded as error:
        questions = " ".join((error.details or {}).get("questions", []))
        reply = store.append(project_id, room, MANAGER, USER, MANAGER_REPLY, f"I could not tell what to do with that, so I started nothing. {questions}".strip(),
                             status="refused", reply_to=posted.id, payload={"code": error.code})
    except OutOfScope:
        reply = store.append(project_id, room, MANAGER, USER, MANAGER_REPLY, "That is not a software-engineering request, so I started nothing.", status="refused",
                             reply_to=posted.id, payload={"code": "out_of_scope"})
    except AdmissionError as error:
        reply = store.append(project_id, room, MANAGER, USER, MANAGER_REPLY, f"I could not start that now: {error}", status="refused", reply_to=posted.id,
                             payload={"code": error.code})
    else:
        number = "" if assignment is None else f" {assignment.sequence}"
        where = f"(run {job.run_id})" if job.run_id else "(its run id will appear once planning has saved it)"
        reply = store.append(project_id, room, MANAGER, USER, MANAGER_REPLY,
                             f"Started task{number} for this project {where}. It will stop at Checkpoint A for your decision before anything is built or changed; "
                             "the agents' messages appear in the rooms as they are recorded.", run_id=job.run_id, job_id=job.job_id, status="started", reply_to=posted.id)
    return posted, reply
