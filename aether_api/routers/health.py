from fastapi import APIRouter, Request

from aether.schema import SCHEMA_VERSION
from aether_api import API_VERSION
from aether_api.routers import ERRORS
from aether_api.schemas import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, responses=ERRORS, operation_id="getHealth")
def get_health(request: Request) -> HealthResponse:
    """Always answers without touching the disk. `writes_enabled` is false when the server was started with --read-only;
    `instance_id` changes whenever the server restarts (every earlier job id is then gone)."""
    writes_enabled = not request.app.state.settings.read_only
    return HealthResponse(status="ok", api_version=API_VERSION, schema_version=SCHEMA_VERSION,
                          read_only=not writes_enabled, writes_enabled=writes_enabled,
                          instance_id=request.app.state.jobs.instance_id)
