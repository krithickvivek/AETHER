"""The API's route modules. Each is a thin read: load through the repository, present, return."""

from aether_api.schemas import ErrorResponse

# Documented on every endpoint so the OpenAPI contract (and generated TypeScript types) include the error shape.
ERRORS = {
    403: {"model": ErrorResponse, "description": "Host or Origin not allowed."},
    404: {"model": ErrorResponse, "description": "Not found."},
    422: {"model": ErrorResponse, "description": "Invalid request, or a saved record that cannot be read."},
    503: {"model": ErrorResponse, "description": "The data could not be read from disk."},
}

# A write endpoint can also be refused before or while it is accepted (docs/phase-3-api-write-architecture.md, 8.3).
WRITE_ERRORS = {
    **ERRORS,
    405: {"model": ErrorResponse, "description": "The server was started read-only (writes_disabled)."},
    413: {"model": ErrorResponse, "description": "The request body is larger than 16 KiB."},
    415: {"model": ErrorResponse, "description": "The request body is not application/json."},
    429: {"model": ErrorResponse, "description": "Too many operations are running (too_many_jobs, planner_busy)."},
}
