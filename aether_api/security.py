"""Localhost-only protection for the API, and the rules every write request must pass before a route sees it.

Why: the API listens on 127.0.0.1, but any web page the user opens can still try to reach it.
  * A wrong Host header means a DNS-rebinding attempt or a misdirected request: refused.
  * A browser sends Origin on cross-origin requests, so an Origin that is not ours is refused on every method.
  * Every method other than GET must carry an allowed Origin (even without a body).
There is no CORS: the browser never reads this API from another origin. In development the Vite dev server
proxies /api (configured with changeOrigin: true in Phase 4), so its requests arrive with the API's own Host.

Write requests (docs/phase-3-api-write-architecture.md, sections 8.1, 8.7 and 9). The order is fixed and the first failure
wins: Host (403), Origin (403), the read-only gate (405 writes_disabled), the method allow-list (405 method_not_allowed),
Content-Type (415), body size (413). Schema and business rules (422 and later) are the route's own. Only the routes in
WRITE_ROUTES accept a non-GET method at all. In read-only mode (python -m aether_api --read-only) a write route answers 405
before its body is read, so nothing about the body can leak and nothing is created.
"""

import re
from dataclasses import dataclass

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from aether_api import API_PREFIX, DEFAULT_PORT, DEV_PORT

MAX_BODY_BYTES = 16 * 1024  # every request body, in bytes (the requirement itself is limited to 2000 characters)

# (method, path pattern): the only non-GET routes that exist. Everything else is 405 method_not_allowed.
WRITE_ROUTES = (  # (method, path pattern, takes a JSON body)
    ("POST", re.compile(rf"^{re.escape(API_PREFIX)}/runs$"), True),
    ("POST", re.compile(rf"^{re.escape(API_PREFIX)}/runs/[^/]+/(?:approve|reject)$"), True),
    ("POST", re.compile(rf"^{re.escape(API_PREFIX)}/runs/[^/]+/cancel$"), False),   # stop the operation running on a run (no body)
    ("POST", re.compile(rf"^{re.escape(API_PREFIX)}/projects/import/preview$"), True),   # reads a local folder (writes nothing): needs the Origin check like a write
    ("POST", re.compile(rf"^{re.escape(API_PREFIX)}/runs/[A-Za-z0-9]+/engineering/(?:promotion|rollback)$"), True),   # the user's decision to promote reviewed changes (or undo it)
    ("POST", re.compile(rf"^{re.escape(API_PREFIX)}/projects/[A-Za-z0-9]+/messages$"), True),   # a message to a project's Manager: records it and may start planning
    ("POST", re.compile(rf"^{re.escape(API_PREFIX)}/projects/import$"), True),           # accepts a previewed folder: writes a snapshot
    ("PUT", re.compile(rf"^{re.escape(API_PREFIX)}/settings/verification$"), True),   # the verification mode (aether/runtime_settings.py)
    ("DELETE", re.compile(rf"^{re.escape(API_PREFIX)}/history$"), False),   # no body: nothing to type-check or size-limit
)


@dataclass(frozen=True)
class SecuritySettings:
    port: int = DEFAULT_PORT
    dev: bool = False          # also accept the Vite development server (localhost:5173 only)
    dev_port: int = DEV_PORT
    read_only: bool = False    # every write route answers 405 writes_disabled (fixed at startup, no runtime toggle)

    def _ports(self) -> list[int]:
        return [self.port] + ([self.dev_port] if self.dev else [])

    @property
    def allowed_hosts(self) -> frozenset:
        return frozenset(f"{name}:{port}" for port in self._ports() for name in ("localhost", "127.0.0.1"))

    @property
    def allowed_origins(self) -> frozenset:
        return frozenset(f"http://{host}" for host in self.allowed_hosts)


def _refuse(status: int, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "details": None}}, status_code=status,
                        headers=headers)


def _allowed_methods(path: str) -> str:
    """The Allow header for a path: GET, plus the write methods that exist on exactly that path."""
    writes = sorted({method for method, pattern, _ in WRITE_ROUTES if pattern.match(path)})
    return ", ".join(["GET"] + writes)


class LocalhostGuard:
    """Pure ASGI middleware, outermost layer: it answers before any route or database access."""

    def __init__(self, app, settings: SecuritySettings):
        self.app = app
        self.settings = settings

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":  # the API has no websockets
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        method, path = scope["method"], scope.get("path", "")
        refusal = self.check(method, headers.get("host"), headers.get("origin"), path)
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        if any(method == m and pattern.match(path) and takes_body for m, pattern, takes_body in WRITE_ROUTES):
            # an allowed write route with a body: Content-Type, then the body size, then the route
            refusal, receive = await self.check_body(headers, receive)
            if refusal is not None:
                await refusal(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def check(self, method: str, host: str | None, origin: str | None, path: str = "") -> JSONResponse | None:
        if host is None or host.lower() not in self.settings.allowed_hosts:
            return _refuse(403, "host_not_allowed", "This API only answers requests addressed to localhost.")
        if origin is not None and origin.lower() not in self.settings.allowed_origins:
            return _refuse(403, "origin_not_allowed", "Requests from this origin are not allowed.")
        if method == "GET":
            return None
        if origin is None:
            return _refuse(403, "origin_required", "Requests other than GET must come from an allowed origin.")
        is_write_route = any(method == m and pattern.match(path) for m, pattern, _ in WRITE_ROUTES)
        if is_write_route and self.settings.read_only:
            return _refuse(405, "writes_disabled", "This server was started read-only: it does not accept changes.",
                           {"Allow": "GET"})
        if not is_write_route:
            allow = "GET" if self.settings.read_only else _allowed_methods(path)
            return _refuse(405, "method_not_allowed", f"This method is not supported here (allowed: {allow}).",
                           {"Allow": allow})
        return None

    async def check_body(self, headers: Headers, receive):
        """Content-Type must be application/json (415) and the body at most MAX_BODY_BYTES (413). The body is read here
        (never more than the limit plus one chunk) and handed to the route unchanged. Returns (refusal, receive)."""
        media_type = headers.get("content-type", "").split(";")[0].strip().lower()
        if media_type != "application/json":
            return _refuse(415, "unsupported_media_type", "The request body must be application/json."), receive
        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            return _too_large(), receive
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] != "http.request":  # the client went away
                break
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                return _too_large(), receive
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body, sent = b"".join(chunks), []

        async def replay():
            if not sent:
                sent.append(True)
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        return None, replay


def _too_large() -> JSONResponse:
    return _refuse(413, "request_too_large", f"The request body is larger than {MAX_BODY_BYTES // 1024} KiB.")
