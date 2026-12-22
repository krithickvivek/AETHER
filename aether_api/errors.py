"""One error shape for every failure: {"error": {"code": ..., "message": ..., "details": ...}}.

Rules: messages never contain tracebacks, secrets or absolute paths (text from saved data is passed through
scrub()); domain results such as a failed or cancelled run are normal run state, not API errors. An unexpected
exception is a generic 500 and is logged by the server, not sent to the client.
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from aether.ingestion import IngestionError, SnapshotError, SnapshotNotFound
from aether.conversation import ConversationError
from aether.engineering import EngineeringError
from aether.projects import ProjectNotFound, ProjectUnreadable
from aether_api import repository as repo
from aether_api.decisions import DemonstrationUnavailable, InvalidStrategy, NeedsClarification, NoExecutableRoute, NoTemplateFits, NotWaitingForApproval, OverrideNotAcknowledged
from aether_api.jobs import (
    AdmissionError, IdempotencyKeyReused, JobNotFound, JobsShuttingDown, JobStartFailed, ClarificationNeeded, NotRunning, OutOfScope, PlannerBusy, ProjectBusy, ProjectChoiceRequired, RunBusy, TooManyJobs,
)
from aether_api.planning import GenerationUnavailable
from aether_api.presenters import InvalidOverride, scrub
from aether_ui import history

# domain exception -> (HTTP status, error code, default message)
DOMAIN_ERRORS = {
    repo.RunNotFound: (404, "run_not_found", "There is no saved run with this id."),
    repo.RunUnreadable: (422, "run_unreadable", "The saved run could not be read."),
    repo.RunsFolderInvalid: (503, "runs_folder_invalid", "The runs folder is not usable."),
    repo.StorageUnavailable: (503, "storage_unavailable", "The data could not be read from disk."),
    repo.HistoryEntryNotFound: (404, "history_entry_not_found", "There is no saved history entry with this id."),
    repo.FileNotRecorded: (404, "file_not_found", "This run has no generated file with that path."),
    repo.InvalidFilePath: (422, "invalid_path", "That is not a valid project file path."),
    repo.FileNotText: (422, "file_not_text", "The file is not valid UTF-8 text."),
    InvalidOverride: (422, "invalid_override", "That template cannot be chosen for this requirement."),
    ProjectNotFound: (404, "project_not_found", "There is no saved project with this id."),
    ProjectUnreadable: (422, "project_unreadable", "The saved project could not be read."),
    ConversationError: (422, "invalid_message", "That message cannot be posted."),
}
HTTP_CODES = {404: ("not_found", "No such API resource."),
              405: ("method_not_allowed", "This method is not supported on this path (see the Allow header).")}


def error_response(status: int, code: str, message: str, details=None, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "details": details}}, status_code=status,
                        headers=headers)


def _domain_handler(status: int, code: str, default: str):
    async def handler(request: Request, error: Exception) -> JSONResponse:
        message = scrub(getattr(error, "message", "") or str(error)) or default
        return error_response(status, code, message)
    return handler


async def _ingestion_refused(request: Request, error: IngestionError) -> JSONResponse:
    """An ingestion refusal: its own fixed message (never a raw exception text or a path), a code, and details such as the violated limits."""
    return error_response(error.status, error.code, error.message, error.details)


async def _engineering_refused(request: Request, error: EngineeringError) -> JSONResponse:
    """An engineering refusal: a fixed code and message (never a path or traceback) and, for a conflict, the project-relative file."""
    return error_response(error.status, error.code, error.message, error.details)


async def _snapshot_problem(request: Request, error: SnapshotError) -> JSONResponse:
    if isinstance(error, SnapshotNotFound):
        return error_response(404, "snapshot_not_found", "There is no snapshot with this id in this project.")
    return error_response(422, "snapshot_damaged", "The snapshot is damaged or no longer matches its manifest.")


async def _history_unavailable(request: Request, error: repo.HistoryUnavailable) -> JSONResponse:
    if error.state == "damaged":
        return error_response(422, "history_damaged", "The history file is damaged, so it cannot be shown.")
    return error_response(503, "history_unavailable", "The history file could not be read.")


async def _job_not_found(request: Request, error: JobNotFound) -> JSONResponse:
    details = {"hint": "Jobs are kept in memory only (and purged after a while); read the run with GET /runs/{run_id}.",
               "instance_id": error.instance_id}  # the CURRENT instance, so a client can tell a restart from a typo
    return error_response(404, "job_not_found", "There is no job with this id.", details)


# admission refusals (docs/phase-3-api-write-architecture.md, 6.2 and 8.6): (status, fixed message, Retry-After seconds)
ADMISSION_ERRORS = {
    JobsShuttingDown: (503, "The server is stopping and is not starting new work.", 5),
    TooManyJobs: (429, "Too many operations are running. Try again shortly.", 2),
    PlannerBusy: (429, "The local AI planner is already busy. Try again shortly.", 5),
    RunBusy: (409, "This run already has an operation in progress.", 1),
    NotRunning: (409, "This run has no operation in progress, so there is nothing to cancel.", None),
    OutOfScope: (422, "AETHER only does software engineering. This request is about something else, so nothing was started.", None),
    ClarificationNeeded: (422, "This request is not clear enough to act on. Say what you want AETHER to do.", None),
    ProjectChoiceRequired: (409, "This refers to existing work, and it is not clear which project. Choose one, or start a new project.", None),
    ProjectBusy: (409, "Another task of this project is executing. Wait for it to finish, then approve this one.", 2),
    IdempotencyKeyReused: (422, "This Idempotency-Key was already used with a different request.", None),
    JobStartFailed: (503, "The background job could not be started. Nothing was changed.", None),
}


async def _decision_refused(request: Request, error: Exception) -> JSONResponse:
    """Refusals of an approve or reject: a status, a fixed message and optional details (never an exception text)."""
    status = 409 if isinstance(error, NotWaitingForApproval) else 422
    code = {NotWaitingForApproval: "not_waiting_for_approval", NoTemplateFits: "no_template_fits", NoExecutableRoute: "no_executable_route", NeedsClarification: "clarification_needed",
            OverrideNotAcknowledged: "override_not_acknowledged", InvalidStrategy: "invalid_strategy",
            GenerationUnavailable: "generation_unavailable", DemonstrationUnavailable: "demonstration_unavailable"}[type(error)]
    return error_response(status, code, str(error), error.details)


async def _history_write_failed(request: Request, error: history.HistoryError) -> JSONResponse:
    """DELETE /history could not complete: busy (the lock timed out) or not writable. The history file is unchanged."""
    if isinstance(error, history.HistoryLockError):
        return error_response(503, "history_busy", "The history is busy; it was not changed. Try again in a moment.",
                              headers={"Retry-After": "1"})
    return error_response(503, "storage_unavailable", "The history could not be saved; the previous history was kept.")


async def _admission_refused(request: Request, error: AdmissionError) -> JSONResponse:
    status, message, retry_after = ADMISSION_ERRORS.get(type(error), (503, "The request could not be accepted.", None))
    headers = None if retry_after is None else {"Retry-After": str(retry_after)}
    return error_response(status, error.code, message, getattr(error, "details", None), headers)


async def _validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    details = [{"location": ".".join(str(part) for part in item["loc"]), "message": item["msg"]}
               for item in error.errors()]  # the offending input is deliberately not echoed back
    return error_response(422, "invalid_request", "The request is not valid.", details)


async def _http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
    code, message = HTTP_CODES.get(error.status_code, ("http_error", "The request could not be completed."))
    return error_response(error.status_code, code, message, headers=getattr(error, "headers", None))


async def _unexpected(request: Request, error: Exception) -> JSONResponse:
    return error_response(500, "internal_error", "Something went wrong. Nothing was changed.")


def install_error_handlers(app: FastAPI) -> None:
    for exception, (status, code, default) in DOMAIN_ERRORS.items():
        app.add_exception_handler(exception, _domain_handler(status, code, default))
    app.add_exception_handler(repo.HistoryUnavailable, _history_unavailable)
    app.add_exception_handler(JobNotFound, _job_not_found)
    app.add_exception_handler(IngestionError, _ingestion_refused)
    app.add_exception_handler(EngineeringError, _engineering_refused)
    app.add_exception_handler(SnapshotError, _snapshot_problem)
    app.add_exception_handler(AdmissionError, _admission_refused)
    app.add_exception_handler(history.HistoryError, _history_write_failed)
    for refusal in (NotWaitingForApproval, NoTemplateFits, NoExecutableRoute, NeedsClarification, OverrideNotAcknowledged, InvalidStrategy, GenerationUnavailable, DemonstrationUnavailable):
        app.add_exception_handler(refusal, _decision_refused)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _unexpected)
